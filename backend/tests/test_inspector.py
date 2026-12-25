"""Tests for the Repository Inspector (deterministic and AI-powered modes)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.db import Storage
from backend.github_client import RepoDocs
from backend.inspector import (
    INSPECTOR_CONTEXT_LIMIT_WARNING,
    INSPECTOR_OFFLINE_WARNING,
    INSPECTOR_TRUNCATED_WARNING,
    inspect_repository,
)
from backend.llm_client import LLMClient, is_context_length_error, is_truncated_output_error
from backend.main import create_app
from backend.prompts import (
    INSPECTOR_MAX_PROMPT_CHARS,
    INSPECTOR_PROMPT_ISSUE_BODY_CHARS,
    build_inspector_messages,
)
from backend.schemas import (
    ClosedPR,
    InspectorAIResult,
    InspectorIssueAnalysis,
    InspectorOpportunity,
    IssueCandidate,
    RepoMeta,
    RepoSignals,
)

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def make_repo(full_name: str = "acme/tool", **overrides) -> RepoMeta:
    data = dict(
        full_name=full_name,
        html_url=f"https://github.com/{full_name}",
        description="Small CLI tool with a real test suite",
        stars=420,
        forks=35,
        open_issues=12,
        language="Python",
        topics=["cli", "testing"],
        pushed_at=NOW - timedelta(days=1),
        license="MIT",
        default_branch="main",
    )
    data.update(overrides)
    return RepoMeta(**data)


def make_issue(number: int, title: str, **overrides) -> IssueCandidate:
    data = dict(
        repo_full_name="acme/tool",
        number=number,
        title=title,
        url=f"https://github.com/acme/tool/issues/{number}",
        labels=["help wanted"],
        body="Clear task description with enough detail.",
        state="open",
        author="someone",
        assignees=[],
        comments_count=0,
        created_at=NOW - timedelta(days=20),
        updated_at=NOW - timedelta(days=1),
    )
    data.update(overrides)
    return IssueCandidate(**data)


class FakeInspectorGitHub:
    def __init__(self):
        self.repos: dict[str, RepoMeta] = {}
        self.trees: dict[str, list[str]] = {}
        self.docs: dict[str, object] = {}
        self.files: dict[tuple[str, str], str] = {}
        self.languages: dict[str, dict[str, int]] = {}
        self.open_issues: dict[str, list[object]] = {}
        self.open_prs: dict[str, int] = {}
        self.closed_pulls: dict[str, list[ClosedPR]] = {}
        self.commits: dict[str, int] = {}
        self.ci_runs: dict[str, list[dict]] = {}
        self.repo_calls: list[str] = []

    async def get_repo(self, full_name):
        self.repo_calls.append(full_name)
        return self.repos.get(full_name)

    async def get_repo_tree(self, full_name, branch, max_entries=120):
        return list(self.trees.get(full_name, []))[:max_entries]

    async def get_repo_docs(self, full_name):
        return self.docs.get(full_name)

    async def get_file_text(self, full_name, path):
        return self.files.get((full_name, path))

    async def count_open_pulls(self, full_name, cap=100):
        return min(self.open_prs.get(full_name, 0), cap)

    async def get_recent_closed_pulls(self, full_name, limit=10):
        return list(self.closed_pulls.get(full_name, []))[:limit]

    async def count_recent_commits(self, full_name, since, cap=100):
        return min(self.commits.get(full_name, 0), cap)

    async def get_languages(self, full_name):
        return dict(self.languages.get(full_name, {}))

    async def get_ci_runs(self, full_name, limit=5):
        return list(self.ci_runs.get(full_name, []))[:limit]

    async def get_open_issues(self, full_name, limit=30):
        return list(self.open_issues.get(full_name, []))[:limit]


def build_github() -> FakeInspectorGitHub:
    gh = FakeInspectorGitHub()
    repo = make_repo()
    gh.repos["acme/tool"] = repo
    gh.trees["acme/tool"] = [
        "README.md",
        "CONTRIBUTING.md" if False else "package.json",
        "src/app.py",
        "tests/test_app.py",
    ]
    body_issue = (
        "Steps to reproduce:\n1. Send a request that returns HTTP 429.\n"
        "Expected: retry with backoff.\nActual: raises immediately.\n```\nTraceback: RateLimitError\n```"
    )
    from backend.github_client import RepoDocs

    gh.docs["acme/tool"] = RepoDocs(
        contributing_path=None,
        readme_text="# Tool\n\nInstall with pip and run pytest to test changes.",
    )
    gh.files[("acme/tool", "package.json")] = (
        '{"name":"tool","version":"1.0.0","scripts":{"test":"pytest"},'
        '"devDependencies":{"typescript":"^5.0.0"}}\n'
    )
    gh.languages["acme/tool"] = {"Python": 900, "Shell": 100}
    gh.open_prs["acme/tool"] = 3
    gh.commits["acme/tool"] = 22
    gh.closed_pulls["acme/tool"] = [
        ClosedPR(
            number=i,
            created_at=NOW - timedelta(days=20),
            closed_at=NOW - timedelta(days=19, hours=20),
            merged_at=NOW - timedelta(days=19, hours=20),
            author=f"outside{i}",
            author_association="CONTRIBUTOR",
        )
        for i in range(1, 6)
    ]
    gh.open_issues["acme/tool"] = [
        make_issue(
            1,
            "Fix HTTP 429 retry with backoff",
            labels=["help wanted", "bug"],
            body=body_issue,
        ),
        # Pull requests are returned by the issues endpoint too; must be skipped.
        {"number": 99, "title": "A PR", "pull_request": {"url": "x"}},
        make_issue(
            2,
            "Windows installer crashes with .exe",
            labels=["bug"],
            body="crash",
            assignees=["alice"],
            updated_at=NOW - timedelta(days=2),
        ),
        make_issue(
            3,
            "Add CSV export option",
            labels=["enhancement"],
            body="Please add CSV export to the CLI.",
            updated_at=NOW - timedelta(days=3),
        ),
    ]
    return gh


class OfflineInspectorLLM:
    def __init__(self):
        self.calls = 0

    async def inspect_repo(self, repo, issues, **kwargs):
        self.calls += 1
        raise ConnectionError("connection refused")


class MockInspectorLLM:
    def __init__(self, *, include_ai_ideas_seen=None):
        self.calls = 0
        self.kwargs = None
        self.include_ai_ideas_seen = include_ai_ideas_seen

    async def inspect_repo(self, repo, issues, **kwargs):
        self.calls += 1
        self.kwargs = kwargs
        return InspectorAIResult(
            issues=[
                InspectorIssueAnalysis(
                    number=1,
                    fit_score=94,
                    summary="AI says this is a high-impact retry fix.",
                    testability="high",
                    testability_reason="Can be covered by a unit test on the retry helper.",
                    estimated_effort="<1h",
                    red_flags=["AI red flag"],
                    steps_markdown="1. Open src/app.py\n2. Add retry logic\n3. Add a regression test",
                    files_to_read=["src/app.py", "does/not/exist.py"],
                )
            ],
            opportunities=[
                InspectorOpportunity(
                    title="Add a retry unit test",
                    category="tests",
                    evidence="src/app.py has no corresponding retry test in tests/.",
                    evidence_path="src/app.py",
                    effort="<1h",
                    why_mergeable="Test-only change.",
                    proposed_pr_steps=["Add test", "Run pytest"],
                ),
                InspectorOpportunity(
                    title="Add CI workflow",
                    category="ci",
                    evidence="No workflow exists in the tree.",
                    effort="1-3h",
                    why_mergeable="CI-only change.",
                    proposed_pr_steps=["Create workflow", "Open PR"],
                ),
                InspectorOpportunity(
                    title="Add CONTRIBUTING guide",
                    category="docs",
                    evidence="No CONTRIBUTING.md exists.",
                    effort="<1h",
                    why_mergeable="Docs-only change.",
                    proposed_pr_steps=["Write guide", "Open PR"],
                ),
            ],
        )


def make_settings(tmp_path, **overrides) -> Settings:
    data = dict(
        github_token="",
        supabase_url="",
        supabase_service_key="",
        cors_origins="http://localhost:5173",
        settings_file=str(tmp_path / ".env"),
        llm_timeout_seconds=1.0,
        retry_max_attempts=1,
    )
    data.update(overrides)
    return Settings(_env_file=None, **data)


class InspectorPipelineStub:
    def __init__(self, settings, storage, github, llm):
        self.settings = settings
        self.storage = storage
        self.github = github
        self.llm = llm
        self.web_provider = None


def test_parse_pull_request_items_are_skipped_by_inspector_context():
    # Sanity check on the fake's PR filtering path via the service.
    async def run():
        gh = build_github()
        settings = make_settings(__import__("pathlib").Path("."))
        result = await inspect_repository(
            "acme/tool",
            github=gh,
            llm=OfflineInspectorLLM(),
            settings=settings,
            max_issues=8,
            now=NOW,
        )
        assert all(item.issue.number != 99 for item in result.issues)

    asyncio.run(run())


@pytest.mark.asyncio
async def test_inspector_deterministic_offline_returns_health_issues_and_opportunities(tmp_path):
    gh = build_github()
    settings = make_settings(tmp_path)
    result = await inspect_repository(
        "acme/tool",
        github=gh,
        llm=OfflineInspectorLLM(),
        settings=settings,
        max_issues=8,
        feedback_items=[],
        now=NOW,
    )

    assert result.mode == "deterministic"
    assert result.repo.full_name == "acme/tool"
    assert result.languages == {"Python": 900, "Shell": 100}
    assert "Python" in result.stack
    assert result.open_prs == 3
    assert result.commits_last_30d == 22
    assert result.merged_prs_sampled == 5
    assert result.outside_merged_prs == 5
    assert result.maintainer_speed == "fast"
    assert result.ci_status == "none"
    assert result.ci_workflows == []
    assert result.has_tests is True
    assert result.has_contributing is False
    assert "README.md" in result.top_level_tree
    assert "src" in result.top_level_tree
    assert result.hidden_by_feedback == 0
    assert result.warnings and any(INSPECTOR_OFFLINE_WARNING in w for w in result.warnings)

    by_number = {item.issue.number: item for item in result.issues}
    assert set(by_number) == {1, 2, 3}
    bug = by_number[1]
    assert bug.fit_score > 0
    assert bug.testability == "high"
    assert bug.game_plan and bug.game_plan.steps_markdown
    assert bug.game_plan.files_to_read
    assigned = by_number[2]
    assert any("assigned" in flag.lower() for flag in assigned.red_flags)
    assert any("reproduction" in flag.lower() for flag in assigned.red_flags)
    assert any("platform" in flag.lower() for flag in assigned.red_flags)
    assert assigned.testability in ("low", "medium")
    assert assigned.fit_score < bug.fit_score

    assert 3 <= len(result.opportunities) <= 6
    for opp in result.opportunities:
        assert opp.title.strip()
        assert opp.evidence.strip()
        assert opp.why_mergeable.strip()
        assert opp.proposed_pr_steps
        assert opp.category in {"ci", "tests", "docs", "code", "dx"}
        assert opp.effort in {"<1h", "1-3h", "3-8h", ">1 day"}
        if opp.evidence_path is not None:
            assert opp.evidence_path in gh.trees["acme/tool"]
    categories = {opp.category for opp in result.opportunities}
    assert "ci" in categories
    assert "docs" in categories


@pytest.mark.asyncio
async def test_inspector_merges_mocked_ai_issue_analysis_and_ideas(tmp_path):
    gh = build_github()
    settings = make_settings(tmp_path)
    llm = MockInspectorLLM()
    result = await inspect_repository(
        "https://github.com/acme/tool",
        github=gh,
        llm=llm,
        settings=settings,
        max_issues=5,
        include_ai_ideas=True,
        now=NOW,
    )
    assert len(gh.repo_calls) == 1 and gh.repo_calls[0] == "acme/tool"
    assert llm.calls == 1
    assert result.mode == "ai"
    assert result.mode_reason is None
    issue = next(item for item in result.issues if item.issue.number == 1)
    assert issue.fit_score == 94
    assert issue.deterministic is False
    assert issue.summary.startswith("AI says")
    assert issue.testability == "high"
    assert issue.testability_reason.startswith("Can be covered")
    assert issue.game_plan is not None
    assert issue.game_plan.steps_markdown.startswith("1. Open src/app.py")
    # AI-invented files are filtered against the real tree.
    assert issue.game_plan.files_to_read == ["src/app.py"]
    assert any("AI red flag" in flag for flag in issue.red_flags)
    titles = [opp.title for opp in result.opportunities]
    assert titles == ["Add a retry unit test", "Add CI workflow", "Add CONTRIBUTING guide"]


@pytest.mark.asyncio
async def test_inspector_respects_include_ai_ideas_false_and_feedback_hiding(tmp_path):
    from backend.schemas import IssueFeedback

    gh = build_github()
    settings = make_settings(tmp_path)
    feedback = [
        IssueFeedback(
            id="fb1",
            target_type="issue",
            state="done",
            key="acme/tool#1",
            repo_full_name="acme/tool",
            issue_number=1,
            issue_url="https://github.com/acme/tool/issues/1",
            title="Fix HTTP 429 retry with backoff",
        )
    ]
    result = await inspect_repository(
        "acme/tool",
        github=gh,
        llm=MockInspectorLLM(),
        settings=settings,
        max_issues=8,
        include_ai_ideas=False,
        feedback_items=feedback,
        now=NOW,
    )
    assert result.mode == "ai"
    assert result.hidden_by_feedback == 1
    assert all(item.issue.number != 1 for item in result.issues)
    assert result.opportunities == []


def test_inspector_endpoint_client_isolation_and_errors(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings)
    gh = build_github()
    pipeline = InspectorPipelineStub(settings, storage, gh, MockInspectorLLM())
    app = create_app(settings, pipeline=pipeline)
    headers_a = {"X-Client-Id": "client-a"}
    headers_b = {"X-Client-Id": "client-b"}

    with TestClient(app) as client:
        # Client A marks issue #1 done (stored feedback is isolated per client).
        feedback_payload = {
            "state": "done",
            "target_type": "issue",
            "issue": {
                "issue": {
                    "repo_full_name": "acme/tool",
                    "number": 1,
                    "title": "Fix HTTP 429 retry with backoff",
                    "url": "https://github.com/acme/tool/issues/1",
                },
                "repo": make_repo().model_dump(mode="json"),
                "fit_score": 80,
                "summary": "Good issue",
            },
        }
        response = client.post("/feedback", json=feedback_payload, headers=headers_a)
        assert response.status_code == 201, response.text

        res_a = client.post("/repos/inspect", json={"repo": "https://github.com/acme/tool", "max_issues": 5}, headers=headers_a)
        assert res_a.status_code == 200, res_a.text
        data_a = res_a.json()
        assert data_a["mode"] == "ai"
        assert data_a["hidden_by_feedback"] == 1
        assert {item["issue"]["number"] for item in data_a["issues"]} == {2, 3}

        res_b = client.post("/repos/inspect", json={"repo": "acme/tool", "max_issues": 5}, headers=headers_b)
        assert res_b.status_code == 200, res_b.text
        data_b = res_b.json()
        assert data_b["hidden_by_feedback"] == 0
        assert 1 in [item["issue"]["number"] for item in data_b["issues"]]

        # Invalid repository reference is a request validation error.
        bad = client.post("/repos/inspect", json={"repo": "not a repo"}, headers=headers_a)
        assert bad.status_code == 422
        invalid_max = client.post("/repos/inspect", json={"repo": "acme/tool", "max_issues": 999}, headers=headers_a)
        assert invalid_max.status_code == 422

        # Unknown repository returns 404.
        missing = client.post("/repos/inspect", json={"repo": "acme/missing"}, headers=headers_a)
        assert missing.status_code == 404

    asyncio.run(storage.aclose())


def test_inspector_endpoint_works_with_offline_llm(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings)
    gh = build_github()
    pipeline = InspectorPipelineStub(settings, storage, gh, OfflineInspectorLLM())
    app = create_app(settings, pipeline=pipeline)
    with TestClient(app) as client:
        response = client.post(
            "/repos/inspect",
            json={"repo": "acme/tool", "max_issues": 6, "include_ai_ideas": True},
            headers={"X-Client-Id": "offline-client"},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["mode"] == "deterministic"
        assert data["mode_reason"]
        assert data["issues"]
        assert 3 <= len(data["opportunities"]) <= 6
        assert any("deterministic" in warning.lower() for warning in data["warnings"])
        assert data["repo"]["full_name"] == "acme/tool"
    asyncio.run(storage.aclose())


# ---------------------------------------------------------------------------
# Prompt budget + context-length fallback
# ---------------------------------------------------------------------------


def _large_inspector_inputs():
    repo = make_repo(description="Large synthetic repo " + "D" * 4000, topics=["cli"] * 50)
    signals = RepoSignals(
        open_prs=4,
        closed_prs_sampled=10,
        merged_prs_sampled=8,
        outside_merged_prs=6,
        median_merge_hours=12.0,
        maintainer_speed="fast",
        first_time_friendliness=0.8,
        commits_last_30d=30,
        has_contributing=True,
        has_ci=True,
        has_tests=True,
    )
    issues = [
        make_issue(
            number,
            f"Fix parser edge case {number} " + "T" * 500,
            body="BODY-CONTENT " * 1000,
            labels=["good first issue", "bug"] + [f"label-{j}" for j in range(20)],
            assignees=["a-very-long-assignee-name"] * 5,
        )
        for number in range(1, 7)
    ]
    opportunities = [
        InspectorOpportunity(
            title=f"Opportunity {i} " + "O" * 200,
            category="tests",
            evidence="EVIDENCE-CONTENT " * 100,
            evidence_path="src/app.py",
            effort="<1h",
            why_mergeable="Small change.",
            proposed_pr_steps=["Step"],
        )
        for i in range(1, 7)
    ]
    return dict(
        repo=repo,
        languages={"Python": 900, "Shell": 100, "JavaScript": 50},
        stack=["Python", "Shell", "cli", "testing"],
        signals=signals,
        ci_status="configured",
        ci_workflows=[".github/workflows/ci.yml", ".github/workflows/release.yml"],
        has_contributing=True,
        contributing_path="CONTRIBUTING.md",
        has_tests=True,
        top_level_tree=[f"top_{i:03d}" for i in range(200)],
        tree=[f"src/module_{i:04d}/file_{i}.py" for i in range(500)],
        docs_snippets={
            "README": "README-CONTENT " * 5000,
            "CONTRIBUTING.md": "CONTRIBUTING-CONTENT " * 5000,
        },
        manifests={
            "package.json": "PKG-CONTENT " * 5000,
            "pyproject.toml": "PYPROJECT-CONTENT " * 5000,
        },
        issues=issues,
        deterministic_opportunities=opportunities,
        include_ai_ideas=True,
        max_issues=6,
        workflows={
            ".github/workflows/ci.yml": "WORKFLOW-CONTENT " * 5000,
            ".github/workflows/release.yml": "RELEASE-WORKFLOW-CONTENT " * 5000,
        },
    )


def _prompt_size(messages: list[dict[str, str]]) -> int:
    return sum(len(message["content"]) for message in messages)


def test_inspector_prompt_truncates_large_synthetic_context_within_budget():
    kwargs = _large_inspector_inputs()

    messages = build_inspector_messages(max_chars=INSPECTOR_MAX_PROMPT_CHARS, **kwargs)
    assert _prompt_size(messages) <= INSPECTOR_MAX_PROMPT_CHARS
    user = messages[1]["content"]
    assert "REPOSITORY: acme/tool" in user

    # Per-field caps: no giant single field survives in the prompt.
    assert user.count("README-CONTENT") <= 100
    assert user.count("CONTRIBUTING-CONTENT") <= 50
    assert user.count("PKG-CONTENT") <= 100
    assert user.count("PYPROJECT-CONTENT") <= 100
    assert user.count("WORKFLOW-CONTENT") <= 100
    assert user.count("RELEASE-WORKFLOW-CONTENT") <= 80
    assert 0 < user.count("src/module_") <= 110
    assert "src/module_0499" not in user
    assert 0 < user.count("top_") <= 30
    assert "Comments:" not in user
    body_lines = [
        line for line in user.splitlines() if line.strip().startswith("Body:")
    ]
    assert body_lines
    for line in body_lines:
        assert len(line.split("Body:", 1)[1].strip()) <= INSPECTOR_PROMPT_ISSUE_BODY_CHARS

    # Smaller budgets progressively shed lower-priority context and still fit.
    small = build_inspector_messages(max_chars=5000, **kwargs)
    assert _prompt_size(small) <= 5000
    assert "REPOSITORY: acme/tool" in small[1]["content"]
    tiny = build_inspector_messages(max_chars=3600, **kwargs)
    assert _prompt_size(tiny) <= 3600


def test_inspector_max_prompt_chars_default_and_env_override(monkeypatch):
    monkeypatch.delenv("INSPECTOR_MAX_PROMPT_CHARS", raising=False)
    assert INSPECTOR_MAX_PROMPT_CHARS == 28000
    assert Settings(_env_file=None).inspector_max_prompt_chars == 28000
    monkeypatch.setenv("INSPECTOR_MAX_PROMPT_CHARS", "16384")
    assert Settings(_env_file=None).inspector_max_prompt_chars == 16384


@pytest.mark.asyncio
async def test_inspector_llm_client_enforces_configured_prompt_budget(tmp_path):
    gh = build_github()
    gh.docs["acme/tool"] = RepoDocs(
        contributing_path="CONTRIBUTING.md",
        readme_text="README-HUGE " * 5000,
    )
    gh.trees["acme/tool"] = [
        ".github/workflows/ci.yml",
        ".github/workflows/release.yml",
        "README.md",
        "CONTRIBUTING.md",
        "package.json",
        "pyproject.toml",
        "src/app.py",
        "tests/test_app.py",
    ] + [f"src/mod_{i:03d}/file_{i}.py" for i in range(300)]
    gh.files[("acme/tool", "CONTRIBUTING.md")] = "CONTRIB-HUGE " * 5000
    gh.files[("acme/tool", "package.json")] = (
        '{"name":"tool","scripts":{"test":"pytest"},"description":"' + "P" * 30000 + '"}'
    )
    gh.files[("acme/tool", "pyproject.toml")] = '[project]\nname="tool"\n' + "Q" * 30000
    gh.files[("acme/tool", ".github/workflows/ci.yml")] = "CI-WORKFLOW " * 5000
    gh.files[("acme/tool", ".github/workflows/release.yml")] = "RELEASE-WORKFLOW " * 5000
    gh.open_issues["acme/tool"] = [
        make_issue(
            number,
            f"Fix issue {number} " + "T" * 400,
            body="ISSUE-BODY-CONTENT " * 1000,
        )
        for number in range(1, 21)
    ]

    settings = make_settings(tmp_path, inspector_max_prompt_chars=9000)
    client = LLMClient(settings, client=object())
    captured: list[list[dict[str, str]]] = []

    async def fake_structured(messages, model_cls, schema_hint, **kwargs):
        captured.append(messages)
        return InspectorAIResult(issues=[], opportunities=[])

    client._structured = fake_structured  # type: ignore[method-assign]
    result = await inspect_repository(
        "acme/tool",
        github=gh,
        llm=client,
        settings=settings,
        max_issues=12,
        now=NOW,
    )

    assert len(captured) == 1
    prompt = captured[0]
    assert _prompt_size(prompt) <= 9000
    user = prompt[1]["content"]
    assert "REPOSITORY: acme/tool" in user
    assert "ISSUE-BODY-CONTENT" * 20 not in user
    for line in user.splitlines():
        if line.strip().startswith("Body:"):
            assert len(line.split("Body:", 1)[1].strip()) <= INSPECTOR_PROMPT_ISSUE_BODY_CHARS
    # Deterministic fallback tracks still populate the result around AI analysis.
    assert result.issues and 3 <= len(result.opportunities) <= 6


class BadRequestError(Exception):
    """Stand-in for openai.BadRequestError (400 from the model endpoint)."""

    status_code = 400


def _context_limit_error() -> BadRequestError:
    return BadRequestError(
        "Error code: 400 - {'error': {'message': \"This model's maximum context "
        "length is 8192 tokens. However, you requested 8500 tokens (3000 in the "
        "messages, 5500 in the completion).\", 'type': 'invalid_request_error'}}"
    )


class _FailingCompletions:
    def __init__(self, exc: Exception):
        self.exc = exc
        self.calls = 0

    async def create(self, **kwargs):
        self.calls += 1
        raise self.exc


class _FailingChat:
    def __init__(self, exc: Exception):
        self.completions = _FailingCompletions(exc)


class FailingOpenAIClient:
    def __init__(self, exc: Exception):
        self.chat = _FailingChat(exc)


@pytest.mark.asyncio
async def test_inspector_context_length_bad_request_falls_back_deterministically(tmp_path):
    exc = _context_limit_error()
    assert is_context_length_error(exc)
    assert is_context_length_error(
        RuntimeError(f"LLM request failed: BadRequestError: {exc}")
    )

    gh = build_github()
    settings = make_settings(tmp_path)
    openai_client = FailingOpenAIClient(exc)
    client = LLMClient(settings, client=openai_client)  # type: ignore[arg-type]
    result = await inspect_repository(
        "acme/tool",
        github=gh,
        llm=client,
        settings=settings,
        max_issues=8,
        now=NOW,
    )

    assert openai_client.chat.completions.calls == 1  # no retry / no JSON-mode retry
    assert result.mode == "deterministic"
    assert result.mode_reason and "context window" in result.mode_reason.lower()
    assert result.warnings == [INSPECTOR_CONTEXT_LIMIT_WARNING]
    assert result.issues and all(item.deterministic for item in result.issues)
    assert 3 <= len(result.opportunities) <= 6
    assert any(trace.status == "error" for trace in result.trace)


def test_inspector_endpoint_handles_context_length_bad_request(tmp_path):
    settings = make_settings(tmp_path)
    storage = Storage(settings)
    gh = build_github()
    client = LLMClient(
        settings, client=FailingOpenAIClient(_context_limit_error())  # type: ignore[arg-type]
    )
    pipeline = InspectorPipelineStub(settings, storage, gh, client)
    app = create_app(settings, pipeline=pipeline)
    with TestClient(app) as http:
        response = http.post(
            "/repos/inspect",
            json={"repo": "acme/tool", "max_issues": 6},
            headers={"X-Client-Id": "context-limit-client"},
        )
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["mode"] == "deterministic"
        assert INSPECTOR_CONTEXT_LIMIT_WARNING in data["warnings"]
        assert data["mode_reason"] and "context window" in data["mode_reason"].lower()
        assert data["issues"] and 3 <= len(data["opportunities"]) <= 6
    asyncio.run(storage.aclose())


# ---------------------------------------------------------------------------
# Malformed / truncated inspector JSON resilience
# ---------------------------------------------------------------------------


def _inspector_ai_payload() -> dict:
    return {
        "issues": [
            {
                "number": 1,
                "fit_score": 88,
                "summary": 'Fix the "retry" logic with backoff.',
                "testability": "high",
                "testability_reason": "Covered by a retry unit test.",
                "estimated_effort": "<1h",
                "red_flags": [],
                "steps_markdown": "1. Open src/app.py\n2. Add backoff\n3. Run pytest",
                "files_to_read": ["src/app.py"],
            }
        ],
        "opportunities": [
            {
                "title": "Add retry unit test",
                "category": "tests",
                "evidence": "tests/test_app.py lacks HTTP 429 retry coverage.",
                "evidence_path": "src/app.py",
                "effort": "<1h",
                "why_mergeable": "Small focused test-only PR.",
                "proposed_pr_steps": ["Add retry test", "Run pytest"],
            },
            {
                "title": "Add CI workflow",
                "category": "ci",
                "evidence": "No workflow exists for pytest in the tree.",
                "evidence_path": "package.json",
                "effort": "1-3h",
                "why_mergeable": "CI-only change with clear value.",
                "proposed_pr_steps": ["Add workflow", "Open PR"],
            },
            {
                "title": "Document retry behavior",
                "category": "docs",
                "evidence": "README does not mention retry behavior.",
                "evidence_path": "README.md",
                "effort": "<1h",
                "why_mergeable": "Tiny docs addition.",
                "proposed_pr_steps": ["Add note", "Open PR"],
            },
        ],
    }


class _QueuedCompletions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self.responses:
            raise AssertionError("QueuedOpenAI received an unexpected extra call")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            content, finish_reason = item
        else:
            content, finish_reason = item, "stop"
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=content),
                    finish_reason=finish_reason,
                )
            ],
            usage={"prompt_tokens": 1200, "completion_tokens": 400, "total_tokens": 1600},
        )


class QueuedOpenAI:
    def __init__(self, responses):
        self.completions = _QueuedCompletions(responses)
        self.chat = SimpleNamespace(completions=self.completions)


@pytest.mark.asyncio
async def test_inspector_repairs_malformed_json_without_rewriting_payload(tmp_path):
    payload = _inspector_ai_payload()
    malformed = json.dumps(payload, separators=(",", ":"))
    # Simulate two 8B-model JSON mistakes: an unescaped inner quote and a
    # missing comma between the issues array and the opportunities key.
    malformed = malformed.replace('\\"retry\\"', '"retry"')
    malformed = malformed.replace('},"opportunities"', '}"opportunities"')
    with pytest.raises(json.JSONDecodeError) as parse_error:
        json.loads(malformed)
    assert "Expecting ',' delimiter" in parse_error.value.msg

    fake = QueuedOpenAI([(malformed, "stop")])
    settings = make_settings(tmp_path, llm_model="Qwen/Qwen3-8B-AWQ")
    client = LLMClient(settings, client=fake)  # type: ignore[arg-type]
    result = await inspect_repository(
        "acme/tool",
        github=build_github(),
        llm=client,
        settings=settings,
        max_issues=3,
        now=NOW,
    )

    assert len(fake.completions.calls) == 1
    call = fake.completions.calls[0]
    assert 2500 <= call["max_tokens"] <= 3500
    assert call["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False
    assert result.mode == "ai"
    issue = next(item for item in result.issues if item.issue.number == 1)
    assert issue.fit_score == 88
    assert issue.summary == 'Fix the "retry" logic with backoff.'
    assert issue.deterministic is False
    assert result.opportunities[0].title == "Add retry unit test"


@pytest.mark.asyncio
async def test_inspector_truncated_finish_reason_length_retries_compact(tmp_path):
    truncated = (
        '{"issues":[{"number":1,"fit_score":80,"summary":"Fix HTTP 429 retry with backoff",'
        '"testability":"high","testability_reason":"Unit test"'
    )
    valid = json.dumps(_inspector_ai_payload())
    fake = QueuedOpenAI([(truncated, "length"), (valid, "stop")])
    settings = make_settings(tmp_path, llm_model="Qwen/Qwen3-8B-AWQ")
    client = LLMClient(settings, client=fake)  # type: ignore[arg-type]

    result = await inspect_repository(
        "acme/tool",
        github=build_github(),
        llm=client,
        settings=settings,
        max_issues=3,
        now=NOW,
    )

    assert len(fake.completions.calls) == 2
    first_user = fake.completions.calls[0]["messages"][1]["content"]
    second_user = fake.completions.calls[1]["messages"][1]["content"]
    assert "OPEN ISSUES (3)" in first_user
    assert "OPEN ISSUES (1)" in second_user
    assert "Return a compact JSON reply" in second_user
    assert all(2500 <= call["max_tokens"] <= 3500 for call in fake.completions.calls)
    assert result.mode == "ai"
    issue = next(item for item in result.issues if item.issue.number == 1)
    assert issue.fit_score == 88
    assert issue.summary == 'Fix the "retry" logic with backoff.'
    assert any(
        trace.status == "error" and "truncated" in (trace.error or "").lower()
        for trace in result.trace
    )


@pytest.mark.asyncio
async def test_inspector_repeated_truncation_falls_back_cleanly(tmp_path):
    fake = QueuedOpenAI(
        [
            ('{"issues":[{"number":1,"fit_score":80', "length"),
            ('{"issues":[{"number":1', "length"),
        ]
    )
    settings = make_settings(tmp_path, llm_model="Qwen/Qwen3-8B-AWQ")
    client = LLMClient(settings, client=fake)  # type: ignore[arg-type]

    result = await inspect_repository(
        "acme/tool",
        github=build_github(),
        llm=client,
        settings=settings,
        max_issues=3,
        now=NOW,
    )

    assert len(fake.completions.calls) == 2
    assert is_truncated_output_error(Exception("finish_reason=length"))
    assert result.mode == "deterministic"
    assert result.mode_reason and "truncated" in result.mode_reason.lower()
    assert result.warnings == [INSPECTOR_TRUNCATED_WARNING]
    assert result.issues and all(item.deterministic for item in result.issues)
    assert 3 <= len(result.opportunities) <= 6
