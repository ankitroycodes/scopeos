"""Async GitHub REST client with retry, rate-limit awareness, and mapping."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from .query_utils import normalize_issue_query
from .schemas import ClosedPR, IssueCandidate, RepoMeta

logger = logging.getLogger(__name__)

API_VERSION = "2022-11-28"
RAW_ACCEPT = "application/vnd.github.raw+json"
JSON_ACCEPT = "application/vnd.github+json"

_CONTRIBUTING_NAMES = ("contributing.md", "contributing.rst", "contributing.txt", "contributing")
_NOISE_DIRS = frozenset(
    {
        "node_modules", ".git", "dist", "build", "vendor", ".next", "out", "coverage",
        "target", "__pycache__", ".venv", "venv", "third_party", ".idea", ".vscode",
        "site-packages", ".tox", ".mypy_cache", ".pytest_cache",
    }
)


class GitHubError(RuntimeError):
    """Base error for GitHub API failures."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class GitHubNotFound(GitHubError):
    """The requested resource does not exist (or is private)."""


class GitHubRateLimitError(GitHubError):
    """Rate limit hit and waiting would exceed the client's short-wait budget."""

    def __init__(
        self,
        message: str,
        *,
        reset_at: datetime | None = None,
        retry_after: float | None = None,
        status_code: int | None = None,
    ):
        super().__init__(message, status_code=status_code)
        self.reset_at = reset_at
        self.retry_after = retry_after


@dataclass
class RepoDocs:
    contributing_path: str | None = None
    readme_text: str | None = None


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _repo_full_name_from_url(repository_url: str) -> str:
    # https://api.github.com/repos/owner/name
    parts = repository_url.rstrip("/").split("/")
    return f"{parts[-2]}/{parts[-1]}"


def map_repo(raw: dict[str, Any]) -> RepoMeta:
    license_info = raw.get("license") or {}
    return RepoMeta(
        full_name=raw["full_name"],
        html_url=raw.get("html_url") or f"https://github.com/{raw['full_name']}",
        description=raw.get("description"),
        stars=int(raw.get("stargazers_count") or 0),
        forks=int(raw.get("forks_count") or 0),
        open_issues=int(raw.get("open_issues_count") or 0),
        language=raw.get("language"),
        topics=list(raw.get("topics") or []),
        pushed_at=_parse_dt(raw.get("pushed_at")),
        license=license_info.get("spdx_id") or license_info.get("name"),
        default_branch=raw.get("default_branch") or "main",
        archived=bool(raw.get("archived")),
    )


def map_issue(raw: dict[str, Any], *, repo_full_name: str | None = None, body_limit: int | None = None) -> IssueCandidate:
    repository_url = raw.get("repository_url") or ""
    full_name = repo_full_name or (_repo_full_name_from_url(repository_url) if repository_url else "")
    labels: list[str] = []
    for label in raw.get("labels") or []:
        if isinstance(label, dict):
            if label.get("name"):
                labels.append(str(label["name"]))
        elif label:
            labels.append(str(label))
    body = raw.get("body") or ""
    if body_limit is not None and len(body) > body_limit:
        body = body[:body_limit].rstrip() + "\n…[truncated]"
    return IssueCandidate(
        repo_full_name=full_name or raw.get("repository", {}).get("full_name", ""),
        number=int(raw["number"]),
        title=raw.get("title") or "",
        url=raw.get("html_url") or "",
        labels=labels,
        body=body,
        state=raw.get("state") or "open",
        author=(raw.get("user") or {}).get("login"),
        assignees=[a.get("login") for a in (raw.get("assignees") or []) if a.get("login")],
        comments_count=int(raw.get("comments") or 0),
        created_at=_parse_dt(raw.get("created_at")),
        updated_at=_parse_dt(raw.get("updated_at")),
    )


def map_closed_pull(raw: dict[str, Any]) -> ClosedPR:
    user = raw.get("user") or {}
    return ClosedPR(
        number=int(raw.get("number") or 0),
        created_at=_parse_dt(raw.get("created_at")),
        closed_at=_parse_dt(raw.get("closed_at")),
        merged_at=_parse_dt(raw.get("merged_at")),
        author=user.get("login"),
        author_association=str(raw.get("author_association") or "NONE"),
        is_bot=user.get("type") == "Bot",
    )


def linked_open_prs_from_timeline(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract open pull requests referencing an issue from timeline events."""
    linked: list[dict[str, Any]] = []
    seen: set[int] = set()
    for event in events:
        if event.get("event") != "cross-referenced":
            continue
        source_issue = (event.get("source") or {}).get("issue") or {}
        if not source_issue.get("pull_request"):
            continue
        if source_issue.get("state") != "open":
            continue
        number = source_issue.get("number")
        if number is None or number in seen:
            continue
        seen.add(number)
        linked.append(
            {
                "number": number,
                "title": source_issue.get("title"),
                "url": source_issue.get("html_url"),
            }
        )
    return linked


def _emit_search_log(
    kind: str,
    query: str,
    *,
    status: int | None,
    total_count: Any,
    returned: int,
    error: str | None = None,
    quiet: bool = False,
) -> None:
    """Record the raw HTTP status and total_count for one GitHub search call.

    Printed (like LLM trace lines) *and* logged so zero-result or rejected
    queries are never silently ignored, even when logging stays at its default
    level.  Validation failures (422) are expected for a malformed LLM query and
    are logged quietly at info level instead of surfacing a scan warning.
    """
    status_text = "n/a" if status is None else str(status)
    total_text = "n/a" if total_count is None else str(total_count)
    line = (
        f"[GitHub] {kind} search status={status_text} total_count={total_text} "
        f"returned={returned} q={query!r}"
    )
    if error:
        line += f" error={error}"
    if quiet:
        logger.info("%s", line)
        return
    if error or total_count == 0 or (status is not None and status >= 400):
        logger.warning("%s", line)
    else:
        logger.info("%s", line)
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("ascii", "backslashreplace").decode("ascii"), flush=True)


class GitHubClient:
    def __init__(
        self,
        token: str = "",
        *,
        api_url: str = "https://api.github.com",
        timeout: float = 20.0,
        max_attempts: int = 3,
        max_rate_limit_wait: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ):
        self.api_url = api_url.rstrip("/")
        self.max_attempts = max(1, max_attempts)
        self.max_rate_limit_wait = max_rate_limit_wait
        headers = {
            "Accept": JSON_ACCEPT,
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "ScopeOS/1.0",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(headers=headers, timeout=timeout, follow_redirects=True)
        if client is not None and token:
            self._client.headers.setdefault("Authorization", f"Bearer {token}")

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> "GitHubClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------
    # Low-level request handling
    # ------------------------------------------------------------------

    def _rate_limit_info(self, resp: httpx.Response) -> dict[str, Any]:
        headers = resp.headers
        reset_at: datetime | None = None
        wait: float | None = None
        retry_after = headers.get("retry-after")
        if retry_after:
            try:
                wait = max(0.0, float(retry_after))
            except ValueError:
                wait = None
        remaining = headers.get("x-ratelimit-remaining")
        if headers.get("x-ratelimit-reset"):
            try:
                reset_at = datetime.fromtimestamp(int(headers["x-ratelimit-reset"]), tz=timezone.utc)
            except (ValueError, OverflowError):
                reset_at = None
        body = ""
        try:
            body = resp.text.lower()
        except Exception:  # pragma: no cover - defensive
            pass
        mentions_rate = "rate limit" in body or "abuse detection" in body
        limited = resp.status_code == 429 or remaining == "0" or mentions_rate
        if limited and wait is None and reset_at is not None:
            wait = max(0.0, (reset_at - datetime.now(timezone.utc)).total_seconds())
        if limited and wait is None:
            wait = 60.0
        return {"limited": limited, "wait": wait, "reset_at": reset_at, "remaining": remaining}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Any = None,
        accept: str | None = None,
    ) -> httpx.Response:
        url = path if path.startswith("http") else f"{self.api_url}{path}"
        headers = {"Accept": accept} if accept else None
        last_error: Exception | None = None
        for attempt in range(self.max_attempts):
            try:
                resp = await self._client.request(method, url, params=params, headers=headers)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt + 1 < self.max_attempts:
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue
                raise GitHubError(f"GitHub request failed: {exc}") from exc

            if resp.status_code < 300:
                return resp
            if resp.status_code == 404:
                raise GitHubNotFound(f"Not found: {path}", status_code=404)
            if resp.status_code in (403, 429):
                info = self._rate_limit_info(resp)
                if info["limited"]:
                    wait = info["wait"]
                    if wait is not None and wait <= self.max_rate_limit_wait and attempt + 1 < self.max_attempts:
                        await asyncio.sleep(wait)
                        continue
                    reset_txt = info["reset_at"].isoformat() if info["reset_at"] else "unknown"
                    raise GitHubRateLimitError(
                        f"GitHub rate limit reached (resets at {reset_txt}).",
                        reset_at=info["reset_at"],
                        retry_after=wait,
                        status_code=resp.status_code,
                    )
                raise GitHubError(
                    f"GitHub returned 403 for {path}: {resp.text[:200]}", status_code=resp.status_code
                )
            if 500 <= resp.status_code < 600:
                last_error = GitHubError(f"GitHub {resp.status_code} for {path}", status_code=resp.status_code)
                if attempt + 1 < self.max_attempts:
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue
                raise last_error
            raise GitHubError(
                f"GitHub returned {resp.status_code} for {path}: {resp.text[:200]}", status_code=resp.status_code
            )
        raise GitHubError(
            f"GitHub request failed after retries: {last_error}",
            status_code=getattr(last_error, "status_code", None),
        )

    async def _get_json(self, path: str, params: Any = None, accept: str | None = None) -> Any | None:
        try:
            resp = await self._request("GET", path, params=params, accept=accept)
        except GitHubNotFound:
            return None
        return resp.json()

    # ------------------------------------------------------------------
    # Repos & search
    # ------------------------------------------------------------------

    async def get_repo(self, full_name: str) -> RepoMeta | None:
        raw = await self._get_json(f"/repos/{full_name}")
        return map_repo(raw) if raw else None

    async def search_issues(
        self, query: str, *, per_page: int = 30, sort: str = "updated", pages: int = 1
    ) -> list[IssueCandidate]:
        query = normalize_issue_query(query)
        issues: list[IssueCandidate] = []
        seen: set[tuple[str, int]] = set()
        total_pages = max(1, int(pages))
        fetched_raw = 0
        total_count: Any = None
        status_code: int | None = None
        for page in range(1, total_pages + 1):
            params: dict[str, Any] = {
                "q": query,
                "per_page": per_page,
                "sort": sort,
                "order": "desc",
            }
            if total_pages > 1:
                params["page"] = page
            try:
                resp = await self._request("GET", "/search/issues", params=params)
            except GitHubNotFound:
                _emit_search_log(
                    "issue", query, status=404, total_count=total_count, returned=len(issues)
                )
                return issues
            except GitHubError as exc:
                status_code_exc = getattr(exc, "status_code", None)
                validation = status_code_exc == 422
                _emit_search_log(
                    "issue",
                    query,
                    status=status_code_exc,
                    total_count=None,
                    returned=len(issues),
                    error=str(exc),
                    quiet=validation,
                )
                if validation:
                    return issues
                raise
            data = resp.json()
            if not isinstance(data, dict):
                data = {}
            total_count = data.get("total_count")
            status_code = resp.status_code
            items = data.get("items") or []
            fetched_raw += len(items)
            added = 0
            for raw in items:
                if "pull_request" in raw:
                    continue
                try:
                    issue = map_issue(raw)
                except Exception:
                    continue
                key = (issue.repo_full_name.lower(), issue.number)
                if key in seen:
                    continue
                seen.add(key)
                issues.append(issue)
                added += 1
            _emit_search_log(
                "issue",
                query,
                status=resp.status_code,
                total_count=total_count,
                returned=len(issues) if total_pages > 1 else added,
            )
            if len(items) < per_page:
                break
            if isinstance(total_count, int) and fetched_raw >= total_count:
                break
        return issues

    async def search_repositories(
        self, query: str, *, per_page: int = 30, sort: str = "updated", pages: int = 1
    ) -> list[RepoMeta]:
        repos: list[RepoMeta] = []
        seen: set[str] = set()
        total_pages = max(1, int(pages))
        fetched_raw = 0
        total_count: Any = None
        for page in range(1, total_pages + 1):
            params: dict[str, Any] = {
                "q": query,
                "per_page": per_page,
                "sort": sort,
                "order": "desc",
            }
            if total_pages > 1:
                params["page"] = page
            try:
                resp = await self._request("GET", "/search/repositories", params=params)
            except GitHubNotFound:
                _emit_search_log(
                    "repository", query, status=404, total_count=total_count, returned=len(repos)
                )
                return repos
            except GitHubError as exc:
                status_code_exc = getattr(exc, "status_code", None)
                validation = status_code_exc == 422
                _emit_search_log(
                    "repository",
                    query,
                    status=status_code_exc,
                    total_count=None,
                    returned=len(repos),
                    error=str(exc),
                    quiet=validation,
                )
                if validation:
                    return repos
                raise
            data = resp.json()
            if not isinstance(data, dict):
                data = {}
            total_count = data.get("total_count")
            items = data.get("items") or []
            fetched_raw += len(items)
            added = 0
            for raw in items:
                if not isinstance(raw, dict) or not raw.get("full_name"):
                    continue
                try:
                    repo = map_repo(raw)
                except Exception:
                    continue
                key = repo.full_name.lower()
                if key in seen:
                    continue
                seen.add(key)
                repos.append(repo)
                added += 1
            _emit_search_log(
                "repository",
                query,
                status=resp.status_code,
                total_count=total_count,
                returned=len(repos) if total_pages > 1 else added,
            )
            if len(items) < per_page:
                break
            if isinstance(total_count, int) and fetched_raw >= total_count:
                break
        return repos

    async def get_user_repos(self, handle: str, *, max_pages: int = 3) -> list[dict[str, Any]]:
        repos: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            data = await self._get_json(
                f"/users/{quote(handle)}/repos",
                params={"per_page": 100, "sort": "pushed", "direction": "desc", "type": "owner", "page": page},
            )
            if not data:
                break
            repos.extend(data)
            if len(data) < 100:
                break
        return repos

    # ------------------------------------------------------------------
    # Issue detail helpers
    # ------------------------------------------------------------------

    async def get_issue_timeline(self, full_name: str, number: int) -> list[dict[str, Any]]:
        data = await self._get_json(f"/repos/{full_name}/issues/{number}/timeline", params={"per_page": 100})
        return data if isinstance(data, list) else []

    async def get_issue_comments(self, full_name: str, number: int) -> list[dict[str, Any]]:
        data = await self._get_json(
            f"/repos/{full_name}/issues/{number}/comments",
            params={"per_page": 100, "sort": "created", "direction": "desc"},
        )
        return data if isinstance(data, list) else []

    async def get_recent_open_issues(self, full_name: str, limit: int = 5) -> list[dict[str, Any]]:
        data = await self._get_json(
            f"/repos/{full_name}/issues",
            params={"state": "open", "sort": "updated", "direction": "desc", "per_page": min(100, max(limit * 3, 10))},
        )
        if not isinstance(data, list):
            return []
        issues = [item for item in data if "pull_request" not in item]
        return issues[:limit]

    async def get_open_issues(self, full_name: str, *, limit: int = 30) -> list[IssueCandidate]:
        """Fetch up to ``limit`` open issues (pull requests excluded), newest update first."""
        wanted = max(1, min(100, int(limit)))
        issues: list[IssueCandidate] = []
        seen: set[int] = set()
        max_pages = max(1, min(5, (wanted + 49) // 50 + 1))
        for page in range(1, max_pages + 1):
            data = await self._get_json(
                f"/repos/{full_name}/issues",
                params={
                    "state": "open",
                    "sort": "updated",
                    "direction": "desc",
                    "per_page": 100,
                    "page": page,
                },
            )
            if not isinstance(data, list) or not data:
                break
            for raw in data:
                if not isinstance(raw, dict) or "pull_request" in raw:
                    continue
                try:
                    number = int(raw["number"])
                except (KeyError, TypeError, ValueError):
                    continue
                if number in seen:
                    continue
                seen.add(number)
                try:
                    issues.append(map_issue(raw, repo_full_name=full_name))
                except Exception:
                    continue
                if len(issues) >= wanted:
                    return issues
            if len(data) < 100:
                break
        return issues[:wanted]

    async def get_languages(self, full_name: str) -> dict[str, int]:
        """Return language byte counts from GitHub's ``/languages`` endpoint."""
        data = await self._get_json(f"/repos/{full_name}/languages")
        if not isinstance(data, dict):
            return {}
        entries: list[tuple[str, int]] = []
        for name, value in data.items():
            if not isinstance(name, str) or not name.strip():
                continue
            try:
                count = int(value)
            except (TypeError, ValueError):
                continue
            if count > 0:
                entries.append((name, count))
        entries.sort(key=lambda item: (-item[1], item[0].lower()))
        return dict(entries)

    async def get_ci_runs(self, full_name: str, *, limit: int = 5) -> list[dict[str, Any]]:
        """Return the most recent GitHub Actions workflow runs."""
        data = await self._get_json(
            f"/repos/{full_name}/actions/runs",
            params={"per_page": max(1, min(50, limit))},
        )
        if not isinstance(data, dict):
            return []
        runs = data.get("workflow_runs")
        if not isinstance(runs, list):
            return []
        cleaned = [run for run in runs if isinstance(run, dict)]
        cleaned.sort(key=lambda run: str(run.get("updated_at") or run.get("created_at") or ""), reverse=True)
        return cleaned[: max(1, limit)]

    async def collect_recent_issue_comments(self, full_name: str, sample_size: int = 5) -> list[list[dict[str, Any]]]:
        """Fetch comments for the most recently updated open issues (repo-level signal)."""
        recent = await self.get_recent_open_issues(full_name, limit=sample_size)
        if not recent:
            return []

        async def _comments_for(issue: dict[str, Any]) -> list[dict[str, Any]]:
            if int(issue.get("comments") or 0) == 0:
                return []
            try:
                return await self.get_issue_comments(full_name, int(issue["number"]))
            except GitHubRateLimitError:
                raise
            except GitHubError:
                return []

        return list(await asyncio.gather(*(_comments_for(issue) for issue in recent)))

    # ------------------------------------------------------------------
    # Repo health / PR acceptance odds
    # ------------------------------------------------------------------

    async def count_open_pulls(self, full_name: str, *, cap: int = 100) -> int:
        """Count open pull requests, stopping once ``cap`` is reached.

        The result is capped at ``cap``; reaching the cap means "at least cap".
        """
        if cap <= 0:
            return 0
        total = 0
        page = 1
        while total < cap:
            per_page = min(100, cap - total)
            data = await self._get_json(
                f"/repos/{full_name}/pulls",
                params={"state": "open", "per_page": per_page, "page": page},
            )
            if not isinstance(data, list) or not data:
                break
            total += len(data)
            if len(data) < per_page:
                break
            page += 1
        return min(total, cap)

    async def get_recent_closed_pulls(self, full_name: str, *, limit: int = 10) -> list[ClosedPR]:
        """Return the most recently updated closed pull requests (merged or not)."""
        data = await self._get_json(
            f"/repos/{full_name}/pulls",
            params={"state": "closed", "sort": "updated", "direction": "desc", "per_page": max(1, limit)},
        )
        if not isinstance(data, list):
            return []
        pulls: list[ClosedPR] = []
        for raw in data[:limit]:
            try:
                pulls.append(map_closed_pull(raw))
            except Exception:
                continue
        return pulls

    async def count_recent_commits(self, full_name: str, *, since: datetime, cap: int = 100) -> int:
        """Count commits on the default branch since ``since`` (capped at ``cap``)."""
        if cap <= 0:
            return 0
        since_utc = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        per_page = min(100, cap)
        try:
            data = await self._get_json(
                f"/repos/{full_name}/commits",
                params={"since": since_utc.astimezone(timezone.utc).isoformat(), "per_page": per_page},
            )
        except GitHubError as exc:
            # GitHub returns 409 for repositories with no commits yet.
            if "409" in str(exc):
                return 0
            raise
        if not isinstance(data, list):
            return 0
        return min(len(data), cap)

    async def get_open_beginner_issues(
        self,
        full_name: str,
        *,
        labels: tuple[str, ...] = ("good first issue", "help wanted"),
        per_page: int = 100,
        body_limit: int | None = None,
    ) -> list[IssueCandidate]:
        """Fetch open issues carrying any of the given beginner labels.

        Excludes pull requests (the REST issues endpoint returns both) and
        deduplicates issues that carry more than one matching label.  The list
        is capped at ``per_page`` entries per label, so the returned count is a
        lower bound for very large backlogs.
        """

        async def _for_label(label: str) -> list[dict[str, Any]]:
            data = await self._get_json(
                f"/repos/{full_name}/issues",
                params={
                    "state": "open",
                    "labels": label,
                    "sort": "updated",
                    "direction": "desc",
                    "per_page": min(100, max(1, per_page)),
                },
            )
            return data if isinstance(data, list) else []

        pages = await asyncio.gather(*(_for_label(label) for label in labels))
        issues: list[IssueCandidate] = []
        seen: set[int] = set()
        for page in pages:
            for raw in page:
                if not isinstance(raw, dict) or "pull_request" in raw:
                    continue
                try:
                    number = int(raw["number"])
                except (KeyError, TypeError, ValueError):
                    continue
                if number in seen:
                    continue
                seen.add(number)
                try:
                    issues.append(map_issue(raw, repo_full_name=full_name, body_limit=body_limit))
                except Exception:
                    continue
        return issues

    # ------------------------------------------------------------------
    # Docs & tree
    # ------------------------------------------------------------------

    async def list_contents(self, full_name: str, path: str = "") -> list[dict[str, Any]]:
        suffix = f"/{quote(path, safe='/')}" if path else ""
        data = await self._get_json(f"/repos/{full_name}/contents{suffix}")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return [data]
        return []

    async def get_file_text(self, full_name: str, path: str) -> str | None:
        try:
            resp = await self._request("GET", f"/repos/{full_name}/contents/{quote(path, safe='/')}", accept=RAW_ACCEPT)
        except GitHubNotFound:
            return None
        return resp.text

    async def find_contributing(self, full_name: str) -> str | None:
        try:
            root = await self.list_contents(full_name)
        except GitHubError:
            return None
        directories: list[str] = []
        for entry in root:
            name = str(entry.get("name") or "").lower()
            if entry.get("type") == "file" and (name in _CONTRIBUTING_NAMES or name.startswith("contributing.")):
                return str(entry.get("path") or entry.get("name"))
            if entry.get("type") == "dir" and name in (".github", "docs", "doc"):
                directories.append(str(entry.get("path") or entry.get("name")))
        for directory in directories:
            try:
                entries = await self.list_contents(full_name, directory)
            except GitHubError:
                continue
            for entry in entries:
                name = str(entry.get("name") or "").lower()
                if entry.get("type") == "file" and (name in _CONTRIBUTING_NAMES or name.startswith("contributing.")):
                    return str(entry.get("path") or f"{directory}/{entry.get('name')}")
        return None

    async def get_readme(self, full_name: str) -> str | None:
        try:
            resp = await self._request("GET", f"/repos/{full_name}/readme", accept=RAW_ACCEPT)
        except GitHubNotFound:
            return None
        text = resp.text
        if text.lstrip().startswith("{"):
            try:
                import base64

                payload = resp.json()
                if isinstance(payload, dict) and payload.get("content"):
                    text = base64.b64decode(payload["content"]).decode("utf-8", errors="replace")
            except Exception:
                pass
        return text[:20000] if len(text) > 20000 else text

    async def get_repo_docs(self, full_name: str) -> RepoDocs:
        contributing, readme = await asyncio.gather(
            self.find_contributing(full_name),
            self.get_readme(full_name),
            return_exceptions=False,
        )
        return RepoDocs(contributing_path=contributing, readme_text=readme)

    async def get_repo_tree(self, full_name: str, branch: str, max_entries: int = 120) -> list[str]:
        data = await self._get_json(
            f"/repos/{full_name}/git/trees/{quote(branch, safe='')}",
            params={"recursive": "1"},
        )
        if not isinstance(data, dict):
            return []
        paths: list[str] = []
        for entry in data.get("tree") or []:
            if entry.get("type") != "blob":
                continue
            path = str(entry.get("path") or "")
            if not path:
                continue
            parts = path.split("/")
            if any(part in _NOISE_DIRS for part in parts[:-1]):
                continue
            paths.append(path)
        paths.sort(key=lambda p: (p.count("/"), p.lower()))
        return paths[:max_entries]
