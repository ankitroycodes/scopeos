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

from backend.deterministic import (
    deterministic_game_plan,
    deterministic_issue_fit_score,
    deterministic_repo_fit_score,
    deterministic_triage,
)
from backend.llm_client import LLMClient, LLMError
from backend.pipeline import Pipeline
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
    assert result.stats.llm_calls == 0
    assert result.stats.deterministic_issues == result.stats.issues_scored >= 1
    assert result.stats.deterministic_repos == result.stats.repos_scored >= 1
    assert result.top_picks
    assert all(pick.deterministic for pick in result.top_picks)
    assert all(pick.game_plan is not None for pick in result.top_picks)
    assert any("built-in search templates" in w for w in result.warnings)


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
