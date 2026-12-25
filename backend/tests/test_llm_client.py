import json
from types import SimpleNamespace

import pytest

from backend.config import Settings
from backend.llm_client import LLMClient, LLMError, LLMValidationError, capture_llm_traces
from backend.prompts import (
    REPO_SCORE_SYSTEM,
    TRIAGE_SYSTEM,
    build_repo_score_messages,
    build_triage_messages,
    extract_json_object,
    score_band,
    strip_think_blocks,
)
from backend.schemas import IssueCandidate, Profile, RepoMeta, RepoScore, RepoSignals

TRIAGE_JSON = {
    "fit_score": 84,
    "summary": "A small docs fix that matches your Python skills.",
    "skills_needed": ["Python"],
    "estimated_effort": "1-3h",
    "red_flags": [],
}

ISSUE = IssueCandidate(
    repo_full_name="acme/demo",
    number=7,
    title="Improve CLI help output",
    url="https://github.com/acme/demo/issues/7",
    labels=["good first issue"],
    body="The --help text is confusing.",
    assignees=[],
)
REPO = RepoMeta(full_name="acme/demo", html_url="https://github.com/acme/demo", stars=50, language="Python", topics=["cli"])
PROFILE = Profile(handle="dev", skills=["Python", "React"], inferred_skills=["Python"], source="mixed")


class FakeAPIError(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class FakeCompletions:
    def __init__(self, responses, usage=None):
        self.responses = list(responses)
        self.calls = []
        self.usage = usage

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self.responses:
            raise AssertionError("Fake LLM received an unexpected extra call")
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=nxt))], usage=self.usage)


class FakeModels:
    def __init__(self, fail: bool):
        self.fail = fail

    async def list(self):
        if self.fail:
            raise FakeAPIError("models endpoint missing", 404)
        return SimpleNamespace(data=[SimpleNamespace(id="test-model")])


class FakeOpenAI:
    def __init__(self, responses=None, *, models_fail=False, usage=None):
        self.completions = FakeCompletions(responses or [], usage=usage)
        self.chat = SimpleNamespace(completions=self.completions)
        self.models = FakeModels(models_fail)
        self.closed = False

    async def close(self):
        self.closed = True


def make_settings(**overrides):
    base = dict(
        llm_base_url="http://llm.test/v1",
        llm_api_key="test-key",
        llm_model="test-model",
        retry_max_attempts=2,
        llm_max_concurrency=3,
        llm_json_mode=True,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def no_sleep(monkeypatch):
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr("backend.llm_client.asyncio.sleep", fake_sleep)
    return slept


async def test_triage_valid_json_returns_typed_result():
    fake = FakeOpenAI([json.dumps(TRIAGE_JSON)])
    llm = LLMClient(make_settings(), client=fake)
    result = await llm.triage(PROFILE, ISSUE, REPO)
    assert result.fit_score == 84
    assert result.summary == TRIAGE_JSON["summary"]
    assert result.estimated_effort == "1-3h"
    assert result.skills_needed == ["Python"]
    assert result.red_flags == []
    assert llm.calls == 1
    call = fake.completions.calls[0]
    assert call["model"] == "test-model"
    assert call["response_format"] == {"type": "json_object"}
    user_msg = call["messages"][1]["content"]
    assert "Improve CLI help output" in user_msg
    assert "Python, React" in user_msg
    assert "acme/demo" in user_msg


async def test_triage_tolerates_code_fences_and_aliases():
    payload = {
        "fit_score": "77/100",
        "summary": "Good fit.",
        "skills_needed": "TypeScript",
        "estimated_effort": "Medium",
        "red_flags": None,
    }
    fake = FakeOpenAI(["```json\n" + json.dumps(payload) + "\n```"])
    llm = LLMClient(make_settings(), client=fake)
    result = await llm.triage(PROFILE, ISSUE, REPO)
    assert result.fit_score == 77
    assert result.estimated_effort == "3-8h"
    assert result.skills_needed == ["TypeScript"]
    assert result.red_flags == []


async def test_invalid_json_is_repaired_with_one_retry():
    fake = FakeOpenAI(["I think this is a great issue!", json.dumps(TRIAGE_JSON)])
    llm = LLMClient(make_settings(), client=fake)
    result = await llm.triage(PROFILE, ISSUE, REPO)
    assert result.fit_score == 84
    assert llm.calls == 2
    second_messages = fake.completions.calls[1]["messages"]
    assert second_messages[-2] == {"role": "assistant", "content": "I think this is a great issue!"}
    assert "invalid" in second_messages[-1]["content"].lower()
    assert "fit_score" in second_messages[-1]["content"]


async def test_schema_violation_is_repaired_with_one_retry():
    bad = dict(TRIAGE_JSON, fit_score=150, estimated_effort="1-3h")
    fake = FakeOpenAI([json.dumps(bad), json.dumps(TRIAGE_JSON)])
    llm = LLMClient(make_settings(), client=fake)
    result = await llm.triage(PROFILE, ISSUE, REPO)
    assert result.fit_score == 84
    assert llm.calls == 2


async def test_invalid_output_twice_raises_validation_error():
    fake = FakeOpenAI(["nope", "still nope"])
    llm = LLMClient(make_settings(), client=fake)
    with pytest.raises(LLMValidationError):
        await llm.triage(PROFILE, ISSUE, REPO)
    assert llm.calls == 2


async def test_json_mode_rejection_falls_back_without_response_format():
    fake = FakeOpenAI([FakeAPIError("response_format json_object is not supported", 400), json.dumps(TRIAGE_JSON)])
    llm = LLMClient(make_settings(), client=fake)
    result = await llm.triage(PROFILE, ISSUE, REPO)
    assert result.fit_score == 84
    assert llm.calls == 2
    assert "response_format" in fake.completions.calls[0]
    assert "response_format" not in fake.completions.calls[1]


async def test_transient_error_is_retried(monkeypatch):
    slept = no_sleep(monkeypatch)
    fake = FakeOpenAI([FakeAPIError("rate limited", 429), json.dumps(TRIAGE_JSON)])
    llm = LLMClient(make_settings(), client=fake)
    result = await llm.triage(PROFILE, ISSUE, REPO)
    assert result.fit_score == 84
    assert llm.calls == 2
    assert slept == [1.0]


async def test_exhausted_retries_raise_llm_error(monkeypatch):
    no_sleep(monkeypatch)
    fake = FakeOpenAI([FakeAPIError("overloaded", 503), FakeAPIError("overloaded", 503)])
    llm = LLMClient(make_settings(), client=fake)
    with pytest.raises(LLMError):
        await llm.triage(PROFILE, ISSUE, REPO)
    assert llm.calls == 2


async def test_generate_queries_sanitizes_model_output():
    payload = {
        "github_queries": [
            'repo:evil/repo is:open label:"good first issue" language:Python',
            'is:issue label:"help wanted" language:Python',
            "third query",
            "fourth query is:issue is:open",
            "fifth query is:issue is:open",
            "sixth query is:issue is:open",
        ],
        "web_queries": ["new python tools github", "another web query"],
    }
    fake = FakeOpenAI([json.dumps(payload)])
    llm = LLMClient(make_settings(), client=fake)
    plan = await llm.generate_queries(PROFILE)
    assert len(plan.github_queries) == 5
    assert all("repo:" not in q for q in plan.github_queries)
    assert plan.github_queries[0].startswith("is:issue is:open")
    assert "is:open" in plan.github_queries[1]
    assert "is:issue" in plan.github_queries[1]
    assert plan.github_queries[2] == "is:open is:issue third query"
    assert plan.web_queries == ["new python tools github", "another web query"]


async def test_generate_queries_normalizes_labels_and_pushed_qualifier():
    payload = {
        "repo_queries": ["language:Python"],
        "github_queries": [
            "is:issue is:open no:assignee label:good first issue language:Python pushed:>2026-11-24",
            "is:issue is:open no:assignee label:help wanted language:Python pushed:>2026-11-24",
        ],
        "web_queries": ["python cli github"],
    }
    fake = FakeOpenAI([json.dumps(payload)])
    llm = LLMClient(make_settings(), client=fake)
    plan = await llm.generate_queries(PROFILE)
    assert plan.github_queries == [
        'is:issue is:open no:assignee label:"good first issue" language:Python updated:>2026-11-24',
        'is:issue is:open no:assignee label:"help wanted" language:Python updated:>2026-11-24',
    ]
    for query in plan.github_queries:
        assert "pushed:" not in query
        assert "label:good first issue" not in query and "label:help wanted" not in query
    system_msg = fake.completions.calls[0]["messages"][0]["content"]
    assert 'label:"good first issue"' in system_msg
    assert "updated:>2026-11-24" in system_msg or "updated:>" in system_msg
    assert "never pushed:" in system_msg


async def test_generate_queries_tops_up_with_fallback_when_model_returns_too_few():
    payload = {"github_queries": ["language:Rust"], "web_queries": []}
    fake = FakeOpenAI([json.dumps(payload)])
    llm = LLMClient(make_settings(), client=fake)
    plan = await llm.generate_queries(PROFILE)
    assert len(plan.github_queries) >= 2
    assert len(plan.github_queries) <= 5
    assert any('label:"good first issue"' in q for q in plan.github_queries)
    assert plan.web_queries  # fallback web queries


async def test_generate_queries_propagates_transport_failure(monkeypatch):
    no_sleep(monkeypatch)
    fake = FakeOpenAI([FakeAPIError("connection refused"), FakeAPIError("connection refused")])
    llm = LLMClient(make_settings(), client=fake)
    with pytest.raises(LLMError):
        await llm.generate_queries(PROFILE)


async def test_game_plan_filters_files_to_real_tree_paths():
    plan_payload = {
        "steps_markdown": "1. Read `src/a.py`\n2. Run tests",
        "files_to_read": ["src/a.py", "not/real.py", "./src/a.py", "README.md", "tests/test_a.py"],
    }
    fake = FakeOpenAI([json.dumps(plan_payload)])
    llm = LLMClient(make_settings(), client=fake)
    tree = ["README.md", "src/a.py", "tests/test_a.py"]
    plan = await llm.game_plan(PROFILE, ISSUE, REPO, tree, "CONTRIBUTING.md", {"README": "# Demo", "CONTRIBUTING.md": "Run pytest"})
    assert plan.files_to_read == ["src/a.py", "README.md", "tests/test_a.py"]
    assert "Run tests" in plan.steps_markdown
    user_msg = fake.completions.calls[0]["messages"][1]["content"]
    assert "src/a.py" in user_msg and "Run pytest" in user_msg


async def test_status_reachable_via_models_and_json_probe():
    fake = FakeOpenAI(['{"ok": true}'])
    llm = LLMClient(make_settings(), client=fake)
    status = await llm.status(probe_json=False)
    assert status.reachable and status.error is None and status.latency_ms is not None
    assert status.json_mode is None
    assert status.base_url == "http://llm.test/v1"
    assert status.model == "test-model"

    status2 = await llm.status(probe_json=True)
    assert status2.reachable and status2.json_mode is True


async def test_status_falls_back_to_completion_ping_when_models_endpoint_missing():
    fake = FakeOpenAI(["pong"], models_fail=True)
    llm = LLMClient(make_settings(), client=fake)
    status = await llm.status(probe_json=False)
    assert status.reachable
    assert status.error is None
    assert len(fake.completions.calls) == 1


async def test_status_unreachable_reports_error_without_raising(monkeypatch):
    no_sleep(monkeypatch)
    fake = FakeOpenAI([FakeAPIError("connection refused"), FakeAPIError("connection refused")], models_fail=True)
    llm = LLMClient(make_settings(), client=fake)
    status = await llm.status(probe_json=True)
    assert not status.reachable
    assert status.error and "connection refused" in status.error
    assert status.json_mode is None


async def test_aclose_closes_client():
    fake = FakeOpenAI([])
    llm = LLMClient(make_settings(), client=fake)
    await llm.aclose()
    assert fake.closed


# ---------------------------------------------------------------------------
# Repo-first query generation + repo-level scoring
# ---------------------------------------------------------------------------


async def test_generate_queries_sanitizes_repo_queries_and_strips_enforced_qualifiers():
    payload = {
        "repo_queries": [
            'repo:evil/repo language:Python stars:>5000 pushed:<2020-01-01 archived:true fork:true',
            "language:Go topic:cli is:issue is:open",
            "language:Python",  # duplicate after cleaning
        ],
        "github_queries": ['is:issue is:open label:"good first issue" language:Python', 'is:issue is:open label:"help wanted" language:Python'],
        "web_queries": ["new python cli github"],
    }
    fake = FakeOpenAI([json.dumps(payload)])
    llm = LLMClient(make_settings(), client=fake)
    plan = await llm.generate_queries(PROFILE)
    assert plan.repo_queries == ["language:Python", "language:Go topic:cli"]
    for query in plan.repo_queries:
        assert not any(bad in query.lower() for bad in ("stars:", "pushed:", "archived:", "fork:", "repo:", "is:"))
    # The prompt itself asks for repo-first queries plus issue/web queries.
    system_msg = fake.completions.calls[0]["messages"][0]["content"]
    assert "repo_queries" in system_msg and "REPOSITORY search query" in system_msg
    assert "github_queries" in system_msg and "web_queries" in system_msg


async def test_generate_queries_tops_up_repo_queries_from_fallback_when_missing():
    payload = {
        "repo_queries": ["language:Rust"],
        "github_queries": ['is:issue is:open label:"good first issue" language:Python', 'is:issue is:open label:"help wanted" language:Python'],
        "web_queries": ["python tools"],
    }
    fake = FakeOpenAI([json.dumps(payload)])
    llm = LLMClient(make_settings(), client=fake)
    plan = await llm.generate_queries(PROFILE)
    assert plan.repo_queries[0] == "language:Rust"
    assert len(plan.repo_queries) >= 2
    assert len(plan.repo_queries) <= 3
    assert any("Python" in q or "JavaScript" in q for q in plan.repo_queries[1:])

    # Completely omitted repo_queries (older model behaviour) → fallback repo queries.
    payload_missing = {
        "github_queries": ['is:issue is:open label:"good first issue" language:Python', 'is:issue is:open label:"help wanted" language:Python'],
        "web_queries": ["python tools"],
    }
    fake2 = FakeOpenAI([json.dumps(payload_missing)])
    llm2 = LLMClient(make_settings(), client=fake2)
    plan2 = await llm2.generate_queries(PROFILE)
    assert plan2.repo_queries
    assert all(q for q in plan2.repo_queries)
    assert any("language:Python" in q for q in plan2.repo_queries)


def repo_signals():
    return RepoSignals(
        open_prs=8,
        closed_prs_sampled=10,
        merged_prs_sampled=8,
        outside_merged_prs=6,
        median_merge_hours=7.5,
        maintainer_speed="fast",
        first_time_friendliness=0.75,
        commits_last_30d=24,
        has_contributing=True,
        open_beginner_issues_count=5,
    )


async def test_score_repo_valid_json_returns_typed_result_with_signals_in_prompt():
    payload = {
        "repo_fit_score": 88,
        "why_contribute": "Small Python CLI with fast reviews and a clear CONTRIBUTING guide.",
    }
    fake = FakeOpenAI([json.dumps(payload)])
    llm = LLMClient(make_settings(), client=fake)
    result = await llm.score_repo(
        PROFILE,
        REPO,
        repo_signals(),
        [ISSUE],
        readme_excerpt="# Demo\nInstall with pip",
        contributing_excerpt="Run pytest before opening a PR.",
    )
    assert isinstance(result, RepoScore)
    assert result.repo_fit_score == 88
    assert "fast reviews" in result.why_contribute
    assert llm.calls == 1
    user_msg = fake.completions.calls[0]["messages"][1]["content"]
    assert "acme/demo" in user_msg
    assert "Median merge" in user_msg or "7.5 hours" in user_msg
    assert "75%" in user_msg and "outside contributors" in user_msg
    assert "24" in user_msg and "8" in user_msg
    assert "Improve CLI help output" in user_msg
    assert "Run pytest before opening a PR." in user_msg
    assert "Python, React" in user_msg


async def test_score_repo_tolerates_string_scores_and_repairs_invalid_output():
    fake = FakeOpenAI([json.dumps({"repo_fit_score": "100", "why_contribute": ["Great   fit.", "Small repo."]})])
    llm = LLMClient(make_settings(), client=fake)
    result = await llm.score_repo(PROFILE, REPO, repo_signals(), [ISSUE])
    assert result.repo_fit_score == 100
    assert result.why_contribute == "Great fit. Small repo."

    bad = {"repo_fit_score": 150, "why_contribute": "Too high"}
    good = {"repo_fit_score": "73/100", "why_contribute": "Solid fit."}
    fake2 = FakeOpenAI([json.dumps(bad), json.dumps(good)])
    llm2 = LLMClient(make_settings(), client=fake2)
    result2 = await llm2.score_repo(PROFILE, REPO, repo_signals(), [ISSUE])
    assert result2.repo_fit_score == 73
    assert result2.why_contribute == "Solid fit."
    assert llm2.calls == 2
    assert "repo_fit_score" in fake2.completions.calls[1]["messages"][-1]["content"]


async def test_score_repo_invalid_twice_raises_validation_error():
    fake = FakeOpenAI(["not json", json.dumps({"repo_fit_score": -5, "why_contribute": ""})])
    llm = LLMClient(make_settings(), client=fake)
    with pytest.raises(LLMValidationError):
        await llm.score_repo(PROFILE, REPO, repo_signals(), [ISSUE])
    assert llm.calls == 2


# ---------------------------------------------------------------------------
# AI trace capture
# ---------------------------------------------------------------------------


def think_block(reasoning: str) -> str:
    return "<" + "think>" + reasoning + "<" + "/think>"


async def test_trace_capture_preserves_raw_response_messages_and_tokens():
    raw = think_block("deliberating about the issue") + "\n" + json.dumps(TRIAGE_JSON)
    usage = SimpleNamespace(prompt_tokens=120, completion_tokens=35, total_tokens=155)
    fake = FakeOpenAI([raw], usage=usage)
    llm = LLMClient(make_settings(), client=fake)
    captured = []

    async def listener(trace):
        captured.append(trace)

    with capture_llm_traces(listener):
        result = await llm.triage(PROFILE, ISSUE, REPO)

    assert result.fit_score == 84  # think block stripped before JSON parsing
    assert len(llm.traces) == 1
    assert len(captured) == 1
    trace = llm.traces[0]
    assert captured[0].step == trace.step == "issue_scoring"
    assert trace.target == "acme/demo#7"
    assert trace.model == "test-model"
    assert trace.raw_response == raw  # exact untrimmed model output, think block included
    assert trace.messages == fake.completions.calls[0]["messages"]
    assert trace.prompt_tokens == 120
    assert trace.completion_tokens == 35
    assert trace.total_tokens == 155
    assert trace.status == "ok" and trace.error is None
    assert trace.latency_ms >= 0


async def test_trace_uses_one_line_terminal_summary(capsys):
    fake = FakeOpenAI([json.dumps(TRIAGE_JSON)], usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15))
    llm = LLMClient(make_settings(), client=fake)
    await llm.triage(PROFILE, ISSUE, REPO)
    out = capsys.readouterr().out
    assert "[LLM] step=issue_scoring latency=" in out
    assert "tokens=10+5=15" in out
    assert "target=acme/demo#7" in out


async def test_trace_records_failed_attempts_and_json_mode_fallback(monkeypatch):
    no_sleep(monkeypatch)
    fake = FakeOpenAI(
        [
            FakeAPIError("response_format json_object is not supported", 400),
            json.dumps(TRIAGE_JSON),
        ]
    )
    llm = LLMClient(make_settings(), client=fake)
    result = await llm.triage(PROFILE, ISSUE, REPO)
    assert result.fit_score == 84
    assert len(llm.traces) == 2
    first, second = llm.traces
    assert first.status == "error" and first.raw_response == ""
    assert "response_format" in (first.error or "")
    assert first.prompt_tokens is None and first.total_tokens is None
    assert second.status == "ok" and second.raw_response == json.dumps(TRIAGE_JSON)
    assert second.error is None
    # The failed call carries the JSON-mode request; the fallback call does not.
    assert fake.completions.calls[0]["response_format"] == {"type": "json_object"}
    assert "response_format" not in fake.completions.calls[1]


async def test_trace_records_each_repair_retry_with_exact_conversation():
    fake = FakeOpenAI(["I think this is a great issue!", json.dumps(TRIAGE_JSON)])
    llm = LLMClient(make_settings(), client=fake)
    await llm.triage(PROFILE, ISSUE, REPO)
    assert len(llm.traces) == 2
    first, second = llm.traces
    assert first.status == "ok" and first.raw_response == "I think this is a great issue!"
    assert second.status == "ok" and second.raw_response == json.dumps(TRIAGE_JSON)
    assert second.messages[-2] == {"role": "assistant", "content": "I think this is a great issue!"}
    assert "invalid" in second.messages[-1]["content"].lower()
    assert len(second.messages) == 4


async def test_trace_records_exhausted_transport_errors(monkeypatch):
    no_sleep(monkeypatch)
    fake = FakeOpenAI([FakeAPIError("overloaded", 503), FakeAPIError("overloaded", 503)])
    llm = LLMClient(make_settings(), client=fake)
    with pytest.raises(LLMError):
        await llm.triage(PROFILE, ISSUE, REPO)
    assert [trace.status for trace in llm.traces] == ["error", "error"]
    assert all(trace.raw_response == "" for trace in llm.traces)
    assert all("overloaded" in (trace.error or "") for trace in llm.traces)


async def test_trace_steps_for_query_gen_repo_scoring_and_game_plan():
    query_payload = {
        "repo_queries": ["language:Python topic:cli"],
        "github_queries": ['is:issue is:open label:"good first issue" language:Python'],
        "web_queries": ["python cli github"],
    }
    repo_payload = {"repo_fit_score": 72, "why_contribute": "Solid fit."}
    plan_payload = {"steps_markdown": "1. Read docs", "files_to_read": ["README.md"]}
    fake = FakeOpenAI([json.dumps(query_payload), json.dumps(repo_payload), json.dumps(plan_payload)])
    llm = LLMClient(make_settings(), client=fake)

    await llm.generate_queries(PROFILE)
    await llm.score_repo(PROFILE, REPO, repo_signals(), [ISSUE])
    await llm.game_plan(PROFILE, ISSUE, REPO, ["README.md"], None, {})

    assert [(t.step, t.target) for t in llm.traces] == [
        ("query_gen", None),
        ("repo_scoring", "acme/demo"),
        ("game_plan", "acme/demo#7"),
    ]


async def test_on_trace_callback_receives_traces_without_contextvar():
    fake = FakeOpenAI([json.dumps(TRIAGE_JSON)])
    seen = []

    async def on_trace(trace):
        seen.append(trace)

    llm = LLMClient(make_settings(), client=fake, on_trace=on_trace)
    await llm.triage(PROFILE, ISSUE, REPO)
    assert len(seen) == 1 and seen[0].step == "issue_scoring"


async def test_trace_listener_failure_does_not_break_the_call():
    fake = FakeOpenAI([json.dumps(TRIAGE_JSON)])

    def broken_listener(_trace):
        raise RuntimeError("listener exploded")

    llm = LLMClient(make_settings(), client=fake, on_trace=broken_listener)
    result = await llm.triage(PROFILE, ISSUE, REPO)
    assert result.fit_score == 84


# ---------------------------------------------------------------------------
# Calibrated rubric + think-block-tolerant JSON extraction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "score,band",
    [
        (0, "trivial_or_off_niche"),
        (39, "trivial_or_off_niche"),
        (40, "decent_but_generic"),
        (64, "decent_but_generic"),
        (65, "strong_fit"),
        (79, "strong_fit"),
        (80, "high_leverage"),
        (89, "high_leverage"),
        (90, "unicorn"),
        (100, "unicorn"),
    ],
)
def test_score_band_boundaries(score, band):
    assert score_band(score) == band


def test_rubric_prompts_include_calibrated_bands_and_busywork_rules():
    for system in (TRIAGE_SYSTEM, REPO_SCORE_SYSTEM):
        for band in ("0-39", "40-64", "65-79", "80-89", "90-100"):
            assert band in system
        assert "unicorn" in system.lower()
        assert "niche" in system.lower()
    assert "translations" in TRIAGE_SYSTEM.lower() and "typos" in TRIAGE_SYSTEM.lower()
    assert "meta-tickets" in TRIAGE_SYSTEM.lower() or "meta" in TRIAGE_SYSTEM.lower()
    assert "high-impact" in REPO_SCORE_SYSTEM.lower()
    assert "busywork" in REPO_SCORE_SYSTEM.lower()


def test_triage_prompt_includes_deterministic_busywork_prescreen():
    code_issue = IssueCandidate(
        repo_full_name="acme/demo",
        number=8,
        title="Fix crash when parsing config",
        url="https://github.com/acme/demo/issues/8",
        body="Parser crashes on empty input.",
    )
    busy_issue = IssueCandidate(
        repo_full_name="acme/demo",
        number=9,
        title="Add Portuguese translation",
        url="https://github.com/acme/demo/issues/9",
        body="Translate the UI strings.",
    )
    code_user = build_triage_messages(PROFILE, code_issue, REPO)[1]["content"]
    assert "real code-work signals" in code_user
    busy_user = build_triage_messages(PROFILE, busy_issue, REPO)[1]["content"]
    assert "low-value busywork" in busy_user
    assert "translation" in busy_user
    assert "0-39" in busy_user

    # Explicitly requested docs/translation niche relaxes the pre-screen wording.
    docs_profile = Profile(skills=["Python"], niche="documentation and translations")
    relaxed = build_triage_messages(docs_profile, busy_issue, REPO)[1]["content"]
    assert "explicitly asked" in relaxed
    assert "0-39" in relaxed


def test_repo_score_prompt_tags_busywork_and_code_starter_issues():
    busy_issue = IssueCandidate(
        repo_full_name="acme/demo",
        number=9,
        title="Fix typo in README",
        url="https://github.com/acme/demo/issues/9",
        body="Typo.",
    )
    messages = build_repo_score_messages(PROFILE, REPO, repo_signals(), [ISSUE, busy_issue])
    user_msg = messages[1]["content"]
    assert "(code work)" in user_msg
    assert "low-value busywork: docs_typo" in user_msg


def test_extract_json_object_strips_closed_and_unclosed_think_blocks():
    payload = json.dumps(TRIAGE_JSON)
    closed = think_block("reasoning " + "x" * 20) + "\n" + payload
    assert extract_json_object(closed) == TRIAGE_JSON
    unclosed = "preface " + "<" + "think>" + "still reasoning " + payload
    assert extract_json_object(unclosed) == TRIAGE_JSON
    fence = "```json\n" + think_block("hmm") + "\n" + payload + "\n```"
    assert extract_json_object(fence) == TRIAGE_JSON
    assert strip_think_blocks(closed).strip() == payload
