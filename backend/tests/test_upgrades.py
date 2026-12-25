"""Focused tests for the four ScopeOS core upgrades:

1. persistent done / not-interested hard exclusion (+ undo);
2. wider search pagination and repo#number dedupe;
3. deterministic fallback when the AI endpoint fails/times out;
4. bounded soft preference weighting + exploration.
"""

import asyncio
import time
from types import SimpleNamespace

import httpx

from backend.config import Settings
from backend.deterministic import (
    deterministic_game_plan,
    deterministic_issue_fit_score,
    deterministic_repo_fit_score,
    deterministic_triage,
    issue_friction_penalty,
)
from backend.github_client import GitHubError
from backend.llm_client import LLMClient, LLMError, LLMValidationError, is_offline_error
from backend.pipeline import OFFLINE_AI_WARNING, Pipeline
from backend.repo_policy import (
    REPEAT_CONTRIBUTOR_BOOST,
    detect_ci_workflows,
    detect_has_tests,
    discovery_priority,
    practice_repo_reason,
    repeat_contributor_boost,
)
from backend.preferences import (
    EXPLORATION_FRACTION,
    PREFERENCE_MAX_BOOST,
    PREFERENCE_MAX_SUPPRESS,
    apply_preference_weighting,
    build_preference_weights,
    exploration_fraction,
    issue_identity,
    preference_delta_for_tags,
)
from backend.schemas import (
    FeedbackRequest,
    IssueFeedback,
    Profile,
    ProfileRequest,
    RankedIssue,
    RepoSignals,
)
from backend.tests.test_github_client import make_client, raw_issue
from backend.tests.test_pipeline import (
    NOW,
    FakeGitHub,
    FakeLLM,
    build_scenario,
    issue,
    make_settings,
    repo_meta,
    wire_repo,
)


# ---------------------------------------------------------------------------
# 1. Persistent feedback hard exclusion
# ---------------------------------------------------------------------------


def test_issue_identity_is_stable_across_url_variants():
    base = issue_identity("Acme/Demo", 7, "https://github.com/acme/demo/issues/7")
    assert base == "acme/demo#7"
    assert issue_identity("acme/demo", None, "https://github.com/ACME/demo/issues/7?utm=x") == base
    assert issue_identity("acme/demo", 7) == base


async def test_feedback_hard_excludes_issue_and_undo_restores_it():
    pipeline, gh, llm, storage, settings = build_scenario()
    baseline = await pipeline.run_scan("scan-before", ProfileRequest(skills=["Python"]))
    target = baseline.top_picks[0]
    assert target.issue.number == 1

    saved = await storage.set_feedback(
        "anonymous",
        FeedbackRequest(state="not_interested", target_type="issue", issue=target),
    )
    assert saved.key == "acme/alpha#1"

    hidden = await pipeline.run_scan("scan-hidden", ProfileRequest(skills=["Python"]))
    assert hidden.stats.hidden_by_feedback >= 1
    hidden_numbers = {
        (r.issue.repo_full_name, r.issue.number)
        for repo in hidden.repos
        for r in repo.issues
    }
    assert ("acme/alpha", 1) not in hidden_numbers
    assert all(p.issue.number != 1 for p in hidden.top_picks)

    # Marking done updates the same row/key instead of creating a duplicate.
    updated = await storage.set_feedback(
        "anonymous",
        FeedbackRequest(state="done", target_type="issue", issue=target),
    )
    assert updated.id == saved.id
    assert updated.state == "done"
    assert len(await storage.list_feedback("anonymous")) == 1

    # Undo removes the hard exclusion and the issue returns on the next scan.
    assert await storage.remove_feedback("anonymous", saved.id) is True
    restored = await pipeline.run_scan("scan-restored", ProfileRequest(skills=["Python"]))
    assert restored.stats.hidden_by_feedback == 0
    restored_keys = {
        (r.issue.repo_full_name, r.issue.number)
        for repo in restored.repos
        for r in repo.issues
    }
    assert ("acme/alpha", 1) in restored_keys


async def test_repo_feedback_excludes_repo_and_its_issues():
    pipeline, gh, llm, storage, _ = build_scenario()
    baseline = await pipeline.run_scan("scan-repo-before", ProfileRequest(skills=["Python"]))
    target = baseline.top_picks[0]
    saved = await storage.set_feedback(
        "anonymous",
        FeedbackRequest(state="not_interested", target_type="repo", repo=target.repo),
    )
    assert saved.key == "repo:acme/alpha"
    assert saved.target_type == "repo"

    hidden = await pipeline.run_scan("scan-repo-hidden", ProfileRequest(skills=["Python"]))
    assert hidden.stats.hidden_by_feedback >= 1
    assert all(repo.repo.full_name != "acme/alpha" for repo in hidden.repos)
    assert all(pick.repo.full_name != "acme/alpha" for pick in hidden.top_picks)

    await storage.remove_feedback("anonymous", saved.id)
    restored = await pipeline.run_scan("scan-repo-restored", ProfileRequest(skills=["Python"]))
    assert any(repo.repo.full_name == "acme/alpha" for repo in restored.repos)


# ---------------------------------------------------------------------------
# 2. Wider discovery + dedupe
# ---------------------------------------------------------------------------


async def test_github_search_paginates_with_page_param_and_dedupes():
    seen_pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/search/issues"
        page = int(request.url.params.get("page", "1"))
        seen_pages.append(page)
        if page == 1:
            items = [raw_issue(1), raw_issue(2)]
        else:
            # Issue 2 repeats across pages and must be deduped.
            items = [raw_issue(2), raw_issue(3)]
        return httpx.Response(200, json={"total_count": 4, "items": items})

    client = make_client(handler)
    results = await client.search_issues("is:issue is:open label:\"good first issue\"", per_page=2, pages=3)
    assert [r.number for r in results] == [1, 2, 3]
    assert seen_pages == [1, 2]
    await client.aclose()


async def test_pipeline_dedupes_by_repo_and_issue_number_before_scoring():
    gh = FakeGitHub()
    wire_repo(gh, "acme/alpha", stars=100)
    q1 = 'is:issue is:open label:"good first issue" language:Python'
    q2 = 'is:issue is:open label:"help wanted" language:Python'
    # The same issue is returned by two complementary query slices.
    gh.query_issues = {
        q1: [issue("acme/alpha", 1), issue("acme/alpha", 2)],
        q2: [issue("acme/alpha", 1), issue("acme/alpha", 3)],
    }
    # Remove the repo-first fetch so only search dedupe is exercised.
    gh.beginner_issues["acme/alpha"] = []
    llm = FakeLLM(github_queries=[q1, q2])
    llm.scores = {1: 85, 2: 75, 3: 65}
    settings = make_settings(max_game_plans=0)
    pipeline = Pipeline(settings, github=gh, llm=llm)
    result = await pipeline.run_scan("scan-dedupe", ProfileRequest(skills=["Python"]))

    assert result.stats.deduped_issues == 1
    assert result.stats.issues_scored == 3
    assert len(result.repos) == 1
    assert sorted(i.issue.number for i in result.repos[0].issues) == [1, 2, 3]


# ---------------------------------------------------------------------------
# 3. Deterministic fallback pipeline
# ---------------------------------------------------------------------------


class HangingLLM:
    model = "hanging-model"

    def __init__(self):
        self.calls = 0

    async def _hang(self, *args, **kwargs):
        await asyncio.sleep(10)

    generate_queries = _hang
    score_repo = _hang
    triage = _hang
    game_plan = _hang

    async def aclose(self):
        pass


async def test_hanging_ai_times_out_and_runs_deterministic_pipeline():
    pipeline, gh, _llm, _storage, _settings = build_scenario()
    pipeline.web_provider = None
    gh.contains_issues = {
        "language:Python": [issue("acme/alpha", 1), issue("web/underrated", 7)]
    }
    llm = HangingLLM()
    pipeline.llm = llm
    pipeline.settings = make_settings(llm_timeout_seconds=0.05, retry_max_attempts=1)

    result = await pipeline.run_scan("scan-hang", ProfileRequest(skills=["Python"]))

    assert result.mode == "deterministic"
    assert result.mode_reason and "unreachable" in result.mode_reason.lower()
    assert result.stats.llm_calls == 0
    assert result.stats.deterministic_issues == result.stats.issues_scored >= 1
    assert result.stats.deterministic_repos == result.stats.repos_scored >= 1
    assert result.top_picks
    assert all(pick.deterministic for pick in result.top_picks)
    assert all(pick.game_plan is not None for pick in result.top_picks)
    # One collapsed offline warning instead of one per fallback stage.
    assert len(result.warnings) == 1
    assert "AI endpoint unreachable" in result.warnings[0]


async def test_llm_client_enforces_hard_request_timeout():
    class SlowCompletions:
        async def create(self, **kwargs):
            await asyncio.sleep(5)

    class SlowClient:
        def __init__(self):
            self.chat = SimpleNamespace(completions=SlowCompletions())

        async def close(self):
            pass

    settings = make_settings(
        llm_timeout_seconds=0.05,
        retry_max_attempts=1,
        llm_json_mode=False,
    )
    llm = LLMClient(settings, client=SlowClient())
    started = time.perf_counter()
    try:
        await llm.generate_queries(Profile(skills=["Python"]))
        raise AssertionError("expected timeout failure")
    except LLMError as exc:
        assert "TimeoutError" in str(exc) or "timed out" in str(exc).lower()
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0


def test_deterministic_scoring_uses_only_github_signals():
    gh_repo = repo_meta("acme/demo", stars=100)
    signals = RepoSignals(
        open_prs=2,
        merged_prs_sampled=8,
        closed_prs_sampled=10,
        outside_merged_prs=7,
        median_merge_hours=12.0,
        maintainer_speed="fast",
        first_time_friendliness=0.8,
        commits_last_30d=12,
        has_contributing=True,
    )
    issue_obj = issue("acme/demo", 4)
    repo_score = deterministic_repo_fit_score(gh_repo, signals, None)
    issue_score = deterministic_issue_fit_score(issue_obj, gh_repo, signals, None)
    assert 0 <= repo_score <= 100
    assert 0 <= issue_score <= 100
    triage = deterministic_triage(issue_obj, gh_repo, signals, None)
    assert triage.fit_score == issue_score
    assert triage.summary.startswith("Deterministic match")
    assert triage.skills_needed == ["Python"]
    plan = deterministic_game_plan(issue_obj, gh_repo, ["README.md", "tests/test_app.py"], "CONTRIBUTING.md")
    assert plan.steps_markdown and plan.files_to_read
    assert "CONTRIBUTING.md" in plan.files_to_read
    # Same inputs always produce the same output.
    assert deterministic_triage(issue_obj, gh_repo, signals, None) == triage


def test_offline_error_classification_excludes_validation_and_generic_errors():
    class APIConnectionError(Exception):
        pass

    assert is_offline_error(ConnectionError("Connection refused"))
    assert is_offline_error(TimeoutError("request timed out"))
    assert is_offline_error(APIConnectionError("dial tcp failed"))
    assert is_offline_error(LLMError("LLM request failed: APIConnectionError: unreachable"))

    wrapped = LLMError("request failed")
    wrapped.__cause__ = ConnectionError("connect call failed")
    assert is_offline_error(wrapped)

    assert not is_offline_error(None)
    assert not is_offline_error(LLMError("model returned garbage twice"))
    assert not is_offline_error(LLMError("repo score model timeout"))
    assert not is_offline_error(LLMValidationError("model returned invalid JSON twice"))
    assert not is_offline_error(ValueError("bad json"))


class OfflineAtQueriesLLM:
    model = "offline-model"

    def __init__(self):
        self.calls = 0
        self.call_log: list[str] = []

    async def generate_queries(self, profile):
        self.calls += 1
        self.call_log.append("queries")
        raise ConnectionError("Connection refused")

    async def score_repo(self, *args, **kwargs):
        self.calls += 1
        self.call_log.append("score_repo")
        raise AssertionError("score_repo should be skipped once offline")

    async def triage(self, *args, **kwargs):
        self.calls += 1
        self.call_log.append("triage")
        raise AssertionError("triage should be skipped once offline")

    async def game_plan(self, *args, **kwargs):
        self.calls += 1
        self.call_log.append("game_plan")
        raise AssertionError("game_plan should be skipped once offline")


async def test_offline_circuit_breaker_short_circuits_llm_calls_and_warns_once():
    pipeline, gh, _llm, _storage, _settings = build_scenario()
    pipeline.web_provider = None
    gh.contains_issues = {
        "language:Python": [issue("acme/alpha", 1), issue("web/underrated", 7)]
    }
    llm = OfflineAtQueriesLLM()
    pipeline.llm = llm

    result = await pipeline.run_scan("scan-offline", ProfileRequest(skills=["Python"]))

    assert result.mode == "deterministic"
    assert result.mode_reason and "unreachable" in result.mode_reason
    # Only the first (query generation) call ran; every later stage short-circuited.
    assert llm.call_log == ["queries"]
    assert result.stats.llm_calls == 1
    assert result.warnings == [OFFLINE_AI_WARNING]
    assert result.stats.deterministic_issues == result.stats.issues_scored >= 1
    assert result.stats.deterministic_repos == result.stats.repos_scored >= 1
    assert result.top_picks and all(p.deterministic for p in result.top_picks)
    assert all(p.game_plan is not None for p in result.top_picks)


class OfflineDuringRepoScoringLLM(FakeLLM):
    def __init__(self):
        super().__init__()
        self.call_log: list[str] = []

    async def generate_queries(self, profile):
        self.call_log.append("queries")
        return await super().generate_queries(profile)

    async def score_repo(self, profile, repo, signals, starter_issues, **kwargs):
        self.calls += 1
        self.call_log.append("score_repo")
        raise LLMError("LLM request failed: APIConnectionError: connection refused")

    async def triage(self, profile, issue_obj, repo):
        self.call_log.append("triage")
        return await super().triage(profile, issue_obj, repo)

    async def game_plan(self, profile, issue_obj, repo, tree, contributing_path, docs_snippets):
        self.call_log.append("game_plan")
        return await super().game_plan(profile, issue_obj, repo, tree, contributing_path, docs_snippets)


async def test_offline_during_repo_scoring_skips_triage_and_game_plan_calls():
    pipeline, _gh, _llm, _storage, _settings = build_scenario()
    llm = OfflineDuringRepoScoringLLM()
    pipeline.llm = llm

    result = await pipeline.run_scan("scan-offline-mid", ProfileRequest(skills=["Python"]))

    assert result.mode == "deterministic"
    assert result.mode_reason and "unreachable" in result.mode_reason
    assert llm.call_log[0] == "queries"
    assert "score_repo" in llm.call_log
    assert "triage" not in llm.call_log and "game_plan" not in llm.call_log
    assert result.warnings == [OFFLINE_AI_WARNING]
    assert result.stats.deterministic_issues == result.stats.issues_scored >= 1
    assert result.stats.deterministic_repos == result.stats.repos_scored >= 1
    assert result.top_picks and all(p.deterministic for p in result.top_picks)
    assert all(p.game_plan is not None for p in result.top_picks)


def test_practice_repo_classifier_flags_practice_and_sandbox_repos_only():
    for name in (
        "firstcontributions/first-contributions",
        "acme/first-pr",
        "acme/make-a-pull-request",
        "acme/open_source_issue_contribution",
        "acme/hacktoberfest-practice",
        "acme/beginner-code",
    ):
        assert practice_repo_reason(repo_meta(name)) == "practice_repo", name

    def with_meta(**update):
        return repo_meta("acme/toolkit").model_copy(update=update)

    assert practice_repo_reason(
        with_meta(description="Practice the open-source workflow by fixing planted bugs.")
    ) == "practice_repo"
    assert practice_repo_reason(
        with_meta(description="A sandbox repo for learning how to make a pull request.")
    ) == "practice_repo"
    assert practice_repo_reason(
        with_meta(description="Demo project", topics=["first-contributions"])
    ) == "practice_repo"

    legitimate = (
        with_meta(
            description="A fast Python CLI toolkit with good first issues for new contributors.",
            topics=["cli", "good-first-issue", "beginner-friendly", "hacktoberfest"],
        ),
        with_meta(
            description="Open-source web framework. Contributions welcome, including first contributions.",
            topics=["web", "help-wanted"],
        ),
        with_meta(description="A modern Git client for Windows.", topics=["git", "windows"]),
    )
    for repo in legitimate:
        assert practice_repo_reason(repo) is None, repo.description


def test_practice_repos_are_penalized_in_deterministic_priority_and_score():
    legit = repo_meta("acme/toolkit", stars=200)
    practice = legit.model_copy(
        update={"description": "Practice the open-source workflow with planted bugs."}
    )
    signals = RepoSignals(
        open_prs=5,
        maintainer_speed="unknown",
        commits_last_30d=3,
        has_contributing=True,
    )
    profile = Profile(skills=["Python"])

    assert deterministic_repo_fit_score(practice, signals, profile) <= (
        deterministic_repo_fit_score(legit, signals, profile) - 25
    )
    assert discovery_priority(practice, profile=profile) <= (
        discovery_priority(legit, profile=profile) - 50
    )


async def test_practice_repos_filtered_by_default_and_allowed_on_opt_in():
    practice_name = "firstcontributions/first-contributions"
    main_query = 'is:issue is:open label:"good first issue" language:Python'

    pipeline, gh, _llm, _storage, _settings = build_scenario()
    pipeline.web_provider = None
    wire_repo(gh, practice_name, stars=120)
    gh.repos[practice_name] = gh.repos[practice_name].model_copy(
        update={
            "description": "Practice the open-source workflow with planted bugs.",
            "topics": ["first-contributions"],
        }
    )
    gh.query_issues = {main_query: [issue(practice_name, 9), issue("acme/alpha", 1)]}

    default_result = await pipeline.run_scan("scan-practice-off", ProfileRequest(skills=["Python"]))
    assert [r.repo.full_name for r in default_result.repos] == ["acme/alpha"]
    assert default_result.stats.rejection_counts.get("practice_repo", 0) >= 1
    assert default_result.stats.issues_passed_filters == 1

    pipeline2, gh2, _llm2, _storage2, _settings2 = build_scenario()
    pipeline2.web_provider = None
    wire_repo(gh2, practice_name, stars=120)
    gh2.repos[practice_name] = gh2.repos[practice_name].model_copy(
        update={
            "description": "Practice the open-source workflow with planted bugs.",
            "topics": ["first-contributions"],
        }
    )
    gh2.query_issues = {main_query: [issue(practice_name, 9), issue("acme/alpha", 1)]}

    opt_in = await pipeline2.run_scan(
        "scan-practice-on",
        ProfileRequest(skills=["Python"], include_practice_repos=True),
    )
    assert {r.repo.full_name for r in opt_in.repos} == {practice_name, "acme/alpha"}
    assert opt_in.stats.issues_passed_filters == 2
    assert opt_in.stats.rejection_counts == {}


async def test_default_scan_caps_return_many_repos_and_issues():
    gh = FakeGitHub()
    main_query = 'is:issue is:open label:"good first issue" language:Python'
    all_issues = []
    for i in range(14):
        name = f"org/project-{i}"
        wire_repo(gh, name, stars=100 + i)
        for number in range(1, 4):
            all_issues.append(issue(name, number))
    gh.query_issues = {main_query: all_issues}

    settings = Settings(_env_file=None)
    assert settings.max_repos_per_scan >= 12
    assert settings.max_repos_checked_per_scan >= settings.max_repos_per_scan
    assert settings.max_issues_per_scan >= 25
    assert settings.max_issues_per_repo >= 3

    pipeline = Pipeline(settings, github=gh, llm=FakeLLM(scores={1: 85, 2: 75, 3: 65}))
    result = await pipeline.run_scan("scan-wide", ProfileRequest(skills=["Python"]))

    assert 10 <= len(result.repos) <= 15
    total_issues = sum(len(repo.issues) for repo in result.repos)
    assert 25 <= total_issues <= 40
    assert total_issues == 40  # 14 repos * 3 issues, capped by max_issues_per_scan
    assert len(result.repos) >= 10
    assert result.stats.issues_passed_filters == 42


class RejectingSearchGitHub(FakeGitHub):
    def __init__(self):
        super().__init__()
        self.rejected_search_calls: list[str] = []

    async def search_issues(self, query, per_page=30, sort="updated"):
        self.rejected_search_calls.append("issue")
        raise GitHubError("GitHub returned 422 for /search/issues: Validation Failed", status_code=422)

    async def search_repositories(self, query, per_page=30, sort="updated"):
        self.rejected_search_calls.append("repo")
        raise GitHubError("GitHub returned 422 for /search/repositories: Validation Failed", status_code=422)


async def test_pipeline_ignores_github_422_search_validation_quietly():
    gh = RejectingSearchGitHub()
    llm = FakeLLM(repo_queries=["language:Python"])
    pipeline = Pipeline(make_settings(), github=gh, llm=llm)
    pipeline.web_provider = None

    result = await pipeline.run_scan("scan-422", ProfileRequest(skills=["Python"]))

    assert sorted(gh.rejected_search_calls) == ["issue", "repo"]
    assert result.stats.discovered_issues == 0
    assert result.repos == []
    assert result.warnings == []


def test_repeat_contributor_boost_applies_only_to_done_repos():
    repo = repo_meta("acme/alpha", stars=200)
    profile = Profile(skills=["Python"], languages={"Python": 1.0})
    done = ["ACME/Alpha"]  # case-insensitive normalization
    assert repeat_contributor_boost(repo, done) == REPEAT_CONTRIBUTOR_BOOST
    assert repeat_contributor_boost(repo, ["other/repo"]) == 0

    assert discovery_priority(repo, profile=profile, done_repos=done) == (
        discovery_priority(repo, profile=profile) + REPEAT_CONTRIBUTOR_BOOST
    )

    signals = RepoSignals(
        open_prs=4,
        closed_prs_sampled=10,
        merged_prs_sampled=8,
        outside_merged_prs=6,
        median_merge_hours=18.0,
        maintainer_speed="fast",
        first_time_friendliness=0.75,
        commits_last_30d=14,
        has_contributing=True,
        has_ci=True,
        has_tests=True,
    )
    base = deterministic_repo_fit_score(repo, signals, profile, now=NOW)
    assert deterministic_repo_fit_score(repo, signals, profile, now=NOW, repeat_contributor=True) == min(100, base + 6)


def test_issue_friction_penalty_penalizes_platform_mismatch_and_heavy_setup():
    profile = Profile(skills=["Python"], languages={"Python": 1.0})
    repo = repo_meta("acme/tool", stars=200)
    signals = RepoSignals(
        open_prs=3,
        median_merge_hours=12.0,
        maintainer_speed="fast",
        first_time_friendliness=0.8,
        commits_last_30d=12,
        has_contributing=True,
        has_ci=True,
        has_tests=True,
    )
    direct = issue(
        "acme/tool",
        1,
        title="Fix CSV parser skipping empty rows",
        body="Steps to reproduce: parse 'a,,b'. Expected three columns; actual two.",
    )
    heavy = issue(
        "acme/tool",
        2,
        title="Windows installer crashes on .exe startup inside Docker with Postgres and Kubernetes",
        body="Steps to reproduce: run the Windows .exe container against Postgres on Kubernetes.",
    )

    direct_penalty, direct_flags = issue_friction_penalty(direct, profile, now=NOW)
    heavy_penalty, heavy_flags = issue_friction_penalty(heavy, profile, now=NOW)
    assert direct_penalty == 0 and direct_flags == []
    assert 1 <= heavy_penalty <= 15
    assert any("Platform-specific" in flag for flag in heavy_flags)
    assert any("Docker" in flag for flag in heavy_flags)
    assert deterministic_issue_fit_score(direct, repo, signals, profile, now=NOW) > (
        deterministic_issue_fit_score(heavy, repo, signals, profile, now=NOW)
    )
    triage = deterministic_triage(heavy, repo, signals, profile, now=NOW)
    assert any("Platform-specific" in flag for flag in triage.red_flags)


def test_ci_workflow_and_test_suite_detection():
    tree = [".github/workflows/ci.yml", "src/app.py", "tests/test_app.py", "README.md"]
    assert detect_ci_workflows(tree) == [".github/workflows/ci.yml"]
    assert detect_ci_workflows([".circleci/config.yml", "src/app.py"]) == [".circleci/config.yml"]
    assert detect_ci_workflows(["src/app.py", "README.md"]) == []
    assert detect_has_tests(tree) is True
    assert detect_has_tests(["src/app.py", "README.md"]) is False
    assert detect_has_tests(["src/app.py"], {"package.json": '{"scripts":{"test":"vitest run"}}'}) is True
    assert detect_has_tests(
        ["src/app.py"],
        {"package.json": '{"scripts":{"test":"echo \\"no test specified\\" && exit 1"}}'},
    ) is False
    assert detect_has_tests(
        ["src/app.py"],
        {"pyproject.toml": '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'},
    ) is True


# ---------------------------------------------------------------------------
# 4. Soft preference weighting + exploration
# ---------------------------------------------------------------------------


def _ranked(number: int, *, language: str = "Python", topics: list[str] | None = None, labels: list[str] | None = None) -> RankedIssue:
    repo = repo_meta("acme/demo", stars=100)
    repo.language = language
    repo.topics = topics or ["cli"]
    iss = issue("acme/demo", number)
    iss.labels = labels or ["good first issue"]
    return RankedIssue(
        issue=iss,
        repo=repo,
        fit_score=70,
        summary="x",
        skills_needed=["Python"],
    )


def _decision(number: int, state: str, **kwargs) -> IssueFeedback:
    ranked = _ranked(number, **kwargs)
    return IssueFeedback(
        id=f"fb-{number}-{state}",
        state=state,
        key=f"acme/demo#{number}",
        repo_full_name="acme/demo",
        issue_number=number,
        issue_url=ranked.issue.url,
        title=ranked.issue.title,
        issue=ranked,
    )


def test_preference_weights_are_soft_and_bounded():
    # Plenty of done Python/CLI examples.
    done_history = [_decision(i, "done") for i in range(1, 8)]
    weights = build_preference_weights(done_history)
    tags = {"lang:python", "topic:cli", "label:good first issue"}
    delta = preference_delta_for_tags(tags, weights)
    assert 0 < delta <= PREFERENCE_MAX_BOOST
    assert delta <= 15

    # Plenty of not-interested history suppresses but never bans.
    skip_history = [_decision(i, "not_interested") for i in range(1, 8)]
    skip_weights = build_preference_weights(skip_history)
    suppress = preference_delta_for_tags(tags, skip_weights)
    assert -PREFERENCE_MAX_SUPPRESS <= suppress < 0
    assert suppress >= -20

    adj = apply_preference_weighting(70, key="acme/other#1", tags=tags, weights=skip_weights)
    assert adj.score == max(0, 70 + adj.delta)
    assert adj.score > 0  # soft ranking signal, not a hard exclusion

    # Unrelated tags get no nudge.
    assert preference_delta_for_tags({"lang:rust"}, weights) == 0


def test_exploration_allowance_is_bounded_and_ignores_preferences():
    # Deterministic hash share across a fixed key sample should sit near ~18%.
    keys = [f"repo/sample#{n}" for n in range(1, 501)]
    picks = [k for k in keys if exploration_fraction(k) < EXPLORATION_FRACTION]
    ratio = len(picks) / len(keys)
    assert 0.12 <= ratio <= 0.25, ratio
    assert 0.15 <= EXPLORATION_FRACTION <= 0.20

    skip_weights = build_preference_weights([_decision(i, "not_interested") for i in range(1, 7)])
    tags = {"lang:python", "topic:cli"}
    key = picks[0]
    adj = apply_preference_weighting(65, key=key, tags=tags, weights=skip_weights)
    assert adj.exploration is True
    assert adj.delta == 0
    assert adj.score == 67


async def test_scan_reports_preference_adjustments_and_exploration():
    pipeline, gh, llm, storage, _ = build_scenario()
    baseline = await pipeline.run_scan("scan-pref-base", ProfileRequest(skills=["Python"]))
    # Seed lots of done / not-interested signals so weights are active.
    for n in range(10, 18):
        await storage.set_feedback(
            "anonymous",
            FeedbackRequest(state="done", target_type="issue", issue=_ranked(n)),
        )
    for n in range(20, 27):
        await storage.set_feedback(
            "anonymous",
            FeedbackRequest(
                state="not_interested",
                target_type="issue",
                issue=_ranked(n, language="Rust", topics=["rust"]),
            ),
        )
    result = await pipeline.run_scan("scan-pref", ProfileRequest(skills=["Python"]))
    assert result.stats.preference_adjusted + result.stats.exploration_picks > 0
    for pick in result.top_picks:
        assert pick.base_score is not None
        assert -20 <= pick.preference_delta <= 15
        assert pick.fit_score == max(0, min(100, pick.base_score + pick.preference_delta + (2 if pick.exploration else 0)))
