import asyncio
import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.db import Storage
from backend.main import create_app
from backend.pipeline import PipelineError
from backend.profile import build_profile
from backend.schemas import (
    GamePlan,
    IssueCandidate,
    LLMStatus,
    LLMTrace,
    RankedIssue,
    RankedRepo,
    RepoMeta,
    ScanEvent,
    ScanResult,
    ScanStats,
    TopRepo,
)

HEADERS_A = {"X-Client-Id": "client-a"}
HEADERS_B = {"X-Client-Id": "client-b"}


def make_ranked() -> RankedIssue:
    issue = IssueCandidate(
        repo_full_name="acme/demo",
        number=3,
        title="Fix docs",
        url="https://github.com/acme/demo/issues/3",
        labels=["good first issue"],
        body="Typo in the README",
        author="alice",
        comments_count=1,
    )
    repo = RepoMeta(
        full_name="acme/demo",
        html_url="https://github.com/acme/demo",
        description="Demo project",
        stars=42,
        forks=1,
        language="Python",
        topics=["cli"],
    )
    return RankedIssue(
        issue=issue,
        repo=repo,
        fit_score=90,
        summary="Great starter issue.",
        skills_needed=["Python"],
        estimated_effort="<1h",
        red_flags=[],
        game_plan=GamePlan(steps_markdown="1. Read README.md", files_to_read=["README.md"]),
    )


class FakeLLM:
    model = "fake-model"

    async def status(self, probe_json=False, light=False):
        return LLMStatus(reachable=True, base_url="http://llm.test/v1", model=self.model, latency_ms=5, json_mode=True if probe_json else None)

    async def aclose(self):
        pass


class FakePipeline:
    def __init__(self, settings, storage):
        self.settings = settings
        self.storage = storage
        self.llm = FakeLLM()
        self.mode = "ok"

    async def build_profile(self, request):
        if not request.handle and not request.skills and not request.niche:
            raise PipelineError("No skills found.")
        return build_profile(request.handle, [], request.skills, niche=request.niche)

    async def run_scan(self, scan_id, request, emit=None):
        profile = await self.build_profile(request)

        async def send(type_, stage, message, data=None):
            if emit is not None:
                await emit(ScanEvent(type=type_, stage=stage, message=message, data=data or {}))

        await send("stage_started", "profile", "Building profile…")
        if self.mode == "slow":
            await asyncio.sleep(30)
        if self.mode == "fail":
            raise PipelineError("boom")
        if self.mode == "crash":
            raise RuntimeError("kaput")
        traces: list[LLMTrace] = []
        if self.mode == "trace":
            trace = LLMTrace(
                step="query_gen",
                target=None,
                model="fake-model",
                messages=[{"role": "system", "content": "Plan searches"}, {"role": "user", "content": "Generate queries."}],
                raw_response="<" + "think>" + "reasoning" + "<" + "/think>" + '{"repo_queries": []}',
                latency_ms=17,
                prompt_tokens=12,
                completion_tokens=8,
                total_tokens=20,
                status="ok",
            )
            traces.append(trace)
            await send("llm_trace", "trace", "[LLM] query_gen · 17ms · ok", trace.model_dump(mode="json"))
        ranked = make_ranked()
        await send(
            "issue_scored",
            "scoring",
            "90/100 · acme/demo#3 — Fix docs",
            {"fit_score": 90, "repo_full_name": "acme/demo", "issue_number": 3, "title": "Fix docs", "url": ranked.issue.url, "scored": 1, "total": 1},
        )
        await send("stage_started", "game_plans", "Writing game plan…")
        return ScanResult(
            scan_id=scan_id,
            profile=profile,
            repos=[RankedRepo(repo=ranked.repo, issues=[ranked])],
            top_picks=[ranked],
            github_queries=["is:issue is:open label:\"good first issue\""],
            web_queries=[],
            stats=ScanStats(discovered_issues=1, unique_repos=1, issues_checked=1, issues_passed_filters=1, issues_scored=1, llm_calls=3, duration_seconds=0.1),
            trace=traces,
        )


@pytest.fixture
def api(tmp_path):
    settings = Settings(
        _env_file=None,
        supabase_url="",
        supabase_service_key="",
        cors_origins="http://localhost:5173",
        settings_file=str(tmp_path / ".env"),
    )
    storage = Storage(settings)
    pipeline = FakePipeline(settings, storage)
    app = create_app(settings, pipeline=pipeline)
    with TestClient(app) as client:
        yield client, pipeline


@pytest.fixture
def real_api(tmp_path):
    env_file = tmp_path / ".env"
    settings = Settings(
        _env_file=None,
        github_token="",
        llm_base_url="http://127.0.0.1:9/v1",
        llm_api_key="",
        llm_model="initial-model",
        tavily_api_key="",
        supabase_url="",
        supabase_service_key="",
        cors_origins="http://localhost:5173",
        settings_file=str(env_file),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        yield client, app, env_file


def wait_for_scan(client, scan_id, headers, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get(f"/scan/{scan_id}", headers=headers).json()
        if data["status"] in ("done", "error"):
            return data
        time.sleep(0.02)
    raise AssertionError("scan did not finish in time")


def test_health_and_llm_status(api):
    client, _ = api
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "github_configured": False, "supabase_configured": False, "web_search_configured": False}

    status = client.get("/llm/status?probe_json=true")
    assert status.status_code == 200
    assert status.json()["reachable"] is True
    assert status.json()["json_mode"] is True
    assert status.json()["model"] == "fake-model"


def test_profile_endpoint(api):
    client, _ = api
    response = client.post("/profile", json={"handle": "@octocat", "skills": ["Python", "Python", " React "]})
    assert response.status_code == 200
    profile = response.json()
    assert profile["handle"] == "octocat"
    assert profile["skills"] == ["Python", "React"]

    missing = client.post("/profile", json={"handle": None, "skills": []})
    assert missing.status_code == 400
    assert "No skills found" in missing.json()["detail"]


def test_scan_validation_errors(api):
    client, _ = api
    assert client.post("/scan", json={}).status_code == 400
    bad_handle = client.post("/scan", json={"handle": "not a handle", "skills": []})
    assert bad_handle.status_code == 400
    assert "valid GitHub username" in bad_handle.json()["detail"]


def test_scan_star_filter_validation(api):
    client, _ = api
    too_low = client.post("/scan", json={"skills": ["Python"], "max_stars": 49})
    assert too_low.status_code == 400
    assert "at least 50" in too_low.json()["detail"]

    # A max that reaches mega-repos requires the explicit toggle.
    no_toggle = client.post("/scan", json={"skills": ["Python"], "max_stars": 20000})
    assert no_toggle.status_code == 400
    assert "include_mega_repos" in no_toggle.json()["detail"]
    assert client.post("/scan", json={"skills": ["Python"], "max_stars": 50000}).status_code == 400

    # Valid combinations are accepted.
    assert client.post("/scan", json={"skills": ["Python"], "max_stars": 1200}).status_code == 202
    assert client.post("/scan", json={"skills": ["Python"], "include_mega_repos": True}).status_code == 202
    assert client.post(
        "/scan", json={"skills": ["Python"], "max_stars": 25000, "include_mega_repos": True}
    ).status_code == 202


def test_scan_history_roundtrips_top_repos_and_accepts_legacy_payload(api):
    client, pipeline = api
    ranked = make_ranked()
    top = TopRepo(
        full_name=ranked.repo.full_name,
        html_url=ranked.repo.html_url,
        description=ranked.repo.description,
        default_branch="main",
        language="Python",
        topics=["cli"],
        forks=1,
        stars=42,
        last_pushed_at=ranked.repo.pushed_at,
        repo_fit_score=87,
        why_contribute="Small Python repo with quick reviews.",
        maintainer_speed="fast",
        median_merge_hours=7.5,
        first_time_friendliness=0.8,
        closed_prs_sampled=10,
        merged_prs_sampled=8,
        outside_merged_prs=6,
        commits_last_30d=14,
        open_prs=3,
        has_contributing=True,
        contributing_path="CONTRIBUTING.md",
        contributing_excerpt="Run pytest before opening a PR.",
        open_beginner_issues_count=4,
        starter_issues=[ranked],
    )
    result = ScanResult(
        scan_id="scan-top-repos",
        profile=build_profile("dev", [], ["Python"]),
        repos=[RankedRepo(repo=ranked.repo, issues=[ranked])],
        top_repos=[top],
        top_picks=[ranked],
        stats=ScanStats(issues_scored=1, repos_scored=1, repo_scoring_fallbacks=0),
    )
    asyncio.run(pipeline.storage.save_scan("client-a", result))

    fetched = client.get("/scans/scan-top-repos", headers=HEADERS_A)
    assert fetched.status_code == 200
    body = fetched.json()
    assert body["top_repos"][0]["full_name"] == "acme/demo"
    assert body["top_repos"][0]["repo_fit_score"] == 87
    assert body["top_repos"][0]["maintainer_speed"] == "fast"
    assert body["top_repos"][0]["first_time_friendliness"] == 0.8
    assert body["top_repos"][0]["why_contribute"].startswith("Small Python repo")
    assert body["top_repos"][0]["starter_issues"][0]["issue"]["number"] == 3
    assert body["stats"]["repos_scored"] == 1

    # Older stored scans have no top_repos / new stats fields and still validate.
    legacy_raw = result.model_dump(mode="json")
    legacy_raw["scan_id"] = "legacy-scan"
    legacy_raw.pop("top_repos")
    legacy_raw["stats"].pop("repos_scored")
    legacy_raw["stats"].pop("repo_scoring_fallbacks")
    legacy = ScanResult.model_validate(legacy_raw)
    assert legacy.top_repos == []
    assert legacy.stats.repos_scored == 0
    assert legacy.trace == []
    assert body["trace"] == []


def test_scan_happy_path_polling_and_sse(api):
    client, _ = api
    created = client.post("/scan", json={"skills": ["Python"]}, headers=HEADERS_A)
    assert created.status_code == 202
    scan_id = created.json()["scan_id"]

    status = wait_for_scan(client, scan_id, HEADERS_A)
    assert status["status"] == "done"
    assert status["error"] is None
    result = status["result"]
    assert result["scan_id"] == scan_id
    assert result["profile"]["skills"] == ["Python"]
    assert result["top_picks"][0]["fit_score"] == 90
    assert result["top_picks"][0]["game_plan"]["files_to_read"] == ["README.md"]
    assert result["stats"]["issues_scored"] == 1
    assert status["events"][-1]["type"] == "done"
    assert status["trace"] == []
    assert result["trace"] == []

    with client.stream("GET", f"/scan/{scan_id}/events", headers=HEADERS_A) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        body = "".join(resp.iter_text())
    events = [json.loads(line[len("data: "):]) for line in body.splitlines() if line.startswith("data: ")]
    types = [event["type"] for event in events]
    assert types == ["stage_started", "issue_scored", "stage_started", "done"]
    assert events[1]["data"]["fit_score"] == 90


def test_scan_trace_sse_endpoint_storage_and_isolation(api):
    client, pipeline = api
    pipeline.mode = "trace"
    created = client.post("/scan", json={"niche": "CLI tools"}, headers=HEADERS_A)
    assert created.status_code == 202
    scan_id = created.json()["scan_id"]

    status = wait_for_scan(client, scan_id, HEADERS_A)
    assert status["status"] == "done"
    result = status["result"]
    assert result["profile"]["niche"] == "CLI tools"
    assert result["profile"]["domains"] == ["CLI tools"]
    assert len(result["trace"]) == 1
    assert status["trace"][0]["step"] == "query_gen"
    assert status["trace"][0]["raw_response"] == result["trace"][0]["raw_response"]

    event_types = [event["type"] for event in status["events"]]
    assert event_types == ["stage_started", "llm_trace", "issue_scored", "stage_started", "done"]
    trace_event = status["events"][1]
    assert trace_event["stage"] == "trace"
    assert trace_event["data"]["step"] == "query_gen"

    # The SSE stream passes trace events through in order.
    with client.stream("GET", f"/scan/{scan_id}/events", headers=HEADERS_A) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())
    events = [json.loads(line[len("data: "):]) for line in body.splitlines() if line.startswith("data: ")]
    assert [event["type"] for event in events] == event_types
    assert events[1]["data"]["total_tokens"] == 20

    # Trace is stored on the scan history and exposed via the dedicated endpoint.
    stored = client.get(f"/scans/{scan_id}", headers=HEADERS_A)
    assert stored.status_code == 200
    assert stored.json()["trace"][0]["step"] == "query_gen"
    trace_resp = client.get(f"/scans/{scan_id}/trace", headers=HEADERS_A)
    assert trace_resp.status_code == 200
    trace_list = trace_resp.json()
    assert len(trace_list) == 1
    assert trace_list[0]["step"] == "query_gen"
    assert trace_list[0]["target"] is None
    assert trace_list[0]["model"] == "fake-model"
    assert trace_list[0]["latency_ms"] == 17
    assert trace_list[0]["prompt_tokens"] == 12
    assert trace_list[0]["raw_response"] == result["trace"][0]["raw_response"]
    assert trace_list[0]["messages"][0]["content"] == "Plan searches"

    # Client isolation and unknown scans.
    assert client.get(f"/scans/{scan_id}/trace", headers=HEADERS_B).status_code == 404
    assert client.get("/scans/does-not-exist/trace", headers=HEADERS_A).status_code == 404


def test_cancel_scan_endpoint(api):
    client, pipeline = api
    pipeline.mode = "slow"
    created = client.post("/scan", json={"skills": ["Python"]}, headers=HEADERS_A)
    assert created.status_code == 202
    scan_id = created.json()["scan_id"]

    # Other clients (and unknown ids) cannot cancel the job.
    assert client.post(f"/scan/{scan_id}/cancel", headers=HEADERS_B).status_code == 404
    assert client.post("/scan/does-not-exist/cancel", headers=HEADERS_A).status_code == 404

    cancelled = client.post(f"/scan/{scan_id}/cancel", headers=HEADERS_A)
    assert cancelled.status_code == 200
    assert cancelled.json() == {"cancelled": True}

    status = wait_for_scan(client, scan_id, HEADERS_A)
    assert status["status"] == "error"
    assert status["error"] == "Scan was cancelled."
    assert status["events"][-1]["type"] == "error"

    # Cancelling an already-finished job is a no-op.
    again = client.post(f"/scan/{scan_id}/cancel", headers=HEADERS_A)
    assert again.status_code == 200
    assert again.json() == {"cancelled": False}


def test_scan_error_paths(api):
    client, pipeline = api

    pipeline.mode = "fail"
    scan_id = client.post("/scan", json={"skills": ["Python"]}, headers=HEADERS_A).json()["scan_id"]
    status = wait_for_scan(client, scan_id, HEADERS_A)
    assert status["status"] == "error"
    assert status["error"] == "boom"
    assert status["result"] is None
    assert status["events"][-1]["type"] == "error"
    assert status["events"][-1]["message"] == "boom"

    pipeline.mode = "crash"
    scan_id = client.post("/scan", json={"skills": ["Python"]}, headers=HEADERS_A).json()["scan_id"]
    status = wait_for_scan(client, scan_id, HEADERS_A)
    assert status["status"] == "error"
    assert "Unexpected error: kaput" in status["error"]
    assert status["events"][-1]["type"] == "error"


def test_scan_history_and_client_isolation(api):
    client, _ = api
    scan_id = client.post("/scan", json={"handle": "octocat", "skills": ["Python"]}, headers=HEADERS_A).json()["scan_id"]
    wait_for_scan(client, scan_id, HEADERS_A)

    scans = client.get("/scans", headers=HEADERS_A)
    assert scans.status_code == 200
    items = scans.json()
    assert len(items) == 1
    assert items[0]["scan_id"] == scan_id
    assert items[0]["handle"] == "octocat"
    assert items[0]["top_score"] == 90
    assert items[0]["issue_count"] == 1 and items[0]["repo_count"] == 1

    fetched = client.get(f"/scans/{scan_id}", headers=HEADERS_A)
    assert fetched.status_code == 200
    assert fetched.json()["scan_id"] == scan_id
    assert fetched.json()["top_picks"][0]["issue"]["number"] == 3

    # Another client cannot see or fetch this scan's bookmark/history data.
    assert client.get("/scans", headers=HEADERS_B).json() == []
    assert client.get(f"/scans/{scan_id}", headers=HEADERS_B).status_code == 404
    assert client.get(f"/scan/{scan_id}", headers=HEADERS_B).status_code == 404
    assert client.get("/scan/does-not-exist", headers=HEADERS_A).status_code == 404
    assert client.get("/scan/does-not-exist/events", headers=HEADERS_A).status_code == 404


def test_bookmarks_crud_and_isolation(api):
    client, _ = api
    ranked = make_ranked().model_dump(mode="json")

    created = client.post("/bookmark", json={"issue": ranked}, headers=HEADERS_A)
    assert created.status_code == 201
    bookmark = created.json()
    assert bookmark["id"]
    assert bookmark["issue"]["issue"]["url"] == "https://github.com/acme/demo/issues/3"
    assert bookmark["issue"]["fit_score"] == 90

    # Saving the same issue twice returns the same bookmark.
    again = client.post("/bookmark", json={"issue": ranked}, headers=HEADERS_A)
    assert again.status_code == 201
    assert again.json()["id"] == bookmark["id"]

    listed = client.get("/bookmarks", headers=HEADERS_A)
    assert listed.status_code == 200
    assert [b["id"] for b in listed.json()] == [bookmark["id"]]
    assert client.get("/bookmarks", headers=HEADERS_B).json() == []

    # A different client cannot delete someone else's bookmark.
    assert client.delete(f"/bookmark/{bookmark['id']}", headers=HEADERS_B).status_code == 404
    assert len(client.get("/bookmarks", headers=HEADERS_A).json()) == 1
    assert client.delete(f"/bookmark/{bookmark['id']}", headers=HEADERS_A).json() == {"removed": True}
    assert client.get("/bookmarks", headers=HEADERS_A).json() == []
    assert client.delete(f"/bookmark/{bookmark['id']}", headers=HEADERS_A).status_code == 404


def test_feedback_crud_hard_exclusion_metadata_and_isolation(api):
    client, storage = api
    ranked = make_ranked()

    created = client.post(
        "/feedback",
        json={"state": "not_interested", "target_type": "issue", "issue": ranked.model_dump(mode="json")},
        headers=HEADERS_A,
    )
    assert created.status_code == 201
    feedback = created.json()
    assert feedback["id"]
    assert feedback["key"] == "acme/demo#3"
    assert feedback["target_type"] == "issue"
    assert feedback["state"] == "not_interested"
    assert feedback["issue"]["issue"]["number"] == 3

    # Upsert on the same deterministic issue key updates state in place.
    updated = client.post(
        "/feedback",
        json={"state": "done", "target_type": "issue", "issue": ranked.model_dump(mode="json")},
        headers=HEADERS_A,
    )
    assert updated.status_code == 201
    assert updated.json()["id"] == feedback["id"]
    assert updated.json()["state"] == "done"

    # Repo-level decision uses the repo snapshot via the issue fallback.
    repo_fb = client.post(
        "/feedback",
        json={"state": "not_interested", "target_type": "repo", "issue": ranked.model_dump(mode="json")},
        headers=HEADERS_A,
    )
    assert repo_fb.status_code == 201
    assert repo_fb.json()["key"] == "repo:acme/demo"
    assert repo_fb.json()["target_type"] == "repo"

    listed = client.get("/feedback", headers=HEADERS_A)
    assert listed.status_code == 200
    assert {item["key"] for item in listed.json()} == {"acme/demo#3", "repo:acme/demo"}
    # Client isolation: client B sees none and cannot delete client A's rows.
    assert client.get("/feedback", headers=HEADERS_B).json() == []
    assert client.delete(f"/feedback/{feedback['id']}", headers=HEADERS_B).status_code == 404
    assert len(client.get("/feedback", headers=HEADERS_A).json()) == 2

    # Validation: an issue decision requires an issue snapshot.
    bad = client.post("/feedback", json={"state": "done", "target_type": "issue"}, headers=HEADERS_A)
    assert bad.status_code == 422

    assert client.delete(f"/feedback/{feedback['id']}", headers=HEADERS_A).json() == {"removed": True}
    remaining = client.get("/feedback", headers=HEADERS_A).json()
    assert [item["key"] for item in remaining] == ["repo:acme/demo"]
    assert client.delete(f"/feedback/{feedback['id']}", headers=HEADERS_A).status_code == 404


def test_cors_headers_for_frontend_origin(api):
    client, _ = api
    preflight = client.options(
        "/scan",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-client-id,content-type"},
    )
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == "http://localhost:5173"


# ---------------------------------------------------------------------------
# In-app settings API
# ---------------------------------------------------------------------------


def test_get_settings_masks_secrets(tmp_path):
    settings = Settings(
        _env_file=None,
        github_token="ghp_supersecrettoken1234",
        llm_base_url="https://api.groq.com/openai/v1",
        llm_api_key="gsk_abcdefghijklmnop",
        llm_model="llama-3.3-70b-versatile",
        tavily_api_key="tvly-1234567890",
        supabase_url="https://proj.supabase.co",
        supabase_service_key="sb_secret_abcdefghijkl",
        settings_file=str(tmp_path / ".env"),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/settings")
        assert response.status_code == 200
        body = response.json()
        raw = response.text

    # Full secrets never appear in the response.
    for secret in ("ghp_supersecrettoken1234", "gsk_abcdefghijklmnop", "tvly-1234567890", "sb_secret_abcdefghijkl"):
        assert secret not in raw

    assert body["github_token"] == {"is_set": True, "last4": "1234"}
    assert body["llm_api_key"] == {"is_set": True, "last4": "mnop"}
    assert body["tavily_api_key"] == {"is_set": True, "last4": "7890"}
    assert body["supabase_service_role_key"] == {"is_set": True, "last4": "ijkl"}

    assert body["llm_base_url"] == "https://api.groq.com/openai/v1"
    assert body["llm_model"] == "llama-3.3-70b-versatile"
    assert body["supabase_url"] == "https://proj.supabase.co"
    assert body["github_configured"] is True
    assert body["supabase_configured"] is True
    assert body["web_search_configured"] is True
    assert body["env_file"] == str(tmp_path / ".env")


def test_get_settings_reports_unset_secrets(real_api):
    client, _app, _env_file = real_api
    response = client.get("/api/settings")
    assert response.status_code == 200
    body = response.json()
    assert body["github_token"] == {"is_set": False, "last4": None}
    assert body["llm_api_key"] == {"is_set": False, "last4": None}
    assert body["tavily_api_key"] == {"is_set": False, "last4": None}
    assert body["supabase_service_role_key"] == {"is_set": False, "last4": None}
    assert body["github_configured"] is False
    assert body["supabase_configured"] is False
    assert body["web_search_configured"] is False
    assert body["llm_base_url"] == "http://127.0.0.1:9/v1"
    assert body["llm_model"] == "initial-model"


def test_post_settings_updates_runtime_and_persists_to_env(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "# My hand-written comment must survive",
                "UNRELATED_SETTING=keep-me",
                "LLM_MODEL=old-model",
                "# LLM_BASE_URL=commented-out-value",
                "SUPABASE_SERVICE_KEY=legacy-supabase-key",
                "",
            ]
        ),
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        github_token="old-github-token-0000",
        llm_base_url="http://127.0.0.1:9/v1",
        llm_api_key="old-llm-key-0000",
        llm_model="old-model",
        tavily_api_key="",
        supabase_url="",
        supabase_service_key="legacy-supabase-key",
        cors_origins="http://localhost:5173",
        settings_file=str(env_file),
    )
    app = create_app(settings)
    with TestClient(app) as client:
        old_pipeline = app.state.pipeline
        old_llm = app.state.llm
        old_github = app.state.github
        old_storage = app.state.storage

        github_token = "ghp_new_super_secret_token_6789"
        llm_api_key = "gsk_new_secret_key_abcd"
        tavily_key = "tvly-new-secret-key-wxyz"
        supabase_key = "sb_secret_role_key_9876"
        response = client.post(
            "/api/settings",
            json={
                "github_token": github_token,
                "llm_base_url": "https://api.groq.com/openai/v1/",
                "llm_api_key": llm_api_key,
                "llm_model": "llama-3.3-70b-versatile",
                "tavily_api_key": tavily_key,
                "supabase_url": "https://proj.supabase.co/",
                "supabase_service_role_key": supabase_key,
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["github_token"] == {"is_set": True, "last4": "6789"}
        assert body["llm_api_key"] == {"is_set": True, "last4": "abcd"}
        assert body["tavily_api_key"] == {"is_set": True, "last4": "wxyz"}
        assert body["supabase_service_role_key"] == {"is_set": True, "last4": "9876"}
        assert body["llm_base_url"] == "https://api.groq.com/openai/v1"
        assert body["supabase_url"] == "https://proj.supabase.co"
        assert body["github_configured"] is True
        assert body["supabase_configured"] is True
        assert body["web_search_configured"] is True
        for secret in (github_token, llm_api_key, tavily_key, supabase_key):
            assert secret not in response.text

        # Runtime objects were refreshed in place without a server restart.
        assert app.state.settings.github_token == github_token
        assert app.state.pipeline is old_pipeline
        assert app.state.pipeline.settings is app.state.settings
        assert app.state.llm is not old_llm
        assert app.state.pipeline.llm is app.state.llm
        assert app.state.llm.base_url == "https://api.groq.com/openai/v1"
        assert app.state.llm.model == "llama-3.3-70b-versatile"
        assert app.state.llm._client.api_key == llm_api_key
        assert app.state.github is not old_github
        assert app.state.pipeline.github is app.state.github
        assert app.state.github._client.headers["Authorization"] == f"Bearer {github_token}"
        assert app.state.pipeline.web_provider is not None
        assert app.state.pipeline.web_provider.api_key == tavily_key
        assert app.state.storage is old_storage
        assert app.state.storage.backend_name == "supabase"
        assert app.state.storage.settings.supabase_service_key == supabase_key

        # /health and /api/settings reflect the new configuration immediately.
        health = client.get("/health").json()
        assert health == {
            "status": "ok",
            "github_configured": True,
            "supabase_configured": True,
            "web_search_configured": True,
        }
        raw = client.get("/api/settings").text
        for secret in (github_token, llm_api_key, tavily_key, supabase_key):
            assert secret not in raw

    # .env was updated in place: comments, unrelated lines, and the legacy
    # Supabase key name are handled, and secrets were persisted atomically.
    text = env_file.read_text(encoding="utf-8")
    assert "# My hand-written comment must survive" in text
    assert "UNRELATED_SETTING=keep-me" in text
    assert "# LLM_BASE_URL=commented-out-value" in text
    assert f"GITHUB_TOKEN={github_token}" in text
    assert f"LLM_API_KEY={llm_api_key}" in text
    assert "LLM_BASE_URL=https://api.groq.com/openai/v1\n" in text
    assert "LLM_MODEL=llama-3.3-70b-versatile" in text
    assert f"TAVILY_API_KEY={tavily_key}" in text
    assert "SUPABASE_URL=https://proj.supabase.co" in text
    assert f"SUPABASE_SERVICE_KEY={supabase_key}" in text
    assert text.count("SUPABASE_SERVICE_KEY=") == 1
    assert "SUPABASE_SERVICE_ROLE_KEY=" not in text

    reloaded = Settings(_env_file=env_file)
    assert reloaded.github_token == github_token
    assert reloaded.llm_base_url == "https://api.groq.com/openai/v1"
    assert reloaded.llm_api_key == llm_api_key
    assert reloaded.llm_model == "llama-3.3-70b-versatile"
    assert reloaded.tavily_api_key == tavily_key
    assert reloaded.supabase_url == "https://proj.supabase.co"
    assert reloaded.supabase_service_key == supabase_key


def test_post_settings_preserves_omitted_fields_and_can_clear_secret(real_api):
    client, app, env_file = real_api
    github_token = "ghp_create_new_token_2468"
    llm_api_key = "gsk_create_new_key_1357"
    created = client.post(
        "/api/settings",
        json={
            "github_token": github_token,
            "llm_api_key": llm_api_key,
            "llm_base_url": "http://localhost:11434/v1/",
            "llm_model": "qwen2.5:7b",
        },
    )
    assert created.status_code == 200
    assert env_file.exists()
    assert f"GITHUB_TOKEN={github_token}" in env_file.read_text(encoding="utf-8")
    assert "GITHUB_TOKEN=" in env_file.read_text(encoding="utf-8")

    # Omitting secrets (or sending null) keeps them untouched.
    changed = client.post("/api/settings", json={"llm_model": "qwen2.5-coder:7b", "github_token": None})
    assert changed.status_code == 200
    assert changed.json()["github_token"] == {"is_set": True, "last4": "2468"}
    assert changed.json()["llm_api_key"] == {"is_set": True, "last4": "1357"}
    assert changed.json()["llm_model"] == "qwen2.5-coder:7b"
    assert app.state.github._client.headers["Authorization"] == f"Bearer {github_token}"
    assert app.state.llm._client.api_key == llm_api_key

    # An explicit empty string clears a secret from runtime and from .env.
    cleared = client.post("/api/settings", json={"github_token": ""})
    assert cleared.status_code == 200
    assert cleared.json()["github_token"] == {"is_set": False, "last4": None}
    assert cleared.json()["llm_api_key"] == {"is_set": True, "last4": "1357"}
    assert app.state.settings.github_token == ""
    assert "Authorization" not in app.state.github._client.headers
    assert "GITHUB_TOKEN=\n" in env_file.read_text(encoding="utf-8")
    assert "Authorization" not in app.state.pipeline.github._client.headers
    assert Settings(_env_file=env_file, settings_file=str(env_file)).github_token == ""


def test_post_settings_with_nothing_to_change_is_a_noop(real_api):
    client, app, env_file = real_api
    before = app.state.settings
    response = client.post("/api/settings", json={})
    assert response.status_code == 200
    assert response.json()["llm_model"] == "initial-model"
    assert app.state.settings is before
    assert not env_file.exists()


def test_post_settings_validation_errors_leave_runtime_untouched(real_api):
    client, app, env_file = real_api
    before = app.state.settings
    before_llm = app.state.llm

    cases = [
        ({"llm_base_url": "ftp://example.com/v1"}, "LLM_BASE_URL"),
        ({"llm_base_url": ""}, "LLM_BASE_URL"),
        ({"llm_base_url": "not a url"}, "LLM_BASE_URL"),
        ({"llm_base_url": "http://localhost:abc/v1"}, "LLM_BASE_URL"),
        ({"llm_model": "   "}, "LLM_MODEL"),
        ({"github_token": "ghp_has space"}, "GITHUB_TOKEN"),
        ({"github_token": "ghp_line\nbreak"}, "GITHUB_TOKEN"),
        ({"llm_api_key": "gsk_bad key"}, "LLM_API_KEY"),
        ({"tavily_api_key": "tvly two"}, "TAVILY_API_KEY"),
        ({"supabase_url": "not-a-url"}, "SUPABASE_URL"),
        ({"supabase_service_role_key": "sb bad"}, "SUPABASE_SERVICE_ROLE_KEY"),
    ]
    for payload, expected in cases:
        response = client.post("/api/settings", json=payload)
        assert response.status_code == 400, payload
        assert expected in response.json()["detail"]
        assert isinstance(response.json()["detail"], str)

    # Nothing was applied and nothing was written to .env.
    assert app.state.settings is before
    assert app.state.llm is before_llm
    assert not env_file.exists()
    assert client.get("/api/settings").json()["llm_model"] == "initial-model"


def test_post_settings_persistence_failure_does_not_apply_runtime(real_api):
    client, app, _env_file = real_api
    app.state.settings = app.state.settings.model_copy(update={"settings_file": str(_env_file.parent)})
    app.state.pipeline.settings = app.state.settings
    before = app.state.settings
    before_llm = app.state.llm

    response = client.post("/api/settings", json={"llm_model": "should-not-apply"})
    assert response.status_code == 500
    assert "Could not save settings to .env" in response.json()["detail"]
    assert app.state.settings is before
    assert app.state.settings.llm_model == "initial-model"
    assert app.state.llm is before_llm


def test_llm_test_endpoint_uses_draft_values(real_api, monkeypatch):
    client, app, env_file = real_api
    seen: list[dict] = []

    async def fake_status(self, *, probe_json=False):
        seen.append(
            {
                "base_url": self.base_url,
                "model": self.model,
                "api_key": self.settings.llm_api_key,
                "probe_json": probe_json,
            }
        )
        return LLMStatus(
            reachable=True,
            base_url=self.base_url,
            model=self.model,
            latency_ms=7,
            json_mode=True if probe_json else None,
        )

    monkeypatch.setattr("backend.main.LLMClient.status", fake_status)

    saved = client.post("/api/settings", json={"llm_api_key": "gsk_saved_key_123456"})
    assert saved.status_code == 200
    env_text_before = env_file.read_text(encoding="utf-8")

    # Draft URL/model override the saved values; the saved API key is reused
    # when the key field is omitted, and the draft is not persisted.
    response = client.post(
        "/llm/test",
        json={"llm_base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "llm_model": "gemini-2.0-flash"},
    )
    assert response.status_code == 200
    assert response.json()["reachable"] is True
    assert response.json()["json_mode"] is True
    assert response.json()["latency_ms"] == 7
    assert seen[-1] == {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.0-flash",
        "api_key": "gsk_saved_key_123456",
        "probe_json": True,
    }
    assert env_file.read_text(encoding="utf-8") == env_text_before
    assert app.state.settings.llm_model == "initial-model"

    # A draft key overrides the saved one, and an empty key tests unauthenticated.
    client.post("/llm/test", json={"llm_api_key": "gsk_draft_key_654321"})
    assert seen[-1]["api_key"] == "gsk_draft_key_654321"
    client.post("/llm/test", json={"llm_api_key": ""})
    assert seen[-1]["api_key"] == ""

    bad = client.post("/llm/test", json={"llm_base_url": "not-a-url"})
    assert bad.status_code == 400
    assert "LLM_BASE_URL" in bad.json()["detail"]


def test_settings_persistence_mode_reports_local_hosted_and_unwritable(tmp_path, monkeypatch):
    from backend.settings_store import settings_persistence_mode

    for marker in ("RENDER", "FLY_APP_NAME", "DYNO", "K_SERVICE", "RAILWAY_ENVIRONMENT", "VERCEL"):
        monkeypatch.delenv(marker, raising=False)
    env_path = tmp_path / ".env"
    local = Settings(_env_file=None, settings_file=str(env_path))
    assert settings_persistence_mode(local) == "local_file"

    monkeypatch.setenv("RENDER", "true")
    assert settings_persistence_mode(local) == "hosted"
    monkeypatch.delenv("RENDER")

    readonly_dir = tmp_path / "ro"
    readonly_dir.mkdir()
    readonly_dir.chmod(0o500)
    try:
        if os.access(readonly_dir, os.W_OK):  # running as root ignores directory modes
            return
        unwritable = Settings(_env_file=None, settings_file=str(readonly_dir / ".env"))
        assert settings_persistence_mode(unwritable) == "unwritable"
    finally:
        readonly_dir.chmod(0o700)


def test_settings_view_exposes_persistence_mode(tmp_path, monkeypatch):
    from backend.settings_store import build_settings_view

    for marker in ("RENDER", "FLY_APP_NAME", "DYNO", "K_SERVICE", "RAILWAY_ENVIRONMENT", "VERCEL"):
        monkeypatch.delenv(marker, raising=False)
    view = build_settings_view(Settings(_env_file=None, settings_file=str(tmp_path / ".env")))
    assert view.persistence == "local_file"
