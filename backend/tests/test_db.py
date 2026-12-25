import json
from datetime import timedelta

import httpx

from backend.config import Settings
from backend.db import Storage
from backend.schemas import GamePlan, IssueCandidate, ProfileRequest, RankedIssue, RepoMeta, utcnow
from backend.tests.test_pipeline import build_scenario

NOW = utcnow()


def sb_settings(**overrides):
    base = dict(
        supabase_url="https://proj.supabase.co",
        supabase_service_key="service-key",
        cache_ttl_hours=24,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def ranked_issue():
    issue = IssueCandidate(
        repo_full_name="acme/demo",
        number=3,
        title="Fix docs",
        url="https://github.com/acme/demo/issues/3",
        labels=["good first issue"],
    )
    repo = RepoMeta(full_name="acme/demo", html_url="https://github.com/acme/demo", stars=10)
    return RankedIssue(
        issue=issue,
        repo=repo,
        fit_score=88,
        summary="Nice starter issue.",
        skills_needed=["Python"],
        estimated_effort="<1h",
        health=None,
        game_plan=GamePlan(steps_markdown="1. Do it", files_to_read=["README.md"]),
    )


class SupabaseMock:
    """Tiny in-memory PostgREST stand-in that records requests."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.tables: dict[str, list[dict]] = {"cached_repos": [], "saved_issues": [], "scan_history": []}
        self.fail = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail:
            return httpx.Response(500, text="boom")
        table = request.url.path.rsplit("/rest/v1/", 1)[-1]
        rows = self.tables.setdefault(table, [])
        method = request.method
        if method == "GET":
            result = list(rows)
            for key, value in request.url.params.items():
                if key in ("select", "order", "limit", "on_conflict"):
                    continue
                if value.startswith("eq."):
                    wanted = value[3:]
                    result = [row for row in result if str(row.get(key)) == wanted]
            for key, ascending in self._order(request.url.params.get("order")):
                result.sort(key=lambda row: str(row.get(key) or ""), reverse=not ascending)
            limit = int(request.url.params.get("limit") or 0)
            return httpx.Response(200, json=result[:limit] if limit else result)
        if method == "POST":
            payload = json.loads(request.content or b"[]")
            items = payload if isinstance(payload, list) else [payload]
            for item in items:
                existing = next((row for row in rows if row.get("id") == item.get("id")), None)
                if existing is not None:
                    existing.update(item)
                else:
                    rows.append(item)
            return httpx.Response(201, content=b"")
        if method == "DELETE":
            matched = list(rows)
            for key, value in request.url.params.items():
                if value.startswith("eq."):
                    wanted = value[3:]
                    matched = [row for row in matched if str(row.get(key)) == wanted]
            self.tables[table] = [row for row in rows if row not in matched]
            if "return=representation" in request.headers.get("prefer", ""):
                return httpx.Response(200, json=matched)
            return httpx.Response(204)
        return httpx.Response(405)

    @staticmethod
    def _order(order: str | None):
        if not order:
            return []
        parts = order.split(".")  # e.g. created_at.desc
        return [(parts[0], len(parts) < 2 or parts[1] != "desc")]


def make_storage(mock: SupabaseMock) -> Storage:
    http = httpx.AsyncClient(transport=httpx.MockTransport(mock.handler))
    return Storage(sb_settings(), client=http)


async def test_repo_cache_roundtrip_and_ttl():
    mock = SupabaseMock()
    storage = make_storage(mock)
    assert storage.backend_name == "supabase"

    await storage.set_repo_cache("acme/demo", {"repo": {"full_name": "acme/demo"}, "stars": 10})
    post = [r for r in mock.requests if r.method == "POST"][0]
    assert post.url.params["on_conflict"] == "repo_full_name"
    assert post.headers["apikey"] == "service-key"
    assert post.headers["authorization"] == "Bearer service-key"
    assert "resolution=merge-duplicates" in post.headers["prefer"]

    cached = await storage.get_repo_cache("acme/demo")
    assert cached is not None and cached["stars"] == 10

    # Expire the cache entry → miss.
    mock.tables["cached_repos"][0]["data"]["cached_at"] = (NOW - timedelta(hours=48)).isoformat()
    storage._repo_cache.clear()
    assert await storage.get_repo_cache("acme/demo") is None


async def test_bookmarks_roundtrip_and_isolation():
    mock = SupabaseMock()
    storage = make_storage(mock)
    issue = ranked_issue()

    created = await storage.add_bookmark("client-1", issue)
    assert created.id and created.issue.issue.number == 3

    # Same URL again → returns the existing bookmark instead of duplicating.
    again = await storage.add_bookmark("client-1", issue)
    assert again.id == created.id
    assert len([r for r in mock.requests if r.method == "POST"]) == 1

    listed = await storage.list_bookmarks("client-1")
    assert [b.id for b in listed] == [created.id]
    assert listed[0].issue.fit_score == 88
    assert await storage.list_bookmarks("client-2") == []

    assert not await storage.remove_bookmark("client-2", created.id)
    assert await storage.list_bookmarks("client-1")
    assert await storage.remove_bookmark("client-1", created.id)
    assert await storage.list_bookmarks("client-1") == []


async def test_scan_history_roundtrip():
    mock = SupabaseMock()
    storage = make_storage(mock)
    pipeline, _gh, _llm, _memory_storage, _settings = build_scenario()
    result = await pipeline.run_scan("scan-sb-1", ProfileRequest(skills=["Python"]))

    await storage.save_scan("client-1", result)
    history = await storage.list_scans("client-1")
    assert len(history) == 1
    assert history[0].scan_id == "scan-sb-1"
    assert history[0].top_score == 92
    assert history[0].issue_count == 3
    assert history[0].repo_count == 2

    fetched = await storage.get_scan("client-1", "scan-sb-1")
    assert fetched is not None and fetched.scan_id == "scan-sb-1"
    assert len(fetched.top_picks) == 2
    assert await storage.get_scan("client-2", "scan-sb-1") is None


async def test_supabase_outage_falls_back_to_memory():
    mock = SupabaseMock()
    mock.fail = True
    storage = make_storage(mock)
    await storage.set_repo_cache("acme/demo", {"stars": 5})
    cached = await storage.get_repo_cache("acme/demo")
    assert cached is not None and cached["stars"] == 5

    issue = ranked_issue()
    bookmark = await storage.add_bookmark("client-1", issue)
    assert [b.id for b in await storage.list_bookmarks("client-1")] == [bookmark.id]
    assert await storage.remove_bookmark("client-1", bookmark.id)
    assert await storage.list_bookmarks("client-1") == []


def test_memory_backend_used_without_configuration():
    storage = Storage(Settings(_env_file=None, supabase_url="", supabase_service_key=""))
    assert storage.backend_name == "memory"
