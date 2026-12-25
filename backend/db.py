"""Persistence: Supabase (PostgREST) when configured, in-memory otherwise.

All access happens server-side with the service-role key, so the Supabase
tables can keep Row Level Security enabled with no public policies.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .config import Settings
from .preferences import feedback_identity, issue_identity, repo_identity
from .schemas import (
    Bookmark,
    FeedbackRequest,
    IssueFeedback,
    RankedIssue,
    RepoMeta,
    ScanHistoryItem,
    ScanResult,
    utcnow,
)

logger = logging.getLogger(__name__)


class StorageError(RuntimeError):
    pass


def _parse_iso(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class Storage:
    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self._use_supabase = settings.supabase_configured
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=15.0)
        # In-memory mirror (also the full backend when Supabase is not configured).
        self._repo_cache: dict[str, dict[str, Any]] = {}
        self._bookmarks: dict[str, dict[str, Bookmark]] = {}
        self._scans: dict[str, dict[str, Any]] = {}
        self._feedback: dict[str, dict[str, IssueFeedback]] = {}

    @property
    def backend_name(self) -> str:
        return "supabase" if self._use_supabase else "memory"

    async def reconfigure(self, settings: Settings) -> None:
        """Apply updated Supabase credentials without dropping in-memory state."""
        self.settings = settings
        self._use_supabase = settings.supabase_configured
        if self._owns_client:
            old_client = self._client
            self._client = httpx.AsyncClient(timeout=15.0)
            try:
                await old_client.aclose()
            except Exception:  # pragma: no cover - defensive
                pass

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------
    # Supabase PostgREST helper
    # ------------------------------------------------------------------

    async def _sb(
        self,
        method: str,
        table: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        url = f"{self.settings.supabase_url.rstrip('/')}/rest/v1/{table}"
        key = self.settings.supabase_service_key
        request_headers = {
            "apikey": key,
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        if headers:
            request_headers.update(headers)
        try:
            resp = await self._client.request(method, url, params=params, json=json_body, headers=request_headers)
        except httpx.HTTPError as exc:
            raise StorageError(f"Supabase request failed: {exc}") from exc
        if resp.status_code >= 400:
            raise StorageError(f"Supabase {resp.status_code} on {table}: {resp.text[:200]}")
        if resp.status_code == 204 or not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            return None

    # ------------------------------------------------------------------
    # Repo cache (TTL)
    # ------------------------------------------------------------------

    def _fresh(self, cached_at: Any) -> bool:
        dt = _parse_iso(cached_at)
        if dt is None:
            return False
        return utcnow() - dt <= timedelta(hours=self.settings.cache_ttl_hours)

    async def get_repo_cache(self, full_name: str) -> dict[str, Any] | None:
        if self._use_supabase:
            try:
                rows = await self._sb(
                    "GET",
                    "cached_repos",
                    params={"repo_full_name": f"eq.{full_name}", "select": "data,fetched_at", "limit": "1"},
                )
                if rows:
                    data = rows[0].get("data") or {}
                    if self._fresh(data.get("cached_at") or rows[0].get("fetched_at")):
                        self._repo_cache[full_name] = data
                        return data
                return None
            except StorageError as exc:
                logger.warning("Repo cache read failed, using memory: %s", exc)
        data = self._repo_cache.get(full_name)
        if data and self._fresh(data.get("cached_at")):
            return data
        return None

    async def set_repo_cache(self, full_name: str, data: dict[str, Any]) -> None:
        payload = {**data, "cached_at": utcnow().isoformat()}
        self._repo_cache[full_name] = payload
        if self._use_supabase:
            pushed_at = payload.get("pushed_at")
            stars = payload.get("stars", 0)
            row = {
                "repo_full_name": full_name,
                "data": payload,
                "fetched_at": payload["cached_at"],
                "pushed_at": pushed_at,
                "stars": stars,
            }
            try:
                await self._sb(
                    "POST",
                    "cached_repos",
                    params={"on_conflict": "repo_full_name"},
                    json_body=row,
                    headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
                )
            except StorageError as exc:
                logger.warning("Repo cache write failed: %s", exc)

    # ------------------------------------------------------------------
    # Bookmarks
    # ------------------------------------------------------------------

    def _row_to_bookmark(self, row: dict[str, Any]) -> Bookmark:
        return Bookmark(
            id=str(row["id"]),
            created_at=_parse_iso(row.get("created_at")) or utcnow(),
            issue=RankedIssue.model_validate(row["data"]),
        )

    async def list_bookmarks(self, client_id: str) -> list[Bookmark]:
        if self._use_supabase:
            try:
                rows = await self._sb(
                    "GET",
                    "saved_issues",
                    params={"client_id": f"eq.{client_id}", "select": "*", "order": "created_at.desc"},
                )
                if rows is not None:
                    return [self._row_to_bookmark(row) for row in rows]
            except StorageError as exc:
                logger.warning("Bookmark list failed, using memory: %s", exc)
        items = list(self._bookmarks.get(client_id, {}).values())
        items.sort(key=lambda b: b.created_at, reverse=True)
        return items

    async def add_bookmark(self, client_id: str, issue: RankedIssue) -> Bookmark:
        existing = await self.list_bookmarks(client_id)
        for bookmark in existing:
            if bookmark.issue.issue.url == issue.issue.url:
                return bookmark
        bookmark = Bookmark(id=str(uuid.uuid4()), created_at=utcnow(), issue=issue)
        self._bookmarks.setdefault(client_id, {})[bookmark.id] = bookmark
        if self._use_supabase:
            row = {
                "id": bookmark.id,
                "client_id": client_id,
                "repo_full_name": issue.repo.full_name,
                "issue_number": issue.issue.number,
                "issue_url": issue.issue.url,
                "title": issue.issue.title,
                "fit_score": issue.fit_score,
                "data": issue.model_dump(mode="json"),
                "created_at": bookmark.created_at.isoformat(),
            }
            try:
                await self._sb(
                    "POST",
                    "saved_issues",
                    json_body=row,
                    headers={"Prefer": "resolution=ignore-duplicates,return=minimal"},
                )
            except StorageError as exc:
                logger.warning("Bookmark write failed: %s", exc)
        return bookmark

    async def remove_bookmark(self, client_id: str, bookmark_id: str) -> bool:
        removed = False
        bucket = self._bookmarks.get(client_id, {})
        if bookmark_id in bucket:
            del bucket[bookmark_id]
            removed = True
        if self._use_supabase:
            try:
                rows = await self._sb(
                    "DELETE",
                    "saved_issues",
                    params={"id": f"eq.{bookmark_id}", "client_id": f"eq.{client_id}"},
                    headers={"Prefer": "return=representation"},
                )
                if rows:
                    removed = True
            except StorageError as exc:
                logger.warning("Bookmark delete failed: %s", exc)
        return removed

    # ------------------------------------------------------------------
    # Done / not-interested issue & repo feedback
    # ------------------------------------------------------------------

    def _row_to_feedback(self, row: dict[str, Any]) -> IssueFeedback:
        data = row.get("data") or {}
        if isinstance(data, str):
            try:
                import json

                data = json.loads(data)
            except ValueError:
                data = {}
        issue_payload = data.get("issue") if isinstance(data, dict) else None
        repo_payload = data.get("repo") if isinstance(data, dict) else None
        issue = None
        repo = None
        try:
            if issue_payload:
                issue = RankedIssue.model_validate(issue_payload)
            if repo_payload:
                repo = RepoMeta.model_validate(repo_payload)
        except Exception:  # noqa: BLE001 - keep feedback metadata if a snapshot is corrupt
            issue = None
            repo = None
        target_type = row.get("target_type") or ("issue" if issue is not None else "repo")
        return IssueFeedback(
            id=str(row["id"]),
            target_type=target_type,
            state=row["state"],
            key=str(row.get("decision_key") or row.get("key") or ""),
            repo_full_name=str(row.get("repo_full_name") or ""),
            issue_number=row.get("issue_number"),
            issue_url=row.get("issue_url"),
            title=str(row.get("title") or ""),
            created_at=_parse_iso(row.get("created_at")) or utcnow(),
            updated_at=_parse_iso(row.get("updated_at") or row.get("created_at")) or utcnow(),
            issue=issue,
            repo=repo,
        )

    async def list_feedback(self, client_id: str) -> list[IssueFeedback]:
        if self._use_supabase:
            try:
                rows = await self._sb(
                    "GET",
                    "issue_feedback",
                    params={"client_id": f"eq.{client_id}", "select": "*", "order": "updated_at.desc"},
                )
                if rows is not None:
                    return [self._row_to_feedback(row) for row in rows]
            except StorageError as exc:
                logger.warning("Feedback list failed, using memory: %s", exc)
        items = list(self._feedback.get(client_id, {}).values())
        items.sort(key=lambda item: item.updated_at, reverse=True)
        return items

    async def set_feedback(self, client_id: str, request: FeedbackRequest) -> IssueFeedback:
        if request.target_type == "repo" and request.repo is None and request.issue is not None:
            request.repo = request.issue.repo
        if request.target_type == "issue":
            if request.issue is None:
                raise ValueError("issue is required for an issue decision")
            ranked = request.issue
            key = issue_identity(ranked.repo.full_name, ranked.issue.number, ranked.issue.url)
            repo_full_name = ranked.repo.full_name
            issue_number: int | None = ranked.issue.number
            issue_url: str | None = ranked.issue.url
            title = ranked.issue.title
            data = {"issue": ranked.model_dump(mode="json")}
        else:
            repo = request.repo
            if repo is None:
                raise ValueError("repo is required for a repo decision")
            key = repo_identity(repo.full_name)
            repo_full_name = repo.full_name
            issue_number = None
            issue_url = None
            title = repo.full_name
            data = {"repo": repo.model_dump(mode="json")}

        existing = self._feedback.get(client_id, {}).get(key)
        if existing is None and self._use_supabase:
            try:
                rows = await self._sb(
                    "GET",
                    "issue_feedback",
                    params={
                        "client_id": f"eq.{client_id}",
                        "decision_key": f"eq.{key}",
                        "select": "*",
                        "limit": "1",
                    },
                )
                if rows:
                    existing = self._row_to_feedback(rows[0])
                    self._feedback.setdefault(client_id, {})[key] = existing
            except StorageError as exc:
                logger.warning("Feedback lookup failed, using memory: %s", exc)

        now = utcnow()
        item = IssueFeedback(
            id=existing.id if existing is not None else str(uuid.uuid4()),
            target_type=request.target_type,
            state=request.state,
            key=key,
            repo_full_name=repo_full_name,
            issue_number=issue_number,
            issue_url=issue_url,
            title=title,
            created_at=existing.created_at if existing is not None else now,
            updated_at=now,
            issue=request.issue if request.target_type == "issue" else None,
            repo=request.repo if request.target_type == "repo" else None,
        )
        self._feedback.setdefault(client_id, {})[key] = item
        if self._use_supabase:
            row = {
                "id": item.id,
                "client_id": client_id,
                "target_type": item.target_type,
                "state": item.state,
                "decision_key": item.key,
                "repo_full_name": item.repo_full_name,
                "issue_number": item.issue_number,
                "issue_url": item.issue_url,
                "title": item.title,
                "data": data,
                "created_at": item.created_at.isoformat(),
                "updated_at": item.updated_at.isoformat(),
            }
            try:
                await self._sb(
                    "POST",
                    "issue_feedback",
                    params={"on_conflict": "client_id,decision_key"},
                    json_body=row,
                    headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
                )
            except StorageError as exc:
                logger.warning("Feedback write failed: %s", exc)
        return item

    async def remove_feedback(self, client_id: str, feedback_id: str) -> bool:
        removed = False
        bucket = self._feedback.get(client_id, {})
        for key, item in list(bucket.items()):
            if item.id == feedback_id:
                del bucket[key]
                removed = True
                break
        if self._use_supabase:
            try:
                rows = await self._sb(
                    "DELETE",
                    "issue_feedback",
                    params={"id": f"eq.{feedback_id}", "client_id": f"eq.{client_id}"},
                    headers={"Prefer": "return=representation"},
                )
                if rows:
                    removed = True
            except StorageError as exc:
                logger.warning("Feedback delete failed: %s", exc)
        return removed

    async def get_feedback_map(self, client_id: str) -> dict[str, str]:
        """Return ``{deterministic_key: state}`` for hard exclusion + weighting."""
        result: dict[str, str] = {}
        for item in await self.list_feedback(client_id):
            key = feedback_identity(item)
            if key:
                result[key] = item.state
        return result

    # ------------------------------------------------------------------
    # Scan history
    # ------------------------------------------------------------------

    def _history_item(self, row: dict[str, Any]) -> ScanHistoryItem:
        return ScanHistoryItem(
            scan_id=str(row["id"]),
            created_at=_parse_iso(row.get("created_at")) or utcnow(),
            handle=row.get("handle"),
            skills=list(row.get("skills") or []),
            status=row.get("status") or "done",
            top_score=int(row.get("top_score") or 0),
            issue_count=int(row.get("issue_count") or 0),
            repo_count=int(row.get("repo_count") or 0),
            duration_seconds=float(row.get("duration_seconds") or 0.0),
        )

    async def save_scan(self, client_id: str, result: ScanResult) -> None:
        skills = result.profile.skills
        top_score = max((pick.fit_score for pick in result.top_picks), default=0)
        issue_count = sum(len(repo.issues) for repo in result.repos)
        row = {
            "id": result.scan_id,
            "client_id": client_id,
            "handle": result.profile.handle,
            "skills": skills,
            "status": "done",
            "top_score": top_score,
            "issue_count": issue_count,
            "repo_count": len(result.repos),
            "duration_seconds": result.stats.duration_seconds,
            "result": result.model_dump(mode="json"),
            "created_at": result.created_at.isoformat(),
        }
        self._scans[result.scan_id] = row
        if self._use_supabase:
            try:
                await self._sb(
                    "POST",
                    "scan_history",
                    params={"on_conflict": "id"},
                    json_body=row,
                    headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
                )
            except StorageError as exc:
                logger.warning("Scan history write failed: %s", exc)

    async def list_scans(self, client_id: str, limit: int = 20) -> list[ScanHistoryItem]:
        if self._use_supabase:
            try:
                rows = await self._sb(
                    "GET",
                    "scan_history",
                    params={
                        "client_id": f"eq.{client_id}",
                        "select": "id,created_at,handle,skills,status,top_score,issue_count,repo_count,duration_seconds",
                        "order": "created_at.desc",
                        "limit": str(limit),
                    },
                )
                if rows is not None:
                    return [self._history_item(row) for row in rows]
            except StorageError as exc:
                logger.warning("Scan history list failed, using memory: %s", exc)
        rows_mem = [row for row in self._scans.values() if row.get("client_id") == client_id]
        rows_mem.sort(key=lambda row: row.get("created_at") or "", reverse=True)
        return [self._history_item(row) for row in rows_mem[:limit]]

    async def get_scan(self, client_id: str, scan_id: str) -> ScanResult | None:
        if self._use_supabase:
            try:
                rows = await self._sb(
                    "GET",
                    "scan_history",
                    params={
                        "id": f"eq.{scan_id}",
                        "client_id": f"eq.{client_id}",
                        "select": "result",
                        "limit": "1",
                    },
                )
                if rows:
                    result = rows[0].get("result")
                    return ScanResult.model_validate(result) if result else None
            except StorageError as exc:
                logger.warning("Scan history read failed, using memory: %s", exc)
        row = self._scans.get(scan_id)
        if row and row.get("client_id") == client_id and row.get("result"):
            return ScanResult.model_validate(row["result"])
        return None
