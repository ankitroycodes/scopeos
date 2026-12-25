"""Repository Inspector: repo health, open-issue analysis, and proactive PR ideas.

The inspector reuses the same GitHub metadata, deterministic scoring helpers,
and LLM wrapper as the scan pipeline, but focuses on one explicitly requested
repository.  When the model is offline (or unavailable), every track falls back
to deterministic analysis built only from GitHub API data.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .config import Settings
from .deterministic import deterministic_game_plan, deterministic_triage
from .github_client import (
    GitHubError,
    GitHubNotFound,
    GitHubRateLimitError,
    RepoDocs,
    map_closed_pull,
    map_issue,
)
from .llm_client import (
    LLMError,
    capture_llm_traces,
    is_context_length_error,
    is_offline_error,
    is_truncated_output_error,
)
from .preferences import issue_identity
from .prompts import (
    INSPECTOR_PROMPT_CONTRIBUTING_CHARS,
    INSPECTOR_PROMPT_MANIFEST_CHARS,
    INSPECTOR_PROMPT_MAX_MANIFESTS,
    INSPECTOR_PROMPT_MAX_WORKFLOWS,
    INSPECTOR_PROMPT_README_CHARS,
    INSPECTOR_PROMPT_TOP_LEVEL_CHARS,
    INSPECTOR_PROMPT_TOP_LEVEL_ENTRIES,
    INSPECTOR_PROMPT_TREE_CHARS,
    INSPECTOR_PROMPT_TREE_ENTRIES,
    INSPECTOR_PROMPT_WORKFLOW_CHARS,
    truncate,
)
from .repo_policy import detect_ci_workflows, detect_has_tests, summarize_closed_pulls
from .schemas import (
    CiStatus,
    ClosedPR,
    Effort,
    GamePlan,
    InspectorAIResult,
    InspectorIssueAnalysis,
    InspectorOpportunity,
    InspectedIssue,
    IssueCandidate,
    IssueFeedback,
    LLMTrace,
    Profile,
    RepoInspectResult,
    RepoMeta,
    RepoSignals,
    TestabilityLabel,
    normalize_repo_ref,
    utcnow,
)

logger = logging.getLogger(__name__)

INSPECTOR_OFFLINE_WARNING = "AI endpoint unreachable; switched to deterministic mode."
INSPECTOR_CONTEXT_LIMIT_WARNING = "Prompt exceeded the model context window; switched to deterministic mode."
INSPECTOR_TRUNCATED_WARNING = "AI response was truncated at the token limit; switched to deterministic mode."
COMMIT_WINDOW_DAYS = 30
INSPECTOR_TREE_ENTRIES = 240
MAX_OPPORTUNITIES = 6
MIN_OPPORTUNITIES = 3


class InspectorError(RuntimeError):
    """Base error for repository inspection."""


class RepoNotFoundError(InspectorError):
    """The requested repository does not exist or is not accessible."""


class InspectorGitHubError(InspectorError):
    """GitHub failed while loading the repository."""


# ---------------------------------------------------------------------------
# Context gathering
# ---------------------------------------------------------------------------


@dataclass
class InspectorContext:
    repo: RepoMeta
    languages: dict[str, int] = field(default_factory=dict)
    stack: list[str] = field(default_factory=list)
    signals: RepoSignals = field(default_factory=RepoSignals)
    tree: list[str] = field(default_factory=list)
    top_level_tree: list[str] = field(default_factory=list)
    docs: RepoDocs = field(default_factory=RepoDocs)
    contributing_excerpt: str | None = None
    readme_excerpt: str | None = None
    manifests: dict[str, str] = field(default_factory=dict)
    workflow_texts: dict[str, str] = field(default_factory=dict)
    ci_workflows: list[str] = field(default_factory=list)
    ci_status: CiStatus = "unknown"
    has_tests: bool = False
    docs_snippets: dict[str, str] = field(default_factory=dict)
    deterministic_opportunities: list[InspectorOpportunity] = field(default_factory=list)

    @property
    def has_contributing(self) -> bool:
        return bool(self.docs.contributing_path)

    @property
    def contributing_path(self) -> str | None:
        return self.docs.contributing_path

    def llm_context(self) -> dict[str, Any]:
        """Return trimmed copies of repo context for prompt construction.

        Full context stays on the dataclass for deterministic analysis; only
        compact excerpts are handed to the model prompt.
        """
        docs_snippets: dict[str, str] = {}
        for name, text in list(self.docs_snippets.items())[:3]:
            if not text:
                continue
            limit = (
                INSPECTOR_PROMPT_README_CHARS
                if str(name).upper().startswith("README")
                else INSPECTOR_PROMPT_CONTRIBUTING_CHARS
            )
            clipped = truncate(text, limit)
            if clipped:
                docs_snippets[str(name)] = clipped
        manifests = {
            str(name): truncate(text, INSPECTOR_PROMPT_MANIFEST_CHARS)
            for name, text in list(self.manifests.items())[:INSPECTOR_PROMPT_MAX_MANIFESTS]
            if text
        }
        workflows = {
            str(name): truncate(text, INSPECTOR_PROMPT_WORKFLOW_CHARS)
            for name, text in list(self.workflow_texts.items())[:INSPECTOR_PROMPT_MAX_WORKFLOWS]
            if text
        }

        def bounded(items: list[str], max_count: int, max_chars: int) -> list[str]:
            chosen: list[str] = []
            used = 0
            for raw in items[:max_count]:
                text = " ".join(str(raw).split())
                if not text:
                    continue
                if len(text) > 220:
                    text = text[:220] + "…"
                if chosen and used + len(text) + 1 > max_chars:
                    break
                chosen.append(text)
                used += len(text) + 1
            return chosen

        return {
            "languages": self.languages,
            "stack": self.stack,
            "signals": self.signals,
            "ci_status": self.ci_status,
            "ci_workflows": self.ci_workflows,
            "has_contributing": self.has_contributing,
            "contributing_path": self.contributing_path,
            "has_tests": self.has_tests,
            "top_level_tree": bounded(
                self.top_level_tree,
                INSPECTOR_PROMPT_TOP_LEVEL_ENTRIES,
                INSPECTOR_PROMPT_TOP_LEVEL_CHARS,
            ),
            "tree": bounded(
                self.tree, INSPECTOR_PROMPT_TREE_ENTRIES, INSPECTOR_PROMPT_TREE_CHARS
            ),
            "docs_snippets": docs_snippets,
            "manifests": manifests,
            "workflow_texts": workflows,
            "deterministic_opportunities": self.deterministic_opportunities,
        }


def _dedupe_text(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = " ".join(str(item or "").split())
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            result.append(text)
    return result


def _top_level_tree(tree: list[str]) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for path in tree:
        cleaned = str(path or "").strip("/")
        if not cleaned:
            continue
        first = cleaned.split("/", 1)[0]
        if first and first.lower() not in seen:
            seen.add(first.lower())
            names.append(first)
    return names[:60]


def _stack_names(languages: dict[str, int], repo: RepoMeta) -> list[str]:
    ordered = list(languages.keys())
    if repo.language and repo.language not in ordered:
        ordered.insert(0, repo.language)
    ordered.extend(repo.topics[:4])
    compiled: list[str] = []
    seen: set[str] = set()
    for item in ordered:
        cleaned = str(item or "").strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            compiled.append(cleaned)
        if len(compiled) >= 6:
            break
    return compiled


def _ci_status_from_runs(runs: list[dict[str, Any]]) -> CiStatus:
    if not runs:
        return "configured"
    latest = max(
        runs,
        key=lambda run: str(run.get("updated_at") or run.get("created_at") or ""),
    )
    status = str(latest.get("status") or "").strip().lower()
    conclusion = str(latest.get("conclusion") or "").strip().lower()
    if status in {"queued", "in_progress", "waiting", "requested", "pending"}:
        return "running"
    if conclusion in {"success", "neutral", "skipped"}:
        return "passing"
    if conclusion in {
        "failure",
        "timed_out",
        "cancelled",
        "action_required",
        "startup_failure",
        "stale",
    }:
        return "failing"
    if conclusion == "success":
        return "passing"
    return "configured"


async def gather_inspector_context(
    github: Any,
    settings: Settings,
    repo_ref: str,
    *,
    max_issues: int = 8,
    now: datetime | None = None,
) -> tuple[InspectorContext, list[IssueCandidate], list[str]]:
    """Load metadata, context files, and open issues with per-call grace."""
    now = now or utcnow()
    try:
        full_ref = normalize_repo_ref(repo_ref)
    except ValueError as exc:
        raise InspectorError(str(exc)) from exc

    get_repo = getattr(github, "get_repo", None)
    if not callable(get_repo):
        raise InspectorGitHubError("GitHub client is not configured.")
    try:
        repo = await get_repo(full_ref)
    except GitHubNotFound as exc:
        raise RepoNotFoundError(f"Repository {full_ref} was not found on GitHub.") from exc
    except GitHubRateLimitError as exc:
        raise InspectorGitHubError(f"GitHub rate limit hit while loading {full_ref}: {exc}") from exc
    except GitHubError as exc:
        raise InspectorGitHubError(f"Could not load {full_ref} from GitHub: {exc}") from exc
    except Exception as exc:  # noqa: BLE001 - fake/mock clients may raise arbitrary errors
        raise InspectorGitHubError(f"Could not load {full_ref} from GitHub: {exc}") from exc
    if repo is None:
        raise RepoNotFoundError(f"Repository {full_ref} was not found on GitHub.")
    repo = repo if isinstance(repo, RepoMeta) else RepoMeta.model_validate(repo)
    full_name = repo.full_name

    warnings: list[str] = []

    def warn(text: str) -> None:
        if text and text not in warnings:
            warnings.append(text)

    async def load(label: str, factory: Any, default: Any) -> Any:
        if not callable(factory):
            return default
        try:
            return await factory()
        except Exception as exc:  # noqa: BLE001 - optional repo context is non-fatal
            warn(f"Could not load {label} for {full_name}: {exc}")
            return default

    async def _docs() -> RepoDocs:
        if callable(getattr(github, "get_repo_docs", None)):
            result = await github.get_repo_docs(full_name)
            return result if isinstance(result, RepoDocs) else RepoDocs.model_validate(result)
        contributing = None
        readme = None
        if callable(getattr(github, "find_contributing", None)):
            try:
                contributing = await github.find_contributing(full_name)
            except Exception:  # noqa: BLE001
                contributing = None
        if callable(getattr(github, "get_readme", None)):
            try:
                readme = await github.get_readme(full_name)
            except Exception:  # noqa: BLE001
                readme = None
        return RepoDocs(contributing_path=contributing, readme_text=readme)

    async def _tree() -> list[str]:
        method = getattr(github, "get_repo_tree", None)
        if not callable(method):
            return []
        result = await method(
            full_name,
            repo.default_branch,
            max_entries=max(INSPECTOR_TREE_ENTRIES, settings.game_plan_tree_entries),
        )
        if not isinstance(result, list):
            return []
        return [str(path) for path in result if str(path or "").strip()]

    async def _languages() -> dict[str, int]:
        method = getattr(github, "get_languages", None)
        if not callable(method):
            return {}
        result = await method(full_name)
        if not isinstance(result, dict):
            return {}
        cleaned: dict[str, int] = {}
        for name, value in result.items():
            try:
                count = int(value)
            except (TypeError, ValueError):
                continue
            if isinstance(name, str) and name.strip() and count > 0:
                cleaned[name] = count
        return cleaned

    async def _open_pulls() -> int | None:
        method = getattr(github, "count_open_pulls", None)
        if not callable(method):
            return None
        value = await method(full_name, cap=settings.max_open_prs_per_repo)
        return int(value) if isinstance(value, (int, float)) else None

    async def _closed_pulls() -> list[Any]:
        method = getattr(github, "get_recent_closed_pulls", None)
        if not callable(method):
            return []
        result = await method(full_name, limit=settings.pr_sample_size)
        return result if isinstance(result, list) else []

    async def _commits() -> int | None:
        method = getattr(github, "count_recent_commits", None)
        if not callable(method):
            return None
        since = now - timedelta(days=COMMIT_WINDOW_DAYS)
        value = await method(full_name, since=since, cap=100)
        return int(value) if isinstance(value, (int, float)) else None

    fetch_limit = max(max_issues * 2, max_issues + 10, 20)

    async def _open_issues() -> list[IssueCandidate]:
        method = getattr(github, "get_open_issues", None)
        if callable(method):
            result = await method(full_name, limit=fetch_limit)
        else:
            method = getattr(github, "get_recent_open_issues", None)
            if not callable(method):
                return []
            result = await method(full_name, limit=fetch_limit)
        if not isinstance(result, list):
            return []
        issues: list[IssueCandidate] = []
        for item in result:
            if isinstance(item, IssueCandidate):
                issues.append(item)
            elif isinstance(item, dict):
                if "pull_request" in item:
                    continue
                try:
                    issues.append(map_issue(item, repo_full_name=full_name))
                except Exception:
                    continue
        return issues

    gather_names = ("docs", "tree", "languages", "open_prs", "closed_pulls", "commits", "open_issues")
    results = await asyncio.gather(
        load("docs", _docs, RepoDocs()),
        load("file tree", _tree, []),
        load("languages", _languages, {}),
        load("open pull requests", _open_pulls, None),
        load("recent closed pull requests", _closed_pulls, []),
        load("recent commits", _commits, None),
        load("open issues", _open_issues, []),
    )
    docs, tree, languages, open_prs_raw, closed_pulls_raw, commits, raw_issues = results
    if not isinstance(docs, RepoDocs):
        docs = RepoDocs()
    tree = [str(path) for path in tree] if isinstance(tree, list) else []
    languages = languages if isinstance(languages, dict) else {}
    open_prs = open_prs_raw if isinstance(open_prs_raw, int) else None
    commits = commits if isinstance(commits, int) else None
    if not languages and repo.language:
        languages = {repo.language: 100}

    ci_workflows = detect_ci_workflows(tree)
    tree_ok = bool(tree) or (
        callable(getattr(github, "get_repo_tree", None)) and not any("file tree" in w for w in warnings)
    )

    manifest_paths = [
        path for path in tree if path.lower() in {"package.json", "pyproject.toml"}
    ][:2]
    workflow_paths = ci_workflows[:2]
    get_file_text = getattr(github, "get_file_text", None)
    file_paths: list[tuple[str, str]] = []
    if callable(get_file_text):
        if docs.contributing_path:
            file_paths.append(("contributing", docs.contributing_path))
        file_paths.extend(("manifest", path) for path in manifest_paths)
        file_paths.extend(("workflow", path) for path in workflow_paths)

    async def _file(kind: str, path: str) -> tuple[str, str, str | None]:
        if not callable(get_file_text):
            return kind, path, None
        try:
            text = await get_file_text(full_name, path)
        except Exception as exc:  # noqa: BLE001 - optional file contents
            warn(f"Could not load {path} for {full_name}: {exc}")
            return kind, path, None
        return kind, path, text if isinstance(text, str) and text.strip() else None

    fetched_files = await asyncio.gather(*(_file(kind, path) for kind, path in file_paths))
    contributing_excerpt: str | None = None
    readme_excerpt: str | None = None
    manifests: dict[str, str] = {}
    workflow_texts: dict[str, str] = {}
    for kind, path, text in fetched_files:
        if kind == "contributing" and text:
            contributing_excerpt = truncate(text, 1400)
        elif kind == "manifest" and text:
            manifests[path] = text
        elif kind == "workflow" and text:
            workflow_texts[path] = text

    if docs.readme_text:
        readme_excerpt = truncate(docs.readme_text, 2600)
    contributing_path = docs.contributing_path
    if not contributing_path:
        for path in tree:
            base = path.rsplit("/", 1)[-1].lower()
            if path.count("/") == 0 and base.startswith("contributing"):
                contributing_path = path
                break
        if contributing_path and contributing_excerpt is None and callable(get_file_text):
            _kind, _path, text = await _file("contributing", contributing_path)
            if text:
                contributing_excerpt = truncate(text, 1400)

    has_tests = detect_has_tests(tree, manifests)
    closed_pulls: list[ClosedPR] = []
    if isinstance(closed_pulls_raw, list):
        for item in closed_pulls_raw:
            if isinstance(item, ClosedPR):
                closed_pulls.append(item)
            elif isinstance(item, dict):
                try:
                    closed_pulls.append(map_closed_pull(item))
                except Exception:
                    continue
    pull_summary = summarize_closed_pulls(closed_pulls, sample_size=settings.pr_sample_size)

    if ci_workflows:
        runs: list[dict[str, Any]] = []
        method = getattr(github, "get_ci_runs", None)
        if callable(method):
            try:
                result = await method(full_name, limit=5)
                if isinstance(result, list):
                    runs = [run for run in result if isinstance(run, dict)]
            except Exception:  # noqa: BLE001 - Actions API may be unavailable/unauthorized
                runs = []
        ci_status: CiStatus = _ci_status_from_runs(runs) if runs else "configured"
    else:
        ci_status = "none" if tree_ok else "unknown"

    open_issue_candidates = raw_issues if isinstance(raw_issues, list) else []
    beginner_count = sum(
        1
        for issue in open_issue_candidates
        if {"good first issue", "help wanted"}
        & {" ".join(label.strip().lower().split()) for label in issue.labels}
    )
    signals = RepoSignals(
        open_prs=open_prs,
        closed_prs_sampled=pull_summary.sampled,
        merged_prs_sampled=pull_summary.merged,
        outside_merged_prs=pull_summary.outside_merged,
        median_merge_hours=pull_summary.median_hours,
        maintainer_speed=pull_summary.speed,
        first_time_friendliness=pull_summary.friendliness,
        commits_last_30d=commits,
        has_contributing=bool(contributing_path),
        has_ci=bool(ci_workflows),
        has_tests=has_tests,
        open_beginner_issues_count=beginner_count,
    )

    docs_snippets: dict[str, str] = {}
    if docs.readme_text:
        docs_snippets["README"] = truncate(docs.readme_text, 2600)
    if contributing_excerpt:
        docs_snippets[contributing_path or "CONTRIBUTING"] = contributing_excerpt

    ctx = InspectorContext(
        repo=repo,
        languages=languages,
        stack=_stack_names(languages, repo),
        signals=signals,
        tree=tree,
        top_level_tree=_top_level_tree(tree),
        docs=RepoDocs(contributing_path=contributing_path, readme_text=docs.readme_text),
        contributing_excerpt=contributing_excerpt,
        readme_excerpt=readme_excerpt,
        manifests=manifests,
        workflow_texts=workflow_texts,
        ci_workflows=ci_workflows,
        ci_status=ci_status,
        has_tests=has_tests,
        docs_snippets=docs_snippets,
    )
    ctx.deterministic_opportunities = build_deterministic_opportunities(ctx)
    return ctx, open_issue_candidates, warnings


# ---------------------------------------------------------------------------
# Track A: deterministic open-issue analysis
# ---------------------------------------------------------------------------

_BUG_RE = re.compile(
    r"\b(?:bug|crash(?:es|ing)?|error|exception|traceback|fails?|failing|broken|not working|regression|wrong|panic)\b",
    re.IGNORECASE,
)
_REPRO_MARKERS = (
    "reproduc",
    "steps to",
    "steps:",
    "expected",
    "actual",
    "traceback",
    "stack trace",
    "error:",
    "exception",
    "```",
    "logs",
    "observed",
    "when i",
    "minimal",
)
_CLAIM_LABELS = {
    "assigned",
    "in progress",
    "work in progress",
    "wip",
    "taken",
    "claimed",
    "claimed by contributor",
    "in-progress",
}
_CLAIM_TEXT_RE = re.compile(
    r"\b(?:i(?:'d| would) like to (?:work on|take|fix|claim)|i(?:'m| am) working on|"
    r"please assign me|assigned to me|claiming this|i(?:'ll| will) take this)\b",
    re.IGNORECASE,
)
_TEST_LABELS = {"test", "tests", "testing", "unit tests", "integration tests", "e2e", "qa"}
_DOC_LABELS = {"documentation", "docs", "doc", "readme", "typo", "translation"}
_FILE_REF_RE = re.compile(
    r"(?:`[^`\n]+\.[A-Za-z0-9]{1,8}`|\b[\w-]+/[\w./-]+\.[A-Za-z0-9]{1,8}\b|\b[\w-]+\.[A-Za-z0-9]{1,8}\b)"
)
_OPEN_ENDED_RE = re.compile(
    r"\b(?:rfc|proposal|brainstorm|design doc|needs? design|architecture|rewrite|redesign|large refactor)\b",
    re.IGNORECASE,
)


def _normalized_labels(issue: IssueCandidate) -> set[str]:
    return {" ".join(str(label).strip().lower().split()) for label in issue.labels or []}


def _is_bug_like(issue: IssueCandidate) -> bool:
    labels = _normalized_labels(issue)
    return "bug" in labels or bool(_BUG_RE.search(issue.title or ""))


def _missing_reproduction(issue: IssueCandidate) -> bool:
    if not _is_bug_like(issue):
        return False
    body = (issue.body or "").strip()
    if len(body) < 60:
        return True
    lower = body.lower()
    return not any(marker in lower for marker in _REPRO_MARKERS)


def _clear_reproduction(issue: IssueCandidate) -> bool:
    if not _is_bug_like(issue):
        return False
    body = (issue.body or "").strip()
    lower = body.lower()
    return len(body) >= 60 and any(marker in lower for marker in _REPRO_MARKERS)


def _assigned_flag(issue: IssueCandidate) -> str | None:
    if issue.assignees:
        names = ", @".join(str(name) for name in issue.assignees[:2] if str(name).strip())
        if names:
            return f"Already assigned to @{names}"
        return "Issue already has an assignee"
    labels = _normalized_labels(issue)
    claimed = sorted(labels & _CLAIM_LABELS)
    if claimed:
        return f"Labeled '{claimed[0]}' — may already be claimed"
    text = f"{issue.title}\n{issue.body or ''}"
    if _CLAIM_TEXT_RE.search(text):
        return "Issue may already be claimed in the description"
    return None


def assess_testability(
    issue: IssueCandidate,
    signals: RepoSignals,
    *,
    has_tests: bool,
    missing_repro: bool,
    red_flags: list[str],
) -> tuple[TestabilityLabel, str]:
    labels = _normalized_labels(issue)
    body = (issue.body or "").strip()
    lower_body = body.lower()
    points = 0
    reasons: list[str] = []

    if has_tests:
        points += 2
        reasons.append("the repo has an automated test suite")
    elif signals.has_ci:
        points += 1
        reasons.append("CI is configured")
    if labels & _TEST_LABELS or re.search(r"\b(?:test|tests|testing|coverage|flaky)\b", issue.title or "", re.I):
        points += 2
        reasons.append("the issue itself targets tests")
    if _clear_reproduction(issue):
        points += 2
        reasons.append("the body includes clear reproduction/expected behavior")
    if "```" in body or _FILE_REF_RE.search(body):
        points += 1
        reasons.append("it references code, logs, or file paths")
    if len(body) >= 200:
        points += 1
    if labels & _DOC_LABELS:
        points += 1
        reasons.append("docs/wording changes are easy to verify manually")
    if missing_repro:
        points -= 2
        reasons.append("no reproduction details were provided")
    if _OPEN_ENDED_RE.search(f"{issue.title}\n{body}"):
        points -= 2
        reasons.append("scope is open-ended")
    if any(flag.startswith("Platform-specific") for flag in red_flags):
        points -= 1
        reasons.append("verification may require a specific OS/platform")

    if points >= 4:
        label: TestabilityLabel = "high"
    elif points >= 2:
        label = "medium"
    else:
        label = "low"
        if not reasons:
            reasons.append("not enough concrete detail to define a reliable test")
    reason = "; ".join(dict.fromkeys(reasons))
    if reason:
        reason = reason[0].upper() + reason[1:] + "."
    return label, reason


def _inspector_profile(ctx: InspectorContext) -> Profile:
    languages: dict[str, float] = {}
    total = sum(max(0, count) for count in ctx.languages.values()) or 1
    for name, count in ctx.languages.items():
        languages[name] = count / total
    skills = [name for name in ctx.stack if name][:4]
    return Profile(
        handle=None,
        skills=skills,
        languages=languages,
        domains=list(ctx.repo.topics[:4]),
        domain_topics=list(ctx.repo.topics[:4]),
        source="manual",
    )


def analyze_issue_deterministic(
    issue: IssueCandidate,
    ctx: InspectorContext,
    profile: Profile,
    *,
    now: datetime,
    max_open_prs: int = 100,
) -> InspectedIssue:
    triage = deterministic_triage(
        issue,
        ctx.repo,
        ctx.signals,
        profile,
        now=now,
        max_open_prs=max_open_prs,
    )
    assigned = _assigned_flag(issue)
    missing_repro = _missing_reproduction(issue)
    extra_flags: list[str] = []
    if assigned:
        extra_flags.append(assigned)
    if missing_repro:
        extra_flags.append("Missing reproduction details in the issue body")
    red_flags = _dedupe_text([*triage.red_flags, *extra_flags])
    score = triage.fit_score
    if assigned:
        score = max(0, score - 25)
    if missing_repro:
        score = max(0, score - 5)
    testability, testability_reason = assess_testability(
        issue,
        ctx.signals,
        has_tests=ctx.has_tests,
        missing_repro=missing_repro,
        red_flags=red_flags,
    )
    game_plan = deterministic_game_plan(
        issue,
        ctx.repo,
        ctx.tree,
        contributing_path=ctx.contributing_path,
        contributing_excerpt=ctx.contributing_excerpt,
    )
    return InspectedIssue(
        issue=issue,
        repo=ctx.repo,
        fit_score=score,
        base_score=triage.fit_score,
        deterministic=True,
        summary=triage.summary,
        skills_needed=triage.skills_needed,
        estimated_effort=triage.estimated_effort,
        red_flags=red_flags,
        game_plan=game_plan,
        testability=testability,
        testability_reason=testability_reason,
    )


# ---------------------------------------------------------------------------
# Track B: deterministic unfiled PR opportunities
# ---------------------------------------------------------------------------

_SOURCE_EXTS = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".kts",
    ".swift",
    ".rb",
    ".php",
    ".cs",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".scala",
    ".dart",
    ".lua",
}
_SKIP_SOURCE_BASENAMES = {
    "__init__.py",
    "setup.py",
    "conftest.py",
    "manage.py",
    "types.d.ts",
    "vite.config.ts",
    "vite.config.js",
    "vitest.config.ts",
    "vitest.config.js",
    "jest.config.js",
    "jest.config.ts",
    "webpack.config.js",
    "next.config.js",
    "eslint.config.js",
    "tailwind.config.js",
    "postcss.config.js",
    "rollup.config.js",
}
_SKIP_SOURCE_DIRS = {
    ".github",
    ".git",
    "node_modules",
    "vendor",
    "dist",
    "build",
    "out",
    "coverage",
    "docs",
    "doc",
    "examples",
    "example",
    "samples",
    "migrations",
    "venv",
    ".venv",
    "tests",
    "test",
    "spec",
    "specs",
    "__tests__",
    "testing",
    "e2e",
}
_TEST_ROOT_DIRS = ("tests", "test", "spec", "__tests__")


def _is_test_path(path: str) -> bool:
    lower = path.lower()
    parts = [part for part in lower.split("/") if part]
    if any(part in _TEST_ROOT_DIRS for part in parts[:-1]):
        return True
    base = parts[-1] if parts else lower
    return (
        base.startswith("test_")
        or base.endswith(
            (
                "_test.py",
                "_test.go",
                "_test.rs",
                "_test.rb",
                "_test.dart",
                "_test.java",
                "_spec.rb",
                "_spec.ts",
                "_spec.js",
                ".test.ts",
                ".test.tsx",
                ".test.js",
                ".test.jsx",
                ".test.mjs",
                ".test.cjs",
                ".spec.ts",
                ".spec.tsx",
                ".spec.js",
                ".spec.jsx",
                ".spec.mjs",
                ".spec.cjs",
            )
        )
    )


def _source_files(tree: list[str]) -> list[str]:
    result: list[str] = []
    for path in tree:
        cleaned = str(path or "").strip("/")
        if not cleaned:
            continue
        lower = cleaned.lower()
        parts = lower.split("/")
        base = parts[-1]
        if any(part in _SKIP_SOURCE_DIRS for part in parts[:-1]):
            continue
        if base in _SKIP_SOURCE_BASENAMES or base.endswith((".d.ts", ".config.ts", ".config.js", ".min.js", ".min.css")):
            continue
        if _is_test_path(cleaned):
            continue
        if any(base.endswith(ext) for ext in _SOURCE_EXTS):
            result.append(cleaned)
    result.sort(key=lambda item: (item.count("/"), item.lower()))
    return result[:80]


def _manifest_by_name(manifests: dict[str, str], name: str) -> str | None:
    for path, text in manifests.items():
        if path.lower() == name.lower():
            return text
    return None


def _package_json(manifests: dict[str, str]) -> tuple[dict[str, Any] | None, str | None]:
    text = _manifest_by_name(manifests, "package.json")
    if not text:
        return None, None
    try:
        data = json.loads(text)
    except Exception:  # noqa: BLE001 - malformed manifest is ignored
        return None, text
    return (data if isinstance(data, dict) else None), text


def _package_manager(tree: list[str]) -> str:
    lower = {path.lower() for path in tree}
    if "pnpm-lock.yaml" in lower:
        return "pnpm"
    if "yarn.lock" in lower:
        return "yarn"
    if "bun.lockb" in lower or "bun.lock" in lower:
        return "bun"
    return "npm"


def _detect_test_command(ctx: InspectorContext) -> str | None:
    pkg, _raw = _package_json(ctx.manifests)
    pm = _package_manager(ctx.tree)
    if pkg is not None:
        scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
        test_script = str(scripts.get("test") or "").strip()
        if test_script and not re.search(r"no test specified|exit\s+1", test_script, re.I):
            return f"{pm} test"
        for script in ("test:unit", "unit", "vitest", "jest", "pytest"):
            if script in scripts:
                if pm == "npm":
                    return f"npm run {script}"
                return f"{pm} run {script}" if pm != "bun" else f"bun run {script}"
    pyproject = _manifest_by_name(ctx.manifests, "pyproject.toml") or ""
    has_python = bool(pyproject) or any(path.lower().endswith(".py") for path in ctx.tree)
    if has_python:
        if "pytest" in pyproject.lower() or any(
            path.rsplit("/", 1)[-1].lower().startswith("test_") and path.lower().endswith(".py")
            for path in ctx.tree
        ):
            return "pytest"
        if any(path.lower() in {"requirements.txt", "setup.py", "pyproject.toml"} for path in ctx.tree):
            return "python -m pytest"
    lower_tree = {path.lower() for path in ctx.tree}
    if "cargo.toml" in lower_tree:
        return "cargo test"
    if any(path.endswith(".go") and not _is_test_path(path) for path in ctx.tree):
        return "go test ./..."
    if "pom.xml" in lower_tree:
        return "mvn test"
    if "build.gradle" in lower_tree or "build.gradle.kts" in lower_tree:
        return "./gradlew test"
    if "gemfile" in lower_tree:
        return "bundle exec rspec"
    if "composer.json" in lower_tree:
        return "composer test"
    stack = {item.lower() for item in ctx.stack}
    if any("python" in item for item in stack):
        return "pytest"
    if any(item in {"javascript", "typescript"} for item in stack):
        return f"{pm} test"
    if "rust" in stack:
        return "cargo test"
    if "go" in stack:
        return "go test ./..."
    return None


def _workflow_runs_tests(text: str) -> bool:
    lower = text.lower()
    markers = (
        "pytest",
        "python -m unittest",
        "unittest discover",
        "npm test",
        "npm run test",
        "yarn test",
        "pnpm test",
        "bun test",
        "vitest",
        "jest",
        "go test",
        "cargo test",
        "mvn test",
        "gradlew test",
        "rspec",
        "phpunit",
        "dotnet test",
    )
    return any(marker in lower for marker in markers)


def _suggest_test_path(source_path: str, tree: list[str]) -> str:
    lower_source = source_path.lower()
    base = source_path.rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0]
    test_root = "tests"
    for directory in _TEST_ROOT_DIRS:
        if any(path.lower().startswith(f"{directory}/") for path in tree):
            test_root = directory
            break
    if lower_source.endswith(".go"):
        return source_path[:-3] + "_test.go"
    if lower_source.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")):
        ext = "." + base.rsplit(".", 1)[1]
        return f"{test_root}/{stem}.test{ext}"
    if lower_source.endswith(".py"):
        return f"{test_root}/test_{stem}.py"
    if lower_source.endswith(".rs"):
        return f"{test_root}/{stem}.rs"
    if lower_source.endswith(".rb"):
        return f"{test_root}/{stem}_spec.rb"
    return f"{test_root}/{stem}"


def _has_test_reference(source_path: str, tree: list[str]) -> bool:
    base = source_path.rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0].lower()
    if stem in {"main", "index", "mod", "lib", "app", "__init__", "cli"}:
        # Generic entry-point names still count if any test path references them.
        pass
    tokens = [token for token in re.split(r"[^a-z0-9]+", stem) if len(token) >= 3]
    if not tokens:
        return False
    for path in tree:
        if not _is_test_path(path):
            continue
        lower = path.lower()
        if all(token in lower for token in tokens):
            return True
    return False


def _has_pr_template(tree: list[str]) -> bool:
    for path in tree:
        lower = path.lower()
        base = lower.rsplit("/", 1)[-1]
        if base in {"pull_request_template.md", "pull_request_template.txt", "pull_request_template"}:
            return True
        if lower.startswith(".github/pull_request_template/"):
            return True
    return False


def _has_issue_templates(tree: list[str]) -> bool:
    return any(path.lower().startswith(".github/issue_template") for path in tree)


def _has_readme(tree: list[str]) -> bool:
    for path in tree:
        if path.count("/") == 0 and path.lower().startswith("readme"):
            return True
    return False


def _has_license_file(tree: list[str]) -> bool:
    for path in tree:
        if path.count("/") == 0 and (
            path.lower().startswith("license") or path.lower().startswith("licence") or path.lower() == "copying"
        ):
            return True
    return False


def _make_opportunity(
    *,
    title: str,
    category: str,
    evidence: str,
    effort: Effort,
    why_mergeable: str,
    steps: list[str],
    evidence_path: str | None = None,
) -> InspectorOpportunity | None:
    try:
        return InspectorOpportunity(
            title=title,
            category=category,
            evidence=evidence,
            evidence_path=evidence_path,
            effort=effort,
            why_mergeable=why_mergeable,
            proposed_pr_steps=steps,
        )
    except Exception:  # noqa: BLE001 - never let a heuristic idea break inspection
        return None


def _ci_setup_steps(test_command: str | None, ctx: InspectorContext) -> list[str]:
    tree_lower = {path.lower() for path in ctx.tree}
    stack_lower = " ".join(ctx.stack).lower()
    steps: list[str] = []
    if test_command and test_command.startswith(("npm", "pnpm", "yarn", "bun")):
        pm = _package_manager(ctx.tree)
        steps.append(
            "Use `actions/setup-node@v4` with the Node version from the manifest"
            + (f" and `cache: {pm}`" if pm in {"npm", "pnpm", "yarn"} else "")
            + "."
        )
        steps.append(
            f"Install dependencies with `{pm} install`"
            + (" --frozen-lockfile" if pm == "pnpm" and "pnpm-lock.yaml" in tree_lower else "")
            + "."
        )
    elif (test_command and "pytest" in test_command) or ("python" in stack_lower and not test_command):
        steps.append("Use `actions/setup-python@v5` with a current Python 3 version.")
        if "requirements.txt" in tree_lower:
            steps.append("Install dependencies with `pip install -r requirements.txt`.")
        elif "pyproject.toml" in tree_lower:
            steps.append("Install the package and test tools with `pip install -e .` plus pytest.")
        else:
            steps.append("Install `pytest` (and the project dependencies) before running tests.")
    elif test_command and test_command.startswith("go "):
        steps.append("Use `actions/setup-go@v5` with a current Go version and module caching.")
    elif test_command and test_command.startswith("cargo "):
        steps.append("Use `dtolnay/rust-toolchain@stable` and enable Cargo caching.")
    elif test_command and "gradlew" in test_command:
        steps.append("Use `actions/setup-java@v4` (Temurin) and make `./gradlew` executable.")
    elif test_command and test_command.startswith("mvn "):
        steps.append("Use `actions/setup-java@v4` (Temurin) with Maven caching.")
    else:
        steps.append("Use `actions/checkout@v4` and set up the project runtime for the repository's language.")
    steps.insert(0, "Create `.github/workflows/ci.yml` triggered on `push` and `pull_request`.")
    steps.append(
        f"Run `{test_command or 'the project test suite'}` as the CI check."
        if test_command
        else "Add a basic syntax/build/test command that fails the job on errors."
    )
    steps.append("Run the workflow on your fork and open a PR linking a successful run.")
    return steps


def build_deterministic_opportunities(ctx: InspectorContext) -> list[InspectorOpportunity]:
    """Build 3-6 evidence-backed, unfiled PR ideas from repo context."""
    candidates: list[InspectorOpportunity] = []

    def add(opp: InspectorOpportunity | None) -> None:
        if opp is None:
            return
        title_key = opp.title.strip().lower()
        if any(existing.title.strip().lower() == title_key for existing in candidates):
            return
        candidates.append(opp)

    repo = ctx.repo
    tree = ctx.tree
    tree_count = len(tree)
    test_command = _detect_test_command(ctx)
    has_readme_file = _has_readme(tree)
    readme_text = ctx.docs.readme_text or ""
    source_files = _source_files(tree)
    first_source = source_files[0] if source_files else None

    # ---- CI -------------------------------------------------------------
    if not ctx.ci_workflows:
        if ctx.has_tests and test_command:
            evidence = (
                f"No CI workflow file was found in the repository tree ({tree_count} entries), "
                f"even though tests are present and `{test_command}` is the detected test command."
            )
            effort: Effort = "<1h"
        elif test_command:
            evidence = (
                f"No CI workflow file was found in the repository tree ({tree_count} entries); "
                f"`{test_command}` is available as a test command (tests not yet detected)."
            )
            effort = "1-3h"
        else:
            evidence = (
                f"No CI workflow file was found in the repository tree ({tree_count} entries) "
                "and no test command was detected from the manifests."
            )
            effort = "1-3h"
        add(
            _make_opportunity(
                title="Add a GitHub Actions CI workflow to run tests on every pull request",
                category="ci",
                evidence=evidence,
                effort=effort,
                why_mergeable=(
                    "CI-only change with no runtime impact; every PR gets an automatic check and "
                    "maintainers can verify the workflow on your fork before merging."
                ),
                steps=_ci_setup_steps(test_command, ctx),
            )
        )
    else:
        workflow_path = ctx.ci_workflows[0]
        workflow_text = ctx.workflow_texts.get(workflow_path, "")
        if workflow_text and ctx.has_tests and test_command and not _workflow_runs_tests(workflow_text):
            add(
                _make_opportunity(
                    title=f"Run the test suite in `{workflow_path}`",
                    category="ci",
                    evidence=(
                        f"`{workflow_path}` exists in `.github/workflows` but its fetched configuration "
                        f"does not reference the detected test command (`{test_command}`)."
                    ),
                    evidence_path=workflow_path,
                    effort="<1h",
                    why_mergeable=(
                        "Adds the missing test step to the existing CI workflow without changing runtime "
                        "code, so regressions are caught on every PR."
                    ),
                    steps=[
                        f"Open `{workflow_path}` and find the job that runs on pull requests.",
                        f"Add a step that runs `{test_command}` after dependencies are installed.",
                        "Keep existing checks intact and open a focused PR referencing a passing run.",
                    ],
                )
            )
        elif workflow_text and "cache" not in workflow_text.lower():
            add(
                _make_opportunity(
                    title=f"Add dependency caching to `{workflow_path}`",
                    category="ci",
                    evidence=(
                        f"`{workflow_path}` is the repository's CI workflow and its fetched configuration "
                        "contains no `cache` step for project dependencies."
                    ),
                    evidence_path=workflow_path,
                    effort="<1h",
                    why_mergeable=(
                        "Speeds up every CI run with a small workflow-only change and no application code impact."
                    ),
                    steps=[
                        f"Open `{workflow_path}` and locate the runtime setup step.",
                        "Enable the setup action's built-in dependency cache (for example `cache: npm` or `cache: pip`).",
                        "Confirm the workflow passes on your fork and open a one-file PR with before/after timings.",
                    ],
                )
            )

    # ---- Tests ----------------------------------------------------------
    if not ctx.has_tests:
        clue = f"`{test_command}` is the detected test command but no test files exist yet." if test_command else "No test command was detected from the repo manifests."
        if first_source:
            evidence = (
                f"No test files or test directories were found across {tree_count} tree entries; "
                f"`{first_source}` is a top source module. {clue}"
            )
        else:
            evidence = f"No test files or test directories were found across {tree_count} tree entries. {clue}"
        add(
            _make_opportunity(
                title="Add a starter test suite covering the core module and a basic failure case",
                category="tests",
                evidence=evidence,
                evidence_path=first_source,
                effort="1-3h",
                why_mergeable=(
                    "Adds tests without changing runtime behavior; maintainers get a regression safety net "
                    "and the PR is easy to review because it follows the repo's existing layout."
                ),
                steps=[
                    f"Read `{first_source}` and identify its main public function or entry point." if first_source else "Identify the main public function or entry point in the repository.",
                    f"Create `{_suggest_test_path(first_source, tree)}` with a success-path test and one error/edge-case test." if first_source else "Add a first test file with a success path and one error/edge case.",
                    f"Run `{test_command}` locally to confirm the new tests pass." if test_command else "Run the new tests locally with the project's runtime test runner.",
                    "Open a PR containing only the tests and explain what regression they guard against.",
                ],
            )
        )
    else:
        added_test_gap = 0
        for source in source_files:
            if added_test_gap >= 2:
                break
            if _has_test_reference(source, tree):
                continue
            suggested = _suggest_test_path(source, tree)
            test_examples = [path for path in tree if _is_test_path(path)][:2]
            layout_hint = f" Existing tests live at `{test_examples[0]}`." if test_examples else ""
            add(
                _make_opportunity(
                    title=f"Add unit tests for `{source}`",
                    category="tests",
                    evidence=(
                        f"`{source}` is a source module in the tree and no test file referencing "
                        f"`{source.rsplit('/', 1)[-1].rsplit('.', 1)[0]}` was found among the repository's test paths."
                    ),
                    evidence_path=source,
                    effort="1-3h",
                    why_mergeable=(
                        "Pure test addition with no API changes; it protects an untested module and mirrors "
                        "the repository's existing test conventions."
                    ),
                    steps=[
                        f"Read `{source}` and list its public functions or exported behavior.",
                        f"Add `{suggested}` covering the main path and one edge/error case.{layout_hint}",
                        f"Run `{test_command}` locally and make sure all tests pass." if test_command else "Run the test suite locally and make sure all tests pass.",
                        "Open a small PR with only the new tests and note any uncovered branch.",
                    ],
                )
            )
            added_test_gap += 1

    # ---- Docs -----------------------------------------------------------
    if not has_readme_file and not readme_text:
        evidence = (
            f"No README file was found at the repository root across {tree_count} tree entries"
            + (f"; `{test_command}` is the detected test command." if test_command else ".")
        )
        add(
            _make_opportunity(
                title="Add a README with setup, usage, and test instructions",
                category="docs",
                evidence=evidence,
                effort="1-3h",
                why_mergeable=(
                    "A concise root README is a standard, low-risk documentation PR that helps new users "
                    "and contributors get started without touching code."
                ),
                steps=[
                    "Read the project manifest and entry-point files to confirm supported runtimes and commands.",
                    "Create `README.md` with overview, install/setup, usage, and how to run tests"
                    + (f" (`{test_command}`)." if test_command else "."),
                    "Open a PR describing the README as a documentation-only change.",
                ],
            )
        )
    elif readme_text:
        lower_readme = readme_text.lower()
        has_setup = any(word in lower_readme for word in ("install", "setup", "getting started", "quick start", "quickstart"))
        has_test_docs = any(
            word in lower_readme
            for word in ("test", "pytest", "npm test", "cargo test", "go test", "vitest", "jest", "make check")
        )
        missing: list[str] = []
        if not has_setup:
            missing.append("install/setup")
        if not has_test_docs:
            missing.append("test command")
        if missing:
            add(
                _make_opportunity(
                    title="Document local setup and test commands in README.md",
                    category="docs",
                    evidence=(
                        f"README content was fetched ({len(readme_text)} chars) but it does not mention: "
                        f"{', '.join(missing)}"
                        + (f" (detected test command: `{test_command}`)." if test_command else ".")
                    ),
                    evidence_path="README.md",
                    effort="<1h",
                    why_mergeable=(
                        "Small documentation-only PR that reduces setup questions; low review risk and easy to verify."
                    ),
                    steps=[
                        "Copy the exact setup steps from the project manifest and verify them in a clean environment.",
                        "Add a 'Getting started' and 'Running tests' section to `README.md`"
                        + (f" using `{test_command}`." if test_command else "."),
                        "Open a docs-only PR linking any command that was previously undocumented.",
                    ],
                )
            )

    if not ctx.has_contributing:
        if readme_text or _manifest_by_name(ctx.manifests, "package.json") or _manifest_by_name(ctx.manifests, "pyproject.toml"):
            hint = f" and the detected test command is `{test_command}`" if test_command else ""
            evidence = (
                f"No CONTRIBUTING* file was found in the repository tree ({tree_count} entries); "
                f"README/manifest setup context exists{hint}."
            )
        else:
            evidence = (
                f"No CONTRIBUTING* file was found in the repository tree ({tree_count} entries)."
            )
        add(
            _make_opportunity(
                title="Add a concise CONTRIBUTING.md with setup and test steps",
                category="docs",
                evidence=evidence,
                effort="<1h" if test_command else "1-3h",
                why_mergeable=(
                    "Single documentation file that makes first contributions easier; maintainers usually accept "
                    "it because it does not change product behavior."
                ),
                steps=[
                    "Confirm the project's local setup and test commands from the manifest and CI config."
                    if tree
                    else "Confirm the project's local setup and test commands.",
                    "Create `CONTRIBUTING.md` with fork/branch steps, code layout, and how to run tests"
                    + (f" (`{test_command}`)." if test_command else "."),
                    "Link it from README if present and open a docs-only PR.",
                ],
            )
        )
    elif ctx.contributing_excerpt and test_command and test_command.lower() not in ctx.contributing_excerpt.lower():
        add(
            _make_opportunity(
                title=f"Document the `{test_command}` test command in `{ctx.contributing_path}`",
                category="docs",
                evidence=(
                    f"`{ctx.contributing_path}` exists but its fetched excerpt does not mention the detected "
                    f"test command (`{test_command}`)."
                ),
                evidence_path=ctx.contributing_path,
                effort="<1h",
                why_mergeable=(
                    "Small documentation fix in the existing contributor guide that removes a common setup blocker."
                ),
                steps=[
                    f"Verify `{test_command}` runs from a clean checkout.",
                    f"Add the command to the testing section of `{ctx.contributing_path}`.",
                    "Open a one-line docs PR with the verified command output in the description.",
                ],
            )
        )

    # ---- DX -------------------------------------------------------------
    if not _has_pr_template(tree):
        evidence = (
            f"No pull request template was found in the repository tree ({tree_count} entries)"
            + (" and CI workflows exist to reference in the checklist." if ctx.ci_workflows else ".")
        )
        add(
            _make_opportunity(
                title="Add a pull request template with testing and context checks",
                category="dx",
                evidence=evidence,
                effort="<1h",
                why_mergeable=(
                    "One markdown file under `.github` with no runtime impact; it standardizes PR descriptions "
                    "and reminds contributors to include tests."
                ),
                steps=[
                    "Create `.github/pull_request_template.md`.",
                    "Add short sections for What changed, How it was tested, and Related issue; mention reading CONTRIBUTING."
                    if ctx.has_contributing
                    else "Add short sections for What changed, How it was tested, and Related issue.",
                    "Open a one-file PR explaining that it standardizes future PR descriptions.",
                ],
            )
        )

    pkg, raw_pkg = _package_json(ctx.manifests)
    if pkg is not None and raw_pkg is not None:
        scripts = pkg.get("scripts") if isinstance(pkg.get("scripts"), dict) else {}
        missing_metadata = [key for key in ("license", "repository", "keywords") if not pkg.get(key)]
        if missing_metadata:
            add(
                _make_opportunity(
                    title="Fill in npm package metadata in package.json",
                    category="code",
                    evidence=(
                        f"`package.json` is present but omits these package metadata fields: "
                        f"{', '.join(missing_metadata)}."
                    ),
                    evidence_path="package.json",
                    effort="<1h",
                    why_mergeable=(
                        "Metadata-only manifest change that improves npm/GitHub discoverability and tooling "
                        "without altering runtime behavior."
                    ),
                    steps=[
                        "Confirm the intended license/repository URL/keywords from the README and git remote.",
                        f"Add the missing fields ({', '.join(missing_metadata)}) to `package.json`.",
                        "Run `npm test` or the existing validation script and open a manifest-only PR.",
                    ],
                )
            )
        if "typescript" in json.dumps(pkg, default=str).lower():
            has_tsconfig = any(path.lower() in {"tsconfig.json", "jsconfig.json"} for path in tree)
            has_typecheck = any(
                key in scripts and re.search(r"tsc\b", str(scripts.get(key) or ""), re.I)
                for key in scripts
            )
            if not has_tsconfig or not has_typecheck:
                gaps: list[str] = []
                if not has_tsconfig:
                    gaps.append("no tsconfig.json in the tree")
                if not has_typecheck:
                    gaps.append("no scripts entry running `tsc`")
                add(
                    _make_opportunity(
                        title="Add a typecheck script for the TypeScript codebase",
                        category="dx",
                        evidence=f"`package.json` references TypeScript but has {', '.join(gaps)}.",
                        evidence_path="package.json",
                        effort="<1h",
                        why_mergeable=(
                            "Tooling-only change that catches type errors in CI and local development without "
                            "shipping runtime code."
                        ),
                        steps=[
                            "Add a strict-but-realistic `tsconfig.json` if one is missing, matching the existing module/target settings.",
                            "Add `\"typecheck\": \"tsc --noEmit\"` to `package.json` scripts.",
                            "Run the script, fix any surfaced issues if small, and open a PR with the command output.",
                        ],
                    )
                )
    pyproject = _manifest_by_name(ctx.manifests, "pyproject.toml")
    if pyproject is not None:
        if "requires-python" not in pyproject:
            add(
                _make_opportunity(
                    title="Declare requires-python in pyproject.toml",
                    category="code",
                    evidence="`pyproject.toml` is present but has no `requires-python` field.",
                    evidence_path="pyproject.toml",
                    effort="<1h",
                    why_mergeable=(
                        "Metadata-only packaging change that prevents installs on unsupported Python versions "
                        "and is trivial for maintainers to verify."
                    ),
                    steps=[
                        "Check the Python syntax/features used in the codebase to determine the minimum version.",
                        "Add `requires-python = \">=3.x\"` under the project metadata in `pyproject.toml`.",
                        "Open a one-line PR explaining which feature or CI version justifies the floor.",
                    ],
                )
            )
        has_pytest_config = "[tool.pytest" in pyproject.lower() or any(
            path.lower() in {"pytest.ini", "setup.cfg", "tox.ini"} for path in tree
        )
        pytest_style_tests = any(
            path.lower().rsplit("/", 1)[-1].startswith("test_") and path.lower().endswith(".py")
            for path in tree
        )
        if ctx.has_tests and pytest_style_tests and not has_pytest_config:
            add(
                _make_opportunity(
                    title="Add pytest configuration to pyproject.toml",
                    category="tests",
                    evidence=(
                        "`pyproject.toml` has no `[tool.pytest.ini_options]` section and no pytest.ini/setup.cfg/tox.ini "
                        "was found, even though pytest-style `test_*.py` files exist in the tree."
                    ),
                    evidence_path="pyproject.toml",
                    effort="<1h",
                    why_mergeable=(
                        "Small test-tooling configuration that makes the test suite deterministic in local and CI runs."
                    ),
                    steps=[
                        "Run `pytest --collect-only` to see the current discovery behavior.",
                        "Add `[tool.pytest.ini_options]` with `testpaths` and `pythonpath` matching the existing test layout.",
                        "Run `pytest` locally and open a one-file PR explaining the configuration.",
                    ],
                )
            )

    if not any(path.lower() == ".editorconfig" for path in tree):
        add(
            _make_opportunity(
                title="Add an .editorconfig to keep whitespace consistent across editors",
                category="dx",
                evidence=f"No `.editorconfig` file was found in the repository tree ({tree_count} entries).",
                effort="<1h",
                why_mergeable=(
                    "Single editor-config file with no runtime impact; it reduces whitespace/encoding noise in future PRs."
                ),
                steps=[
                    "Check the dominant indentation and line endings in the existing source files.",
                    "Add a root `.editorconfig` with charset, indent style/size, and final-newline rules.",
                    "Open a docs/tooling PR noting that no source files were reformatted.",
                ],
            )
        )

    if not _has_issue_templates(tree):
        add(
            _make_opportunity(
                title="Add bug-report and feature-request issue templates",
                category="dx",
                evidence=(
                    f"No files under `.github/ISSUE_TEMPLATE/` were found in the repository tree ({tree_count} entries)."
                ),
                effort="<1h",
                why_mergeable=(
                    "Markdown-only `.github` change that makes future reports easier to reproduce; no code or runtime changes."
                ),
                steps=[
                    "Create `.github/ISSUE_TEMPLATE/bug_report.md` and `feature_request.md`.",
                    "Ask for reproduction steps, expected behavior, and environment/version fields.",
                    "Open a one-folder PR linking an example of the clearer structure.",
                ],
            )
        )

    if not _has_license_file(tree) and not repo.license:
        add(
            _make_opportunity(
                title="Add a LICENSE file to make reuse terms explicit",
                category="docs",
                evidence=(
                    f"Repository license metadata is missing and no LICENSE/COPYING file was found in the tree "
                    f"({tree_count} entries)."
                ),
                effort="<1h",
                why_mergeable=(
                    "Clarifies distribution terms, but confirm the intended license with maintainers before opening the PR."
                ),
                steps=[
                    "Open an issue or check README/package metadata to confirm the intended license.",
                    "Add the standard `LICENSE` text matching the confirmed license.",
                    "Open a one-file PR linking the maintainer confirmation.",
                ],
            )
        )

    # Return 3-6 ideas, preferring the highest-signal first.
    result = candidates[:MAX_OPPORTUNITIES]
    if len(result) < MIN_OPPORTUNITIES:
        fallback_defs: list[tuple[str, str, str, Effort, str, list[str]]] = [
            (
                "Add a short architecture note describing the main modules",
                "docs",
                f"No architecture overview was found in the fetched README/CONTRIBUTING docs; the tree has {tree_count} entries"
                + (f" including `{first_source}`." if first_source else "."),
                "1-3h",
                "Documentation-only PR that helps new contributors navigate the codebase without touching runtime code.",
                [
                    "Read the top-level entry points and summarize the data flow in a short `docs/ARCHITECTURE.md`.",
                    "Link it from README or CONTRIBUTING if present.",
                    "Open a docs-only PR and ask maintainers to correct anything inaccurate.",
                ],
            ),
            (
                "Add a basic smoke test for the primary entry point",
                "tests",
                f"No smoke test was found in the tree ({tree_count} entries)"
                + (f" for `{first_source}`." if first_source else " and no test files are present."),
                "1-3h",
                "Small test-only PR that gives maintainers a fast signal that the main path still works.",
                [
                    "Identify the smallest importable entry point"
                    + (f" in `{first_source}`." if first_source else "."),
                    "Add a smoke test that exercises the main path and asserts a concrete result.",
                    "Run the test locally and open a PR containing only the test.",
                ],
            ),
            (
                "Add a pull request template with a testing checklist",
                "dx",
                f"No pull request template was found in the tree ({tree_count} entries).",
                "<1h",
                "One markdown file under `.github` that standardizes PR descriptions with zero runtime risk.",
                [
                    "Create `.github/pull_request_template.md` with Summary and Testing sections.",
                    "Open a one-file PR explaining the checklist addition.",
                ],
            ),
        ]
        for title, category, evidence, effort, why, steps in fallback_defs:
            if len(result) >= MIN_OPPORTUNITIES:
                break
            if any(existing.title.strip().lower() == title.lower() for existing in result):
                continue
            add(
                _make_opportunity(
                    title=title,
                    category=category,
                    evidence=evidence,
                    effort=effort,
                    why_mergeable=why,
                    proposed_pr_steps=steps,
                )
            )
            if candidates:
                result = candidates[:MAX_OPPORTUNITIES]
    return result[:MAX_OPPORTUNITIES]


# ---------------------------------------------------------------------------
# AI call + merge
# ---------------------------------------------------------------------------


def _describe_error(exc: BaseException) -> str:
    detail = " ".join(str(exc).strip().split())
    if len(detail) > 220:
        detail = detail[:217].rstrip() + "..."
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


async def _invoke_inspector_ai(
    llm: Any,
    ctx: InspectorContext,
    issues: list[IssueCandidate],
    *,
    include_ai_ideas: bool,
    max_issues: int,
    timeout: float,
) -> InspectorAIResult:
    method = getattr(llm, "inspect_repo", None)
    if not callable(method):
        raise LLMError("LLM client does not support repository inspection.")

    context = ctx.llm_context()
    attempts: list[tuple[tuple[Any, ...], dict[str, Any]]] = [
        (
            (ctx.repo, issues),
            {
                "context": context,
                "include_ai_ideas": include_ai_ideas,
                "max_issues": max_issues,
            },
        ),
        ((ctx.repo, issues), {"include_ai_ideas": include_ai_ideas}),
        ((ctx.repo, issues), {}),
        ((ctx.repo, context, issues), {}),
        ((ctx.repo, ctx.signals, issues), {}),
    ]
    last_error: Exception | None = None
    raw: Any = None
    for args, kwargs in attempts:
        try:
            outcome = method(*args, **kwargs)
            if inspect.isawaitable(outcome):
                raw = await asyncio.wait_for(outcome, timeout=timeout)
            else:
                raw = outcome
            break
        except TypeError as exc:
            # Retry with a simpler signature for lightweight/fake clients.
            last_error = exc
            continue
        except Exception as exc:  # noqa: BLE001 - re-raised for deterministic fallback
            raise exc
    else:
        raise LLMError(f"Could not call inspect_repo: {last_error}")

    if isinstance(raw, InspectorAIResult):
        return raw
    if isinstance(raw, dict):
        return InspectorAIResult.model_validate(raw)
    if hasattr(raw, "model_dump"):
        return InspectorAIResult.model_validate(raw.model_dump())
    raise LLMError("LLM inspect_repo returned an unsupported result type.")


def _merge_ai_issue(
    base: InspectedIssue, ai: InspectorIssueAnalysis, tree: list[str]
) -> InspectedIssue:
    allowed = {path.lower(): path for path in tree}
    clean_files: list[str] = []
    for raw_path in ai.files_to_read:
        canonical = allowed.get(str(raw_path).strip().lstrip("./").lower())
        if canonical and canonical not in clean_files:
            clean_files.append(canonical)
    game_plan = base.game_plan
    steps = (ai.steps_markdown or "").strip()
    if steps:
        files = clean_files or list(base.game_plan.files_to_read if base.game_plan else [])
        game_plan = GamePlan(steps_markdown=steps, files_to_read=files[:6])
    elif clean_files and base.game_plan is not None:
        game_plan = GamePlan(
            steps_markdown=base.game_plan.steps_markdown,
            files_to_read=clean_files[:6],
        )
    return base.model_copy(
        update={
            "fit_score": max(0, min(100, int(ai.fit_score))),
            "deterministic": False,
            "summary": ai.summary.strip() or base.summary,
            "estimated_effort": ai.estimated_effort,
            "red_flags": _dedupe_text([*base.red_flags, *ai.red_flags]),
            "game_plan": game_plan,
            "testability": ai.testability,
            "testability_reason": ai.testability_reason.strip() or base.testability_reason,
        }
    )


def _issue_sort_key(item: InspectedIssue) -> tuple[int, float, int]:
    updated = item.issue.updated_at or item.issue.created_at
    timestamp = updated.timestamp() if updated is not None else 0.0
    return (-item.fit_score, -timestamp, item.issue.number)


def _finalize_opportunities(
    ai_opportunities: list[InspectorOpportunity],
    deterministic: list[InspectorOpportunity],
) -> list[InspectorOpportunity]:
    def dedupe(items: list[InspectorOpportunity]) -> list[InspectorOpportunity]:
        cleaned: list[InspectorOpportunity] = []
        seen: set[str] = set()
        for opp in items:
            key = opp.title.strip().lower()
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(opp)
        return cleaned

    if not ai_opportunities:
        return dedupe(deterministic)[:MAX_OPPORTUNITIES]
    result = dedupe(ai_opportunities)[:MAX_OPPORTUNITIES]
    if len(result) < MIN_OPPORTUNITIES:
        existing = {opp.title.strip().lower() for opp in result}
        for opp in deterministic:
            key = opp.title.strip().lower()
            if key in existing:
                continue
            existing.add(key)
            result.append(opp)
            if len(result) >= MAX_OPPORTUNITIES:
                break
    return result[:MAX_OPPORTUNITIES]


# ---------------------------------------------------------------------------
# Public orchestration
# ---------------------------------------------------------------------------


async def inspect_repository(
    repo_ref: str,
    *,
    github: Any,
    llm: Any,
    settings: Settings,
    max_issues: int = 8,
    include_ai_ideas: bool = True,
    feedback_items: list[IssueFeedback] | None = None,
    now: datetime | None = None,
) -> RepoInspectResult:
    now = now or utcnow()
    ctx, raw_issues, warnings = await gather_inspector_context(
        github,
        settings,
        repo_ref,
        max_issues=max_issues,
        now=now,
    )
    repo = ctx.repo

    hidden_issues: set[str] = set()
    repo_feedback_note: str | None = None
    for item in feedback_items or []:
        if item.target_type == "repo":
            if item.state in ("done", "not_interested"):
                repo_feedback_note = (
                    f"You previously marked {item.repo_full_name} as {item.state.replace('_', ' ')}."
                )
            continue
        if item.state in ("done", "not_interested"):
            hidden_issues.add(issue_identity(item.repo_full_name, item.issue_number, item.issue_url))
    if repo_feedback_note and repo_feedback_note not in warnings:
        warnings.append(repo_feedback_note)

    visible: list[IssueCandidate] = []
    seen_numbers: set[int] = set()
    hidden_by_feedback = 0
    for issue in raw_issues:
        if issue.number in seen_numbers:
            continue
        if issue_identity(repo.full_name, issue.number, issue.url) in hidden_issues:
            hidden_by_feedback += 1
            seen_numbers.add(issue.number)
            continue
        seen_numbers.add(issue.number)
        visible.append(issue)
    visible = visible[:max_issues]

    profile = _inspector_profile(ctx)
    deterministic_issues = [
        analyze_issue_deterministic(
            issue,
            ctx,
            profile,
            now=now,
            max_open_prs=settings.max_open_prs_per_repo,
        )
        for issue in visible
    ]
    deterministic_issues.sort(key=_issue_sort_key)

    mode: str = "deterministic"
    mode_reason: str | None = None
    ai_result: InspectorAIResult | None = None
    ai_error: BaseException | None = None
    traces: list[LLMTrace] = []
    if llm is not None:
        timeout = max(
            0.05,
            float(getattr(settings, "llm_timeout_seconds", 30.0))
            * max(1, int(getattr(settings, "retry_max_attempts", 1))),
        )
        try:
            with capture_llm_traces(traces.append):
                ai_result = await _invoke_inspector_ai(
                    llm,
                    ctx,
                    visible,
                    include_ai_ideas=include_ai_ideas,
                    max_issues=max_issues,
                    timeout=timeout,
                )
        except Exception as exc:  # noqa: BLE001 - deterministic fallback
            ai_error = exc
        else:
            mode = "ai"
    else:
        ai_error = LLMError("LLM client is not configured.")
    if ai_error is not None:
        mode = "deterministic"
        detail = _describe_error(ai_error)
        if is_offline_error(ai_error):
            mode_reason = f"AI unavailable; used deterministic analysis ({detail})."
            warnings.append(INSPECTOR_OFFLINE_WARNING)
        elif is_context_length_error(ai_error):
            mode_reason = "AI prompt exceeded the model context window; used deterministic analysis."
            warnings.append(INSPECTOR_CONTEXT_LIMIT_WARNING)
        elif is_truncated_output_error(ai_error):
            mode_reason = "AI reply hit the output token limit and was truncated; used deterministic analysis."
            warnings.append(INSPECTOR_TRUNCATED_WARNING)
        else:
            mode_reason = f"AI unavailable; used deterministic analysis ({detail})."
            warnings.append(f"AI inspection failed ({detail}); showed deterministic analysis.")

    final_issues = deterministic_issues
    final_opportunities: list[InspectorOpportunity] = []
    if include_ai_ideas:
        deterministic_opps = ctx.deterministic_opportunities
    else:
        deterministic_opps = []

    if ai_result is not None:
        by_number = {item.number: item for item in ai_result.issues}
        merged: list[InspectedIssue] = []
        for base in deterministic_issues:
            analysis = by_number.get(base.issue.number)
            merged.append(_merge_ai_issue(base, analysis, ctx.tree) if analysis is not None else base)
        merged.sort(key=_issue_sort_key)
        final_issues = merged
        if include_ai_ideas:
            final_opportunities = _finalize_opportunities(ai_result.opportunities, deterministic_opps)
    else:
        if include_ai_ideas:
            final_opportunities = deterministic_opps[:MAX_OPPORTUNITIES]

    # AI calls made through LLMClient record traces via capture_llm_traces.
    traces = list(traces)

    return RepoInspectResult(
        repo=repo,
        inspected_at=now,
        mode="ai" if mode == "ai" else "deterministic",
        mode_reason=mode_reason,
        languages=ctx.languages,
        stack=ctx.stack,
        license=repo.license,
        last_pushed_at=repo.pushed_at,
        open_prs=ctx.signals.open_prs,
        maintainer_speed=ctx.signals.maintainer_speed,
        median_merge_hours=ctx.signals.median_merge_hours,
        first_time_friendliness=ctx.signals.first_time_friendliness,
        closed_prs_sampled=ctx.signals.closed_prs_sampled,
        merged_prs_sampled=ctx.signals.merged_prs_sampled,
        outside_merged_prs=ctx.signals.outside_merged_prs,
        commits_last_30d=ctx.signals.commits_last_30d,
        ci_status=ctx.ci_status,
        ci_workflows=ctx.ci_workflows,
        has_contributing=ctx.has_contributing,
        contributing_path=ctx.contributing_path,
        has_tests=ctx.has_tests,
        top_level_tree=ctx.top_level_tree,
        hidden_by_feedback=hidden_by_feedback,
        issues=final_issues,
        opportunities=final_opportunities,
        warnings=_dedupe_text(warnings),
        trace=traces,
    )
