"""The repo-first ScopeOS pipeline.

Stages:
1. profile      — build the contributor profile from GitHub and/or manual skills
2. discovery    — repo-first GitHub repository search + issue search + web search
3. filtering    — star policy, deterministic health checks, PR acceptance odds
4. repo_scoring — LLM scores each surviving repository (+ deterministic signals)
5. scoring      — LLM triages each surviving issue
6. game_plans   — detailed PR game plans for the top picks
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Awaitable, Callable

from .config import Settings
from .db import Storage
from .deterministic import (
    deterministic_game_plan,
    deterministic_repo_fit_score,
    deterministic_triage,
)
from .filters import allows_busywork, check_unassigned, classify_busywork, evaluate_issue, evaluate_repo_rules
from .github_client import (
    GitHubClient,
    GitHubError,
    GitHubNotFound,
    GitHubRateLimitError,
    RepoDocs,
    linked_open_prs_from_timeline,
)
from .llm_client import LLMClient, LLMError, capture_llm_traces, is_offline_error
from .preferences import (
    apply_preference_weighting,
    build_preference_weights,
    extract_candidate_tags,
    issue_identity,
    repo_identity,
)
from .profile import build_profile, is_valid_handle
from .prompts import fallback_query_plan, truncate
from .query_utils import normalize_issue_query
from .repo_policy import (
    detect_ci_workflows,
    detect_has_tests,
    discovery_priority,
    enrich_repo_query,
    fallback_repo_fit_score,
    fallback_why_contribute,
    practice_repo_reason,
    repeat_contributor_boost,
    repo_signal_adjustment,
    star_filter_reason,
    summarize_closed_pulls,
)
from .schemas import (
    FilterResult,
    IssueCandidate,
    IssueFeedback,
    LLMTrace,
    Profile,
    ProfileRequest,
    RankedIssue,
    RankedRepo,
    RepoMeta,
    RepoScore,
    RepoSignals,
    ScanEvent,
    ScanResult,
    ScanStats,
    TopRepo,
    utcnow,
)
from .web_search import WebSearchProvider, discover_repos_from_web

logger = logging.getLogger(__name__)

Emit = Callable[[ScanEvent], Awaitable[None]]

CACHE_VERSION = 3
COMMIT_WINDOW_DAYS = 30
CONTRIBUTING_EXCERPT_LIMIT = 900
PROFILE_README_LIMIT = 6


class PipelineError(RuntimeError):
    """A user-actionable failure that should be shown as the scan error."""


class _AIOfflineError(LLMError):
    """Raised when the scan's offline circuit breaker skips further LLM calls."""


OFFLINE_AI_WARNING = "AI endpoint unreachable; switched to deterministic mode for this scan."


@dataclass
class _RepoContext:
    repo: RepoMeta
    contributing_path: str | None = None
    readme_text: str | None = None
    contributing_excerpt: str | None = None
    recent_issue_comments: list[list[dict[str, Any]]] = field(default_factory=list)
    signals: RepoSignals = field(default_factory=RepoSignals)
    tree: list[str] = field(default_factory=list)


@dataclass
class _Candidate:
    issue: IssueCandidate
    repo: RepoMeta
    health: FilterResult
    code_work: bool = False
    busywork_category: str | None = None


@dataclass
class _RepoOutcome:
    full_name: str
    checked: int = 0
    candidates: list[_Candidate] = field(default_factory=list)
    rejected: dict[str, str] = field(default_factory=dict)
    context: _RepoContext | None = None


def _issue_key(full_name: str, number: int) -> str:
    return f"{full_name}#{number}"


def _trim_comments(comments: list[list[dict[str, Any]]]) -> list[list[dict[str, Any]]]:
    """Keep only the fields the maintainer-activity rule needs (small cache payload)."""
    trimmed: list[list[dict[str, Any]]] = []
    for issue_comments in comments:
        kept: list[dict[str, Any]] = []
        for comment in issue_comments:
            user = comment.get("user") or {}
            kept.append(
                {
                    "author_association": comment.get("author_association"),
                    "created_at": comment.get("created_at"),
                    "user": {"login": user.get("login"), "type": user.get("type", "User")},
                }
            )
        trimmed.append(kept)
    return trimmed


class Pipeline:
    supports_client_id = True

    def __init__(
        self,
        settings: Settings,
        *,
        github: GitHubClient,
        llm: LLMClient,
        web_provider: WebSearchProvider | None = None,
        storage: Storage | None = None,
    ):
        self.settings = settings
        self.github = github
        self.llm = llm
        self.web_provider = web_provider
        self.storage = storage

    # ------------------------------------------------------------------
    # Stage 1: profile ingestion
    # ------------------------------------------------------------------

    async def _fetch_profile_readmes(self, handle: str, raw_repos: list[dict[str, Any]]) -> dict[str, str]:
        """Best-effort README fetch for the contributor's most recent owned repos.

        README text is used only to infer domains/niche; failures are ignored.
        """
        owned = [r for r in raw_repos if not r.get("fork") and not r.get("archived")]
        if not owned:
            return {}
        fetch = getattr(self.github, "get_readme", None)
        if not callable(fetch):
            return {}
        candidates = sorted(
            owned,
            key=lambda r: (str(r.get("pushed_at") or ""), int(r.get("stargazers_count") or 0), str(r.get("name") or "")),
            reverse=True,
        )[:PROFILE_README_LIMIT]
        sem = asyncio.Semaphore(3)

        async def _one(repo: dict[str, Any]) -> tuple[str, str] | None:
            name = str(repo.get("name") or "")
            full_name = str(repo.get("full_name") or (f"{handle}/{name}" if name else ""))
            if not full_name:
                return None
            async with sem:
                try:
                    text = await fetch(full_name)
                except Exception:  # noqa: BLE001 - README is optional profile signal
                    return None
            if not text:
                return None
            return full_name, str(text)[:20000]

        results = await asyncio.gather(*(_one(repo) for repo in candidates), return_exceptions=True)
        readmes: dict[str, str] = {}
        for item in results:
            if isinstance(item, tuple) and item[1]:
                readmes[item[0]] = item[1]
        return readmes

    async def build_profile(self, request: ProfileRequest) -> Profile:
        manual = list(request.skills)
        handle = request.handle
        niche = request.niche
        if handle:
            if not is_valid_handle(handle):
                raise PipelineError(f"'{handle}' is not a valid GitHub username.")
            try:
                raw_repos = await self.github.get_user_repos(handle, max_pages=3)
            except GitHubNotFound:
                raw_repos = []
                profile = build_profile(handle, raw_repos, manual, niche=niche)
                profile.note = f"GitHub user @{handle} was not found. Check the handle or add skills manually."
                if not profile.skills and not profile.domains:
                    raise PipelineError(profile.note)
                return profile
            except GitHubRateLimitError as exc:
                raise PipelineError(f"GitHub rate limit hit while reading @{handle}: {exc}") from exc
            except GitHubError as exc:
                raise PipelineError(f"Could not read @{handle}'s public repositories: {exc}") from exc
            readmes = await self._fetch_profile_readmes(handle, raw_repos)
            profile = build_profile(handle, raw_repos, manual, readmes=readmes, niche=niche)
        else:
            profile = build_profile(None, [], manual, niche=niche)
        if not profile.skills and not profile.domains:
            raise PipelineError("No skills found. Enter a GitHub handle with public repositories or pick at least one skill.")
        return profile

    # ------------------------------------------------------------------
    # Full scan
    # ------------------------------------------------------------------

    async def run_scan(
        self,
        scan_id: str,
        request: ProfileRequest,
        emit: Emit | None = None,
        *,
        client_id: str = "anonymous",
    ) -> ScanResult:
        """Run the scan while capturing every raw LLM call as a live trace event."""
        traces: list[LLMTrace] = []

        async def forward_trace(trace: LLMTrace) -> None:
            traces.append(trace)
            if emit is not None:
                target = f" · {trace.target}" if trace.target else ""
                await emit(
                    ScanEvent(
                        type="llm_trace",
                        stage="trace",
                        message=f"[LLM] {trace.step}{target} · {trace.latency_ms}ms · {trace.status}",
                        data=trace.model_dump(mode="json"),
                    )
                )

        with capture_llm_traces(forward_trace):
            return await self._run_scan(scan_id, request, emit=emit, traces=traces, client_id=client_id)

    async def _run_scan(
        self,
        scan_id: str,
        request: ProfileRequest,
        emit: Emit | None = None,
        *,
        traces: list[LLMTrace] | None = None,
        client_id: str = "anonymous",
    ) -> ScanResult:
        start = time.perf_counter()
        warnings: list[str] = []

        async def send(type_: str, stage: str, message: str, data: dict[str, Any] | None = None) -> None:
            if emit is not None:
                await emit(ScanEvent(type=type_, stage=stage, message=message, data=data or {}))

        def add_warning(text: str) -> None:
            if text and text not in warnings:
                warnings.append(text)
                logger.warning("scan %s: %s", scan_id, text)

        def describe_error(exc: BaseException) -> str:
            detail = str(exc).strip()
            return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__

        llm_calls_start = self.llm.calls
        settings = self.settings
        max_stars = request.max_stars
        include_mega_repos = request.include_mega_repos

        # Persistent done / not-interested history: hard exclusion keys plus
        # soft preference weights for ranking.
        feedback_items: list[IssueFeedback] = []
        if self.storage is not None:
            try:
                feedback_items = await self.storage.list_feedback(client_id)
            except Exception as exc:  # noqa: BLE001 - feedback is an enhancement
                logger.warning("Could not load feedback history for %s: %s", client_id, exc)
        hidden_issues: dict[str, str] = {}
        hidden_repos: dict[str, str] = {}
        done_repos: set[str] = set()
        for item in feedback_items:
            if item.target_type == "repo":
                hidden_repos[repo_identity(item.repo_full_name)] = item.state
            else:
                hidden_issues[issue_identity(item.repo_full_name, item.issue_number, item.issue_url)] = item.state
            if item.state == "done" and item.repo_full_name:
                done_repos.add(item.repo_full_name.strip().lower())
        preference_weights = build_preference_weights(feedback_items)

        # AI reliability accounting. Every model call is guarded by a timeout
        # and try/except; failures fall through to the deterministic pipeline.
        ai_successes = 0
        ai_failures: list[str] = []
        ai_offline = False
        ai_offline_detail: str | None = None
        ai_timeout_budget = max(
            0.05, float(settings.llm_timeout_seconds) * max(1, int(settings.retry_max_attempts))
        )

        def mark_ai_failure(reason: str) -> None:
            text = str(reason) or "unknown error"
            if text not in ai_failures:
                ai_failures.append(text)

        async def call_ai(coro: Awaitable[Any]) -> Any:
            """Run one bounded LLM call, tripping the circuit breaker on offline errors."""
            nonlocal ai_offline, ai_offline_detail
            if ai_offline:
                if inspect.iscoroutine(coro):
                    coro.close()
                raise _AIOfflineError("AI endpoint offline; call skipped")
            try:
                return await asyncio.wait_for(coro, timeout=ai_timeout_budget)
            except Exception as exc:
                if is_offline_error(exc):
                    if not ai_offline:
                        ai_offline = True
                        ai_offline_detail = describe_error(exc)
                        mark_ai_failure(f"AI endpoint offline: {ai_offline_detail}")
                        add_warning(OFFLINE_AI_WARNING)
                    raise _AIOfflineError(ai_offline_detail or describe_error(exc)) from exc
                raise

        # ---------------- Stage 1: profile ----------------
        await send("stage_started", "profile", "Building contributor profile…")
        profile = await self.build_profile(request)
        if profile.note:
            await send("stage_progress", "profile", profile.note)
        focus_bits: list[str] = []
        if profile.niche:
            focus_bits.append(f"niche: {profile.niche}")
        if profile.domains:
            focus_bits.append(f"domains: {', '.join(profile.domains[:4])}")
        focus_suffix = f" · {' · '.join(focus_bits)}" if focus_bits else ""
        await send(
            "stage_progress",
            "profile",
            f"Profile ready — skills: {', '.join(profile.skills) or '(none)'}{focus_suffix}",
            {"profile": profile.model_dump(mode="json")},
        )

        # ---------------- Stage 2: discovery (repo-first) ----------------
        await send("stage_started", "discovery", "Generating targeted search queries…")
        try:
            query_plan = await call_ai(self.llm.generate_queries(profile))
            if not query_plan.github_queries and not query_plan.repo_queries:
                raise LLMError("empty query plan")
            ai_successes += 1
            plan_source = "llm"
        except Exception as exc:  # noqa: BLE001 - any AI failure falls back deterministically
            if not isinstance(exc, _AIOfflineError):
                mark_ai_failure(f"query generation: {describe_error(exc)}")
                add_warning(f"LLM query generation failed ({describe_error(exc)}); using built-in search templates.")
            query_plan = fallback_query_plan(
                profile,
                max_queries=settings.max_queries,
                max_repo_queries=settings.max_repo_queries,
            )
            plan_source = "fallback"
        search_now = utcnow()
        # Normalise every issue query regardless of whether it came from the LLM
        # or a deterministic plan: multi-word labels must be quoted and issue
        # searches use updated: instead of pushed:.
        github_queries: list[str] = []
        for raw_query in query_plan.github_queries[: settings.max_queries]:
            normalized = normalize_issue_query(raw_query)
            if normalized and normalized not in github_queries:
                github_queries.append(normalized)
        repo_queries = [
            enrich_repo_query(
                q,
                now=search_now,
                max_stars=max_stars,
                include_mega_repos=include_mega_repos,
                window_days=settings.health_window_days,
            )
            for q in query_plan.repo_queries[: settings.max_repo_queries]
        ]
        web_queries = query_plan.web_queries
        await send(
            "stage_progress",
            "discovery",
            f"{len(repo_queries)} repo queries, {len(github_queries)} GitHub issue queries and {len(web_queries)} web queries ({plan_source}).",
            {
                "repo_queries": repo_queries,
                "github_queries": github_queries,
                "web_queries": web_queries,
                "source": plan_source,
            },
        )

        # Wider discovery: larger search pages, pagination, a complementary
        # query mix, and bounded concurrency to respect GitHub search limits.
        per_page = min(100, max(10, settings.max_issues_per_scan, int(settings.search_per_page)))
        repo_per_page = min(
            100, max(30, settings.max_repos_per_scan * 6, int(settings.search_per_page))
        )
        search_pages = max(1, min(10, int(settings.search_pages)))
        search_sem = asyncio.Semaphore(max(1, int(settings.search_concurrency)))
        repo_candidates: dict[str, RepoMeta] = {}
        canonical_names: dict[str, str] = {}
        repo_sources: dict[str, set[str]] = {}
        issues_by_repo: dict[str, list[IssueCandidate]] = {}
        seen_issue_keys: set[tuple[str, int]] = set()
        discovered_total = 0
        deduped_total = 0
        hidden_by_feedback = 0

        def canonical(full_name: str) -> str:
            return canonical_names.setdefault(full_name.lower(), full_name)

        def add_source(full_name: str, source: str) -> None:
            repo_sources.setdefault(full_name, set()).add(source)

        def add_issue(full_name: str, issue: IssueCandidate, source: str) -> bool:
            """Add a discovered issue after deterministic dedupe + feedback exclusion."""
            nonlocal deduped_total, hidden_by_feedback
            name = canonical(full_name or issue.repo_full_name)
            if not name:
                return False
            key = (name.lower(), issue.number)
            if key in seen_issue_keys:
                deduped_total += 1
                return False
            seen_issue_keys.add(key)
            if repo_identity(name) in hidden_repos or issue_identity(name, issue.number, issue.url) in hidden_issues:
                hidden_by_feedback += 1
                return False
            issues_by_repo.setdefault(name, []).append(issue)
            add_source(name, source)
            return True

        def _supports_kwarg(fn: Any, name: str) -> bool:
            try:
                params = inspect.signature(fn).parameters
            except (TypeError, ValueError):
                return False
            return name in params or any(
                param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
            )

        async def _search_repo_query(query: str) -> list[RepoMeta]:
            async with search_sem:
                fn = self.github.search_repositories
                if _supports_kwarg(fn, "pages"):
                    return await fn(query, per_page=repo_per_page, pages=search_pages)
                return await fn(query, per_page=repo_per_page)

        async def _search_issue_query(query: str) -> list[IssueCandidate]:
            async with search_sem:
                fn = self.github.search_issues
                if _supports_kwarg(fn, "pages"):
                    return await fn(query, per_page=per_page, pages=search_pages)
                return await fn(query, per_page=per_page)

        repo_search_results, search_results = await asyncio.gather(
            asyncio.gather(
                *(_search_repo_query(q) for q in repo_queries),
                return_exceptions=True,
            ),
            asyncio.gather(
                *(_search_issue_query(q) for q in github_queries),
                return_exceptions=True,
            ),
        )
        repo_search_errors = 0
        for result in repo_search_results:
            if isinstance(result, Exception):
                if isinstance(result, GitHubError) and getattr(result, "status_code", None) == 422:
                    logger.info("Skipping rejected GitHub repository search query: %s", result)
                    continue
                repo_search_errors += 1
                if isinstance(result, GitHubRateLimitError):
                    add_warning(f"GitHub rate limit during repository search: {result}")
                else:
                    add_warning(f"A GitHub repository search failed: {result}")
                continue
            for repo in result:
                if repo_identity(repo.full_name) in hidden_repos:
                    continue
                name = canonical(repo.full_name)
                repo_candidates[name] = repo
                add_source(name, "repo_search")

        for result in search_results:
            if isinstance(result, Exception):
                if isinstance(result, GitHubError) and getattr(result, "status_code", None) == 422:
                    logger.info("Skipping rejected GitHub issue search query: %s", result)
                    continue
                if isinstance(result, GitHubRateLimitError):
                    add_warning(f"GitHub rate limit during issue search: {result}")
                else:
                    add_warning(f"A GitHub issue search failed: {result}")
                continue
            discovered_total += len(result)
            for issue in result:
                if not issue.repo_full_name:
                    continue
                add_issue(issue.repo_full_name, issue, "issue_search")
        await send(
            "stage_progress",
            "discovery",
            f"GitHub issue search returned {discovered_total} issues across {len(issues_by_repo)} repos; "
            f"repository search surfaced {len(repo_candidates)} repos.",
            {
                "discovered": discovered_total,
                "repos": len(issues_by_repo),
                "repo_candidates": len(repo_candidates),
                "repo_search_errors": repo_search_errors,
                "deduped": deduped_total,
                "hidden_by_feedback": hidden_by_feedback,
            },
        )

        # Repo-first expansion: take the most promising in-range repository hits
        # and pull their open beginner-labeled issues via the REST API.
        max_repos = max(1, settings.max_repos_per_scan)
        max_repos_checked = max(max_repos, int(settings.max_repos_checked_per_scan))
        include_practice_repos = bool(request.include_practice_repos)
        eligible_repo_hits: list[RepoMeta] = []
        for repo in repo_candidates.values():
            if star_filter_reason(repo.stars, max_stars=max_stars, include_mega_repos=include_mega_repos):
                continue
            if repo.archived:
                continue
            if not include_practice_repos and practice_repo_reason(repo):
                continue
            eligible_repo_hits.append(repo)
        eligible_repo_hits.sort(
            key=lambda r: (
                -discovery_priority(
                    r,
                    issue_count=0,
                    sources=repo_sources.get(r.full_name, ()),
                    now=search_now,
                    window_days=settings.health_window_days,
                    profile=profile,
                    done_repos=done_repos,
                ),
                r.stars,
                r.full_name.lower(),
            )
        )
        repo_issue_fetch_limit = min(len(eligible_repo_hits), max_repos_checked)
        repo_hits_to_fetch = eligible_repo_hits[:repo_issue_fetch_limit]
        repo_first_issues = 0
        repo_first_repos = 0
        if repo_hits_to_fetch:
            await send(
                "stage_progress",
                "discovery",
                f"Inspecting beginner issues in the top {len(repo_hits_to_fetch)} repo-search hit(s)…",
            )
            fetch_sem = asyncio.Semaphore(4)

            async def _fetch_repo_issues(repo: RepoMeta) -> list[IssueCandidate]:
                async with fetch_sem:
                    return await self.github.get_open_beginner_issues(
                        repo.full_name,
                        labels=("good first issue", "help wanted"),
                        per_page=100,
                        body_limit=settings.issue_body_limit,
                    )

            fetched = await asyncio.gather(
                *(_fetch_repo_issues(repo) for repo in repo_hits_to_fetch),
                return_exceptions=True,
            )
            for repo, result in zip(repo_hits_to_fetch, fetched):
                if isinstance(result, Exception):
                    if isinstance(result, GitHubRateLimitError):
                        add_warning(f"GitHub rate limit while reading beginner issues for {repo.full_name}: {result}")
                    else:
                        add_warning(f"Could not read beginner issues for {repo.full_name}: {result}")
                    continue
                added = 0
                discovered_total += len(result)
                for issue in result:
                    if add_issue(repo.full_name, issue, "repo_search"):
                        added += 1
                if added:
                    repo_first_repos += 1
                    repo_first_issues += added
            await send(
                "stage_progress",
                "discovery",
                f"Repo-first search added {repo_first_issues} issue(s) from {repo_first_repos} repo(s).",
                {"repo_first_issues": repo_first_issues, "repo_first_repos": repo_first_repos},
            )

        # Web discovery (optional stage)
        web_repos: list[str] = []
        if self.web_provider is not None and web_queries:
            await send("stage_progress", "discovery", "Searching the web for newer, underrated projects…")
            try:
                web_repos = await discover_repos_from_web(self.web_provider, web_queries)
            except Exception as exc:  # noqa: BLE001 - provider failures must not kill the scan
                add_warning(f"Web discovery failed: {exc}")
                web_repos = []
            known_lower = {name.lower() for name in issues_by_repo}
            new_web_repos = [
                name
                for name in web_repos
                if name.lower() not in known_lower and repo_identity(name) not in hidden_repos
            ]
            web_slots = max(1, settings.max_repos_per_scan // 2)
            new_web_repos = new_web_repos[:web_slots]
            if new_web_repos:
                async def _fetch_web_issues(full_name: str) -> list[IssueCandidate]:
                    for label in ("good first issue", "help wanted"):
                        query = f'repo:{full_name} is:issue is:open no:assignee label:"{label}"'
                        try:
                            found = await self.github.search_issues(query, per_page=min(settings.max_issues_per_repo, 10))
                        except GitHubRateLimitError:
                            raise
                        except GitHubError as exc:
                            if getattr(exc, "status_code", None) == 422:
                                logger.info("Skipping rejected web-discovered issue search for %s: %s", full_name, exc)
                                return []
                            add_warning(f"Web-discovered repo {full_name} could not be searched: {exc}")
                            return []
                        if found:
                            return found
                    return []

                fetched_web = await asyncio.gather(*(_fetch_web_issues(name) for name in new_web_repos), return_exceptions=True)
                added_web = 0
                for full_name, result in zip(new_web_repos, fetched_web):
                    if isinstance(result, Exception):
                        add_warning(f"Web-discovered repo {full_name} skipped: {result}")
                        continue
                    if result:
                        added_here = 0
                        for item in result:
                            if add_issue(full_name, item, "web"):
                                added_here += 1
                        discovered_total += len(result)
                        if added_here:
                            added_web += 1
                await send(
                    "stage_progress",
                    "discovery",
                    f"Web search surfaced {len(web_repos)} GitHub repos; {added_web} new repos have matching open issues.",
                    {"web_repos": len(web_repos), "web_repos_with_issues": added_web},
                )
            else:
                await send("stage_progress", "discovery", f"Web search surfaced {len(web_repos)} GitHub repos (none new).")
        elif not web_queries:
            await send("stage_progress", "discovery", "No web queries generated; skipping web discovery.")
        else:
            await send("stage_progress", "discovery", "Web discovery skipped (TAVILY_API_KEY not configured).")

        unique_repos_count = len(issues_by_repo)
        rejection_counts: Counter[str] = Counter()

        # Prefetch metadata so the star policy and discovery priority can be
        # applied before spending the repo budget. Cached entries are reused
        # without an extra GitHub call.
        prefetched: dict[str, RepoMeta] = {}
        prefetch_sem = asyncio.Semaphore(4)

        async def _prefetch_one(full_name: str) -> RepoMeta | None:
            if full_name in repo_candidates:
                return repo_candidates[full_name]
            if self.storage:
                cached = await self.storage.get_repo_cache(full_name)
                if cached and cached.get("repo"):
                    try:
                        return RepoMeta.model_validate(cached["repo"])
                    except Exception:  # noqa: BLE001 - corrupt cache entry: refetch below
                        pass
            async with prefetch_sem:
                try:
                    return await self.github.get_repo(full_name)
                except GitHubRateLimitError as exc:
                    add_warning(f"GitHub rate limit while reading repository metadata for {full_name}: {exc}")
                except GitHubError as exc:
                    add_warning(f"Could not load metadata for {full_name}: {exc}")
            return None

        prefetched_names = list(issues_by_repo.keys())
        if prefetched_names:
            prefetched_results = await asyncio.gather(*(_prefetch_one(name) for name in prefetched_names))
            for name, meta in zip(prefetched_names, prefetched_results):
                if meta is not None:
                    prefetched[name] = meta

        # Star policy: drop out-of-range repos before the health checks and
        # record every issue they would have contributed as a rejection.
        for name in list(issues_by_repo.keys()):
            meta = prefetched.get(name)
            if meta is None:
                continue
            reason = star_filter_reason(meta.stars, max_stars=max_stars, include_mega_repos=include_mega_repos)
            if reason:
                for _ in issues_by_repo.pop(name):
                    rejection_counts[reason] += 1
                continue
            if not include_practice_repos:
                practice_reason = practice_repo_reason(meta)
                if practice_reason:
                    for _ in issues_by_repo.pop(name):
                        rejection_counts[practice_reason] += 1

        def repo_priority(full_name: str, now: Any) -> int:
            meta = prefetched.get(full_name) or repo_candidates.get(full_name)
            if meta is None:
                return -10_000
            return discovery_priority(
                meta,
                issue_count=len(issues_by_repo.get(full_name, [])),
                sources=repo_sources.get(full_name, ()),
                now=now,
                window_days=settings.health_window_days,
                profile=profile,
                done_repos=done_repos,
            )

        eligible_names = list(issues_by_repo.keys())
        eligible_names.sort(key=lambda name: (-repo_priority(name, search_now), name.lower()))
        selected = eligible_names[:max_repos_checked]
        skipped_repos = len(eligible_names) - len(selected)
        if skipped_repos > 0:
            await send("stage_progress", "discovery", f"Scan budget: checking the top {len(selected)} repos ({skipped_repos} more discovered but skipped).")

        # ---------------- Stage 3: deterministic health filtering ----------------
        await send("stage_started", "filtering", f"Running deterministic health checks on {len(selected)} repos…")
        now = utcnow()
        gh_sem = asyncio.Semaphore(4)
        progress_counter = {"done": 0}
        # Low-value busywork is skipped unless the contributor explicitly opted
        # in (checkbox) or asked for docs/translation/etc. in their niche text.
        allow_busywork = bool(request.include_busywork) or allows_busywork(profile.niche)

        async def load_repo_context(full_name: str) -> _RepoContext | None:
            if self.storage:
                cached = await self.storage.get_repo_cache(full_name)
                if cached and cached.get("repo") and cached.get("cache_version") == CACHE_VERSION and "signals" in cached:
                    try:
                        return _RepoContext(
                            repo=RepoMeta.model_validate(cached["repo"]),
                            contributing_path=cached.get("contributing_path"),
                            readme_text=cached.get("readme_text"),
                            contributing_excerpt=cached.get("contributing_excerpt"),
                            recent_issue_comments=cached.get("recent_issue_comments") or [],
                            signals=RepoSignals.model_validate(cached.get("signals") or {}),
                            tree=list(cached.get("tree") or []),
                        )
                    except Exception:  # noqa: BLE001 - corrupt cache entry: refetch below
                        pass
            repo = prefetched.pop(full_name, None)
            if repo is None:
                try:
                    repo = await self.github.get_repo(full_name)
                except GitHubRateLimitError:
                    raise
                except GitHubError as exc:
                    add_warning(f"Could not load {full_name}: {exc}")
                    return None
            if repo is None:
                add_warning(f"{full_name} is no longer available on GitHub.")
                return None

            async def _load(coro: Awaitable[Any], label: str, default: Any) -> Any:
                try:
                    return await coro
                except GitHubRateLimitError:
                    raise
                except Exception as exc:  # noqa: BLE001 - per-signal failures are non-fatal warnings
                    add_warning(f"Could not load {label} for {full_name}: {exc}")
                    return default

            commits_since = now - timedelta(days=COMMIT_WINDOW_DAYS)
            gathered = await asyncio.gather(
                _load(self.github.get_repo_docs(full_name), "docs", RepoDocs()),
                _load(self.github.collect_recent_issue_comments(full_name, sample_size=settings.maintainer_sample_size), "maintainer activity", []),
                _load(self.github.count_open_pulls(full_name, cap=settings.max_open_prs_per_repo), "open PR count", None),
                _load(self.github.get_recent_closed_pulls(full_name, limit=settings.pr_sample_size), "recent closed PRs", []),
                _load(self.github.count_recent_commits(full_name, since=commits_since, cap=100), "recent commits", None),
                _load(self.github.get_open_beginner_issues(full_name, labels=("good first issue", "help wanted"), per_page=100, body_limit=200), "beginner issues", []),
                _load(self.github.get_repo_tree(full_name, repo.default_branch, max_entries=max(120, settings.game_plan_tree_entries)), "file tree", []),
                return_exceptions=True,
            )
            for item in gathered:
                if isinstance(item, BaseException):
                    raise item
            docs, comments, open_prs, closed_pulls, commits, beginner_issues, tree = gathered
            if not isinstance(docs, RepoDocs):
                docs = RepoDocs()
            if not isinstance(comments, list):
                comments = []
            if not isinstance(closed_pulls, list):
                closed_pulls = []
            if not isinstance(beginner_issues, list):
                beginner_issues = []
            tree = [str(path) for path in tree] if isinstance(tree, list) else []

            # CI workflow + test-suite detection from the tree and manifests
            # (package.json / pyproject.toml) feeds repo scoring and prompts.
            manifests: dict[str, str] = {}
            manifest_paths = [
                path for path in tree
                if path.lower() in {"package.json", "pyproject.toml"}
            ][:2]
            if manifest_paths:
                fetched_manifests = await asyncio.gather(
                    *(_load(self.github.get_file_text(full_name, path), path, None) for path in manifest_paths)
                )
                for path, text in zip(manifest_paths, fetched_manifests):
                    if isinstance(text, str) and text.strip():
                        manifests[path] = text
            ci_workflows = detect_ci_workflows(tree)
            has_ci = bool(ci_workflows)
            has_tests = detect_has_tests(tree, manifests)

            contributing_excerpt: str | None = None
            if docs.contributing_path:
                contributing_excerpt = await _load(
                    self.github.get_file_text(full_name, docs.contributing_path),
                    docs.contributing_path,
                    None,
                )
                if isinstance(contributing_excerpt, str) and contributing_excerpt.strip():
                    contributing_excerpt = truncate(contributing_excerpt, CONTRIBUTING_EXCERPT_LIMIT)
                else:
                    contributing_excerpt = None

            pull_summary = summarize_closed_pulls(closed_pulls, sample_size=settings.pr_sample_size)
            signals = RepoSignals(
                open_prs=int(open_prs) if isinstance(open_prs, int) else None,
                closed_prs_sampled=pull_summary.sampled,
                merged_prs_sampled=pull_summary.merged,
                outside_merged_prs=pull_summary.outside_merged,
                median_merge_hours=pull_summary.median_hours,
                maintainer_speed=pull_summary.speed,
                first_time_friendliness=pull_summary.friendliness,
                commits_last_30d=int(commits) if isinstance(commits, int) else None,
                has_contributing=bool(docs.contributing_path),
                has_ci=has_ci,
                has_tests=has_tests,
                open_beginner_issues_count=len(beginner_issues),
            )
            trimmed = _trim_comments(comments)
            if self.storage:
                await self.storage.set_repo_cache(
                    full_name,
                    {
                        "cache_version": CACHE_VERSION,
                        "repo": repo.model_dump(mode="json"),
                        "contributing_path": docs.contributing_path,
                        "readme_text": docs.readme_text,
                        "contributing_excerpt": contributing_excerpt,
                        "recent_issue_comments": trimmed,
                        "signals": signals.model_dump(mode="json"),
                        "tree": tree,
                        "pushed_at": repo.pushed_at.isoformat() if repo.pushed_at else None,
                        "stars": repo.stars,
                    },
                )
            return _RepoContext(
                repo=repo,
                contributing_path=docs.contributing_path,
                readme_text=docs.readme_text,
                contributing_excerpt=contributing_excerpt,
                recent_issue_comments=trimmed,
                signals=signals,
                tree=tree,
            )

        async def process_repo(full_name: str) -> _RepoOutcome:
            repo_issues = issues_by_repo[full_name]
            outcome = _RepoOutcome(full_name=full_name)
            ctx = await load_repo_context(full_name)
            if ctx is None:
                outcome.checked = len(repo_issues)
                outcome.rejected = {_issue_key(full_name, i.number): "fetch_error" for i in repo_issues}
                return outcome
            outcome.context = ctx
            star_reason = star_filter_reason(ctx.repo.stars, max_stars=max_stars, include_mega_repos=include_mega_repos)
            if star_reason:
                outcome.checked = len(repo_issues)
                outcome.rejected = {_issue_key(full_name, i.number): star_reason for i in repo_issues}
                return outcome
            if ctx.repo.archived:
                outcome.checked = len(repo_issues)
                outcome.rejected = {_issue_key(full_name, i.number): "archived_repo" for i in repo_issues}
                return outcome
            if not include_practice_repos:
                practice_reason = practice_repo_reason(ctx.repo)
                if practice_reason:
                    outcome.checked = len(repo_issues)
                    outcome.rejected = {_issue_key(full_name, i.number): practice_reason for i in repo_issues}
                    return outcome
            repo_health = evaluate_repo_rules(
                ctx.repo,
                ctx.contributing_path,
                ctx.readme_text,
                ctx.recent_issue_comments,
                now,
                window_days=settings.health_window_days,
                reply_days=settings.maintainer_reply_days,
                min_replies=settings.maintainer_min_replies,
                open_prs=ctx.signals.open_prs,
                max_open_prs=settings.max_open_prs_per_repo,
            )
            if not repo_health.passed:
                reason = repo_health.failed_rules[0].reason_code
                outcome.checked = len(repo_issues)
                outcome.rejected = {_issue_key(full_name, i.number): reason for i in repo_issues}
                return outcome

            checked_issues = repo_issues[: settings.max_issues_per_repo]
            outcome.checked = len(checked_issues)
            need_timeline: list[IssueCandidate] = []
            for issue in checked_issues:
                unassigned = check_unassigned(issue)
                if not unassigned.passed:
                    outcome.rejected[_issue_key(full_name, issue.number)] = unassigned.reason_code
                else:
                    need_timeline.append(issue)

            async def _fetch_linked(issue: IssueCandidate) -> list[dict[str, Any]] | None:
                # The caller (process_repo_guarded) already holds gh_sem, so do
                # not re-acquire it here: nesting the same semaphore deadlocks as
                # soon as a full batch of repos reaches timeline checks.
                try:
                    events = await self.github.get_issue_timeline(full_name, issue.number)
                except GitHubRateLimitError:
                    raise
                except GitHubError as exc:
                    add_warning(f"Could not check linked PRs for {_issue_key(full_name, issue.number)}: {exc}")
                    return None
                return linked_open_prs_from_timeline(events)

            timeline_results = await asyncio.gather(*(_fetch_linked(issue) for issue in need_timeline))
            for issue, linked in zip(need_timeline, timeline_results):
                key = _issue_key(full_name, issue.number)
                if linked is None:
                    outcome.rejected[key] = "timeline_unavailable"
                    continue
                health = evaluate_issue(
                    issue,
                    ctx.repo,
                    ctx.contributing_path,
                    ctx.readme_text,
                    ctx.recent_issue_comments,
                    linked,
                    now,
                    window_days=settings.health_window_days,
                    reply_days=settings.maintainer_reply_days,
                    min_replies=settings.maintainer_min_replies,
                    open_prs=ctx.signals.open_prs,
                    max_open_prs=settings.max_open_prs_per_repo,
                )
                if health.passed:
                    verdict = classify_busywork(issue)
                    if verdict.is_busywork and not allow_busywork:
                        outcome.rejected[key] = verdict.reason_code or "busywork"
                    else:
                        outcome.candidates.append(
                            _Candidate(
                                issue=issue,
                                repo=ctx.repo,
                                health=health,
                                code_work=verdict.code_work,
                                busywork_category=verdict.category if verdict.is_busywork else None,
                            )
                        )
                else:
                    outcome.rejected[key] = health.failed_rules[0].reason_code
            return outcome

        async def process_repo_guarded(full_name: str) -> _RepoOutcome:
            async with gh_sem:
                try:
                    outcome = await process_repo(full_name)
                except GitHubRateLimitError as exc:
                    add_warning(f"GitHub rate limit reached while scanning {full_name}: {exc}")
                    outcome = _RepoOutcome(full_name=full_name, checked=len(issues_by_repo[full_name]))
                    outcome.rejected = {_issue_key(full_name, i.number): "rate_limited" for i in issues_by_repo[full_name]}
                except GitHubError as exc:
                    add_warning(f"Could not check {full_name}: {exc}")
                    outcome = _RepoOutcome(full_name=full_name, checked=len(issues_by_repo[full_name]))
                    outcome.rejected = {_issue_key(full_name, i.number): "fetch_error" for i in issues_by_repo[full_name]}
                progress_counter["done"] += 1
                passing = len(outcome.candidates)
                filtered = len(outcome.rejected)
                if passing:
                    msg = f"[{progress_counter['done']}/{len(selected)}] {full_name}: {passing} issue(s) passed health checks."
                else:
                    top_reason = Counter(outcome.rejected.values()).most_common(1)
                    reason_txt = f" ({top_reason[0][0]})" if top_reason else ""
                    msg = f"[{progress_counter['done']}/{len(selected)}] {full_name}: filtered out{reason_txt}."
                await send(
                    "stage_progress",
                    "filtering",
                    msg,
                    {
                        "repo": full_name,
                        "passed": passing,
                        "filtered": filtered,
                        "done": progress_counter["done"],
                        "total": len(selected),
                    },
                )
                return outcome

        outcomes = await asyncio.gather(*(process_repo_guarded(name) for name in selected)) if selected else []
        all_candidates: list[_Candidate] = []
        contexts: dict[str, _RepoContext] = {}
        issues_checked = 0
        for outcome in outcomes:
            issues_checked += outcome.checked
            all_candidates.extend(outcome.candidates)
            rejection_counts.update(outcome.rejected.values())
            if outcome.context is not None:
                contexts[outcome.full_name] = outcome.context

        def candidate_priority(candidate: _Candidate) -> int:
            full_name = candidate.repo.full_name
            ctx = contexts.get(full_name)
            signals = ctx.signals if ctx else RepoSignals()
            metadata_priority = discovery_priority(
                candidate.repo,
                issue_count=len(issues_by_repo.get(full_name, [])),
                sources=repo_sources.get(full_name, ()),
                now=now,
                window_days=settings.health_window_days,
                profile=profile,
                done_repos=done_repos,
            )
            quality_priority = 6 if candidate.code_work else 0
            if candidate.busywork_category:
                quality_priority = -10
            return (
                metadata_priority
                + repo_signal_adjustment(
                    stars=candidate.repo.stars,
                    speed=signals.maintainer_speed,
                    friendliness=signals.first_time_friendliness,
                    commits_last_30d=signals.commits_last_30d,
                    open_prs=signals.open_prs,
                    has_contributing=signals.has_contributing,
                    has_ci=signals.has_ci,
                    has_tests=signals.has_tests,
                    max_open_prs=settings.max_open_prs_per_repo,
                )
                + quality_priority
            )

        # Smaller, active, fast-merging repos first — never raw star count.
        all_candidates.sort(key=lambda c: (-candidate_priority(c), c.repo.full_name.lower(), c.issue.number))
        issues_passed_filters = len(all_candidates)

        # A wider pool was health-checked above; keep only the top
        # max_repos_per_scan surviving repos for the final result.
        repo_best_priority: dict[str, int] = {}
        for candidate in all_candidates:
            name = candidate.repo.full_name
            priority = candidate_priority(candidate)
            if priority > repo_best_priority.get(name, -10_000):
                repo_best_priority[name] = priority
        if len(repo_best_priority) > max_repos:
            kept_repos = set(
                sorted(
                    repo_best_priority,
                    key=lambda name: (-repo_best_priority[name], name.lower()),
                )[:max_repos]
            )
            all_candidates = [c for c in all_candidates if c.repo.full_name in kept_repos]

        # Fill the issue budget while spreading picks across repos (when enough
        # repos survive) so one noisy repo can't monopolize all result slots.
        issue_cap = max(1, settings.max_issues_per_scan)
        passing_repos = len({c.repo.full_name for c in all_candidates})
        per_repo_limit = (
            max(1, (issue_cap + passing_repos - 1) // passing_repos) if passing_repos else issue_cap
        )
        candidates: list[_Candidate] = []
        chosen_ids: set[int] = set()
        per_repo_counts: Counter[str] = Counter()
        for candidate in all_candidates:
            if len(candidates) >= issue_cap:
                break
            name = candidate.repo.full_name
            if per_repo_counts[name] >= per_repo_limit:
                continue
            candidates.append(candidate)
            chosen_ids.add(id(candidate))
            per_repo_counts[name] += 1
        if len(candidates) < issue_cap:
            for candidate in all_candidates:
                if len(candidates) >= issue_cap:
                    break
                if id(candidate) in chosen_ids:
                    continue
                candidates.append(candidate)
                chosen_ids.add(id(candidate))
        await send(
            "stage_progress",
            "filtering",
            f"{issues_passed_filters} issue(s) passed health checks; {sum(rejection_counts.values())} filtered out.",
            {"passed": issues_passed_filters, "rejection_counts": dict(rejection_counts)},
        )

        # ---------------- Stage 4: repo-level scoring ----------------
        repo_groups: dict[str, list[_Candidate]] = {}
        for candidate in candidates:
            repo_groups.setdefault(candidate.repo.full_name, []).append(candidate)
        repo_fit_scores: dict[str, int] = {}
        repo_whys: dict[str, str] = {}
        repo_scoring_fallbacks = 0
        deterministic_repos = 0
        if repo_groups:
            await send(
                "stage_started",
                "repo_scoring",
                f"Scoring {len(repo_groups)} repo(s) for fit, approachability, and PR acceptance odds…",
            )
            repo_total = len(repo_groups)
            repo_progress = {"n": 0}

            async def score_repo_one(
                full_name: str, group: list[_Candidate]
            ) -> tuple[str, RepoScore | None, str | None]:
                nonlocal ai_successes
                ctx = contexts[full_name]
                starter = [c.issue for c in group[:3]]
                try:
                    result = await call_ai(
                        self.llm.score_repo(
                            profile,
                            ctx.repo,
                            ctx.signals,
                            starter,
                            readme_excerpt=truncate(ctx.readme_text, 1400),
                            contributing_excerpt=ctx.contributing_excerpt or "",
                        )
                    )
                except Exception as exc:  # noqa: BLE001 - deterministic fallback
                    if not isinstance(exc, _AIOfflineError):
                        mark_ai_failure(f"repo scoring {full_name}: {describe_error(exc)}")
                    return full_name, None, describe_error(exc)
                ai_successes += 1
                return full_name, result, None

            repo_results = await asyncio.gather(*(score_repo_one(name, group) for name, group in repo_groups.items()))
            all_repo_scores_failed = bool(repo_results) and all(
                result is None for _name, result, _error in repo_results
            )
            fallback_messages: list[str] = []
            for full_name, result, error_text in repo_results:
                ctx = contexts[full_name]
                signals = ctx.signals
                fallback = result is None
                deterministic_repo = False
                if fallback:
                    repo_scoring_fallbacks += 1
                    failure_text = error_text or "repo score unavailable"
                    fallback_messages.append(failure_text)
                    why = fallback_why_contribute(ctx.repo, signals, profile)
                    if all_repo_scores_failed or ai_offline:
                        # Fully offline / failing AI: use the pure deterministic
                        # repo score from pushed_at, PR speed, outside merge
                        # rate, and PR queue signals.
                        base = deterministic_repo_fit_score(
                            ctx.repo,
                            signals,
                            profile,
                            now=now,
                            max_open_prs=settings.max_open_prs_per_repo,
                        )
                        adjustment = 0
                        final = base
                        deterministic_repo = True
                        deterministic_repos += 1
                    else:
                        base = fallback_repo_fit_score()
                        adjustment = repo_signal_adjustment(
                            stars=ctx.repo.stars,
                            speed=signals.maintainer_speed,
                            friendliness=signals.first_time_friendliness,
                            commits_last_30d=signals.commits_last_30d,
                            open_prs=signals.open_prs,
                            has_contributing=signals.has_contributing,
                            has_ci=signals.has_ci,
                            has_tests=signals.has_tests,
                            max_open_prs=settings.max_open_prs_per_repo,
                        )
                        final = max(0, min(100, base + adjustment))
                else:
                    base = result.repo_fit_score
                    why = result.why_contribute
                    adjustment = repo_signal_adjustment(
                        stars=ctx.repo.stars,
                        speed=signals.maintainer_speed,
                        friendliness=signals.first_time_friendliness,
                        commits_last_30d=signals.commits_last_30d,
                        open_prs=signals.open_prs,
                        has_contributing=signals.has_contributing,
                        has_ci=signals.has_ci,
                        has_tests=signals.has_tests,
                        max_open_prs=settings.max_open_prs_per_repo,
                    )
                    final = max(0, min(100, base + adjustment))
                repeat_boost = repeat_contributor_boost(ctx.repo, done_repos)
                if repeat_boost:
                    final = max(0, min(100, final + repeat_boost))
                repo_fit_scores[full_name] = final
                repo_whys[full_name] = why
                repo_progress["n"] += 1
                await send(
                    "repo_scored",
                    "repo_scoring",
                    f"{final}/100 · {full_name} — {why}",
                    {
                        "repo_full_name": full_name,
                        "repo_stars": ctx.repo.stars,
                        "repo_fit_score": final,
                        "base_repo_fit_score": base,
                        "signal_adjustment": adjustment,
                        "why_contribute": why,
                        "maintainer_speed": signals.maintainer_speed,
                        "median_merge_hours": signals.median_merge_hours,
                        "first_time_friendliness": signals.first_time_friendliness,
                        "commits_last_30d": signals.commits_last_30d,
                        "open_prs": signals.open_prs,
                        "fallback": fallback,
                        "deterministic": deterministic_repo,
                        "scored": repo_progress["n"],
                        "total": repo_total,
                    },
                )
            if repo_scoring_fallbacks and not ai_offline:
                unique_fallbacks = list(dict.fromkeys(fallback_messages))
                add_warning(
                    f"{repo_scoring_fallbacks} of {repo_total} repo score(s) fell back to heuristic estimates: {unique_fallbacks[0]}"
                )
        elif not candidates:
            await send("stage_progress", "repo_scoring", "No repositories survived the filters, so nothing to score.")

        # ---------------- Stage 5: issue ranking (AI + deterministic fallback) ----------------
        scored: list[RankedIssue] = []
        scoring_failures = 0
        deterministic_issues = 0
        preference_adjusted = 0
        exploration_picks = 0
        scored_counter = {"n": 0}
        failure_messages: list[str] = []
        if candidates:
            await send("stage_started", "scoring", f"Scoring {len(candidates)} issues one by one with {self.llm.model}…")

            async def score_one(candidate: _Candidate) -> tuple[RankedIssue, str | None]:
                nonlocal ai_successes, scoring_failures, deterministic_issues
                nonlocal preference_adjusted, exploration_picks
                ctx = contexts.get(candidate.repo.full_name)
                signals = ctx.signals if ctx else RepoSignals()
                failure_text: str | None = None
                deterministic = False
                try:
                    triage = await call_ai(self.llm.triage(profile, candidate.issue, candidate.repo))
                    ai_successes += 1
                except Exception as exc:  # noqa: BLE001 - deterministic fallback on any AI failure
                    failure_text = describe_error(exc)
                    scoring_failures += 1
                    deterministic_issues += 1
                    deterministic = True
                    if not isinstance(exc, _AIOfflineError):
                        mark_ai_failure(
                            f"issue scoring {candidate.repo.full_name}#{candidate.issue.number}: {describe_error(exc)}"
                        )
                    triage = deterministic_triage(
                        candidate.issue,
                        candidate.repo,
                        signals,
                        profile,
                        now=now,
                        max_open_prs=settings.max_open_prs_per_repo,
                    )
                base_score = triage.fit_score
                key = issue_identity(
                    candidate.repo.full_name, candidate.issue.number, candidate.issue.url
                )
                tags = extract_candidate_tags(candidate.issue, candidate.repo, triage.skills_needed)
                adjustment = apply_preference_weighting(
                    base_score, key=key, tags=tags, weights=preference_weights
                )
                if adjustment.delta:
                    preference_adjusted += 1
                if adjustment.exploration:
                    exploration_picks += 1
                ranked = RankedIssue(
                    issue=candidate.issue,
                    repo=candidate.repo,
                    fit_score=adjustment.score,
                    base_score=base_score,
                    preference_delta=adjustment.delta,
                    exploration=adjustment.exploration,
                    deterministic=deterministic,
                    summary=triage.summary,
                    skills_needed=triage.skills_needed,
                    estimated_effort=triage.estimated_effort,
                    red_flags=triage.red_flags,
                    game_plan=None,
                    health=candidate.health,
                )
                scored_counter["n"] += 1
                await send(
                    "issue_scored",
                    "scoring",
                    f"{ranked.fit_score}/100 · {candidate.repo.full_name}#{candidate.issue.number} — {candidate.issue.title}",
                    {
                        "repo_full_name": candidate.repo.full_name,
                        "repo_stars": candidate.repo.stars,
                        "repo_fit_score": repo_fit_scores.get(candidate.repo.full_name, 0),
                        "issue_number": candidate.issue.number,
                        "title": candidate.issue.title,
                        "url": candidate.issue.url,
                        "fit_score": ranked.fit_score,
                        "base_score": base_score,
                        "preference_delta": adjustment.delta,
                        "exploration": adjustment.exploration,
                        "deterministic": deterministic,
                        "estimated_effort": ranked.estimated_effort,
                        "summary": ranked.summary,
                        "skills_needed": ranked.skills_needed,
                        "scored": scored_counter["n"],
                        "total": len(candidates),
                    },
                )
                return ranked, failure_text

            score_results = await asyncio.gather(*(score_one(c) for c in candidates))
            for ranked, failure_text in score_results:
                scored.append(ranked)
                if failure_text:
                    failure_messages.append(failure_text)
            if scoring_failures and not ai_offline:
                unique_failures = list(dict.fromkeys(failure_messages))
                add_warning(
                    f"{scoring_failures} of {len(candidates)} issue(s) could not be scored; "
                    f"used deterministic fallback: {unique_failures[0]}"
                )
        else:
            await send("stage_progress", "scoring", "No issues passed the health filters, so nothing to score.")

        # Issue fit leads; repo fit breaks ties, and smaller repos win remaining ties.
        scored.sort(
            key=lambda r: (
                -r.fit_score,
                -repo_fit_scores.get(r.repo.full_name, 0),
                r.repo.stars,
                r.repo.full_name.lower(),
                r.issue.number,
            )
        )
        top_picks = scored[: settings.max_game_plans]

        # ---------------- Stage 6: PR game plans (top N only) ----------------
        if top_picks:
            await send("stage_started", "game_plans", f"Writing PR game plans for the top {len(top_picks)} issue(s)…")

            async def plan_one(ranked: RankedIssue) -> None:
                nonlocal ai_successes
                repo = ranked.repo
                ctx = contexts.get(repo.full_name)
                tree: list[str] = []
                if ctx and ctx.tree:
                    tree = ctx.tree
                else:
                    try:
                        tree = await self.github.get_repo_tree(repo.full_name, repo.default_branch, max_entries=settings.game_plan_tree_entries)
                    except GitHubRateLimitError as exc:
                        add_warning(f"GitHub rate limit while reading the file tree of {repo.full_name}: {exc}")
                    except GitHubError as exc:
                        add_warning(f"Could not read the file tree of {repo.full_name}: {exc}")
                docs_snippets: dict[str, str] = {}
                if ctx and ctx.readme_text:
                    docs_snippets["README"] = truncate(ctx.readme_text, 2500)
                contributing_path = ctx.contributing_path if ctx else None
                excerpt = ctx.contributing_excerpt if ctx else None
                if contributing_path:
                    try:
                        text = await self.github.get_file_text(repo.full_name, contributing_path)
                        if text:
                            docs_snippets[contributing_path] = truncate(text, 2500)
                            excerpt = excerpt or docs_snippets[contributing_path]
                    except GitHubError as exc:
                        add_warning(f"Could not load {contributing_path} for {repo.full_name}: {exc}")
                try:
                    plan = await call_ai(
                        self.llm.game_plan(profile, ranked.issue, repo, tree, contributing_path, docs_snippets)
                    )
                    ai_successes += 1
                except Exception as exc:  # noqa: BLE001 - deterministic game plan fallback
                    if not isinstance(exc, _AIOfflineError):
                        mark_ai_failure(f"game plan {repo.full_name}#{ranked.issue.number}: {describe_error(exc)}")
                        add_warning(
                            f"Game plan for {repo.full_name}#{ranked.issue.number} fell back to deterministic steps: {describe_error(exc)}"
                        )
                    try:
                        plan = deterministic_game_plan(
                            ranked.issue,
                            repo,
                            tree,
                            contributing_path=contributing_path,
                            contributing_excerpt=excerpt,
                        )
                    except Exception as fallback_exc:  # noqa: BLE001 - plan is non-fatal
                        add_warning(
                            f"Game plan failed for {repo.full_name}#{ranked.issue.number}: {fallback_exc}"
                        )
                        return
                ranked.game_plan = plan
                await send(
                    "stage_progress",
                    "game_plans",
                    f"Game plan ready for {repo.full_name}#{ranked.issue.number}.",
                    {"repo_full_name": repo.full_name, "issue_number": ranked.issue.number},
                )

            await asyncio.gather(*(plan_one(pick) for pick in top_picks))
            missing_plans = [p for p in top_picks if p.game_plan is None]
            if missing_plans:
                add_warning(f"{len(missing_plans)} of {len(top_picks)} game plan(s) could not be generated.")
            else:
                await send("stage_progress", "game_plans", "All game plans are ready.")

        # ---------------- Assemble ----------------
        grouped: dict[str, list[RankedIssue]] = {}
        repo_metas: dict[str, RepoMeta] = {}
        for ranked in scored:
            grouped.setdefault(ranked.repo.full_name, []).append(ranked)
            repo_metas[ranked.repo.full_name] = ranked.repo
        repos_ranked = [
            RankedRepo(
                repo=repo_metas[name],
                issues=sorted(items, key=lambda r: (-r.fit_score, r.issue.number)),
            )
            for name, items in grouped.items()
        ]
        repos_ranked.sort(
            key=lambda r: (
                -repo_fit_scores.get(r.repo.full_name, 0),
                -r.best_score,
                r.repo.stars,
                r.repo.full_name.lower(),
            )
        )

        top_repos: list[TopRepo] = []
        for name, items in grouped.items():
            repo = repo_metas[name]
            ctx = contexts.get(name)
            signals = ctx.signals if ctx else RepoSignals()
            starter_issues = sorted(items, key=lambda r: (-r.fit_score, r.issue.number))[:3]
            top_repos.append(
                TopRepo(
                    full_name=repo.full_name,
                    html_url=repo.html_url,
                    description=repo.description,
                    default_branch=repo.default_branch,
                    language=repo.language,
                    topics=repo.topics,
                    license=repo.license,
                    forks=repo.forks,
                    stars=repo.stars,
                    last_pushed_at=repo.pushed_at,
                    repo_fit_score=repo_fit_scores.get(name, 0),
                    why_contribute=repo_whys.get(name, ""),
                    maintainer_speed=signals.maintainer_speed,
                    median_merge_hours=signals.median_merge_hours,
                    first_time_friendliness=signals.first_time_friendliness,
                    closed_prs_sampled=signals.closed_prs_sampled,
                    merged_prs_sampled=signals.merged_prs_sampled,
                    outside_merged_prs=signals.outside_merged_prs,
                    commits_last_30d=signals.commits_last_30d,
                    open_prs=signals.open_prs,
                    has_contributing=signals.has_contributing,
                    contributing_path=ctx.contributing_path if ctx else None,
                    contributing_excerpt=ctx.contributing_excerpt if ctx else None,
                    open_beginner_issues_count=signals.open_beginner_issues_count,
                    starter_issues=starter_issues,
                )
            )
        best_by_repo = {r.repo.full_name: r.best_score for r in repos_ranked}
        top_repos.sort(
            key=lambda r: (
                -r.repo_fit_score,
                -best_by_repo.get(r.full_name, 0),
                r.stars,
                r.full_name.lower(),
            )
        )

        if ai_offline:
            mode = "deterministic"
            mode_reason = (
                f"AI endpoint unreachable ({ai_offline_detail}); "
                "switched to GitHub-API-only deterministic pipeline"
            )
        elif not ai_failures:
            mode = "ai"
            mode_reason = None
        else:
            first_failure = ai_failures[0][:240]
            if ai_successes == 0:
                mode = "deterministic"
                mode_reason = (
                    f"AI unavailable for {len(ai_failures)} step(s); "
                    f"using GitHub-API-only deterministic pipeline ({first_failure})"
                )
            else:
                mode = "hybrid"
                mode_reason = (
                    f"{len(ai_failures)} AI call(s) fell back to deterministic mode ({first_failure})"
                )
        stats = ScanStats(
            discovered_issues=discovered_total,
            deduped_issues=deduped_total,
            hidden_by_feedback=hidden_by_feedback,
            unique_repos=unique_repos_count,
            web_repos_found=len(web_repos),
            issues_checked=issues_checked,
            issues_passed_filters=issues_passed_filters,
            issues_scored=len(scored),
            scoring_failures=scoring_failures,
            deterministic_issues=deterministic_issues,
            repos_scored=len(repo_fit_scores),
            repo_scoring_fallbacks=repo_scoring_fallbacks,
            deterministic_repos=deterministic_repos,
            preference_adjusted=preference_adjusted,
            exploration_picks=exploration_picks,
            llm_calls=self.llm.calls - llm_calls_start,
            rejection_counts=dict(rejection_counts),
            duration_seconds=round(time.perf_counter() - start, 2),
        )
        return ScanResult(
            scan_id=scan_id,
            profile=profile,
            mode=mode,
            mode_reason=mode_reason,
            repos=repos_ranked,
            top_repos=top_repos,
            top_picks=top_picks,
            github_queries=github_queries,
            web_queries=web_queries,
            stats=stats,
            warnings=warnings,
            trace=list(traces or []),
        )
