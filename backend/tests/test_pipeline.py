import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from backend.config import Settings
from backend.db import Storage
from backend.github_client import GitHubNotFound, RepoDocs
from backend.llm_client import LLMClient, LLMError
from backend.pipeline import Pipeline, PipelineError
from backend.schemas import (
    ClosedPR,
    GamePlan,
    IssueCandidate,
    ProfileRequest,
    QueryPlan,
    RepoMeta,
    RepoScore,
    TriageResult,
    utcnow,
)
from backend.web_search import WebResult

NOW = utcnow()


def make_settings(**overrides):
    base = dict(
        max_repos_per_scan=10,
        max_issues_per_scan=20,
        max_issues_per_repo=5,
        max_game_plans=2,
        llm_max_concurrency=2,
        health_window_days=30,
        maintainer_reply_days=14,
        maintainer_min_replies=2,
        maintainer_sample_size=5,
        cache_ttl_hours=24,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


def repo_meta(full_name, *, pushed_days_ago=2, archived=False, stars=100, branch="main"):
    return RepoMeta(
        full_name=full_name,
        html_url=f"https://github.com/{full_name}",
        description=f"{full_name} description",
        stars=stars,
        forks=3,
        language="Python",
        topics=["cli"],
        pushed_at=NOW - timedelta(days=pushed_days_ago),
        license="MIT",
        default_branch=branch,
        archived=archived,
    )


def issue(full_name, number, *, assignees=(), title=None, body=None):
    return IssueCandidate(
        repo_full_name=full_name,
        number=number,
        title=title or f"Issue {number}",
        url=f"https://github.com/{full_name}/issues/{number}",
        labels=["good first issue"],
        body=f"Body for issue {number}" if body is None else body,
        author="reporter",
        assignees=list(assignees),
        comments_count=2,
        created_at=NOW - timedelta(days=5),
        updated_at=NOW - timedelta(days=1),
    )


def recent_comments():
    created = (NOW - timedelta(days=1)).isoformat()
    return [
        [{"author_association": "OWNER", "created_at": created, "user": {"login": "m", "type": "User"}}],
        [{"author_association": "MEMBER", "created_at": created, "user": {"login": "m2", "type": "User"}}],
    ]


def cross_ref_open_pr(number=99):
    return [
        {
            "event": "cross-referenced",
            "source": {"issue": {"number": number, "state": "open", "pull_request": {"url": "x"}, "title": "Fix", "html_url": f"https://github.com/x/y/pull/{number}"}},
        }
    ]


class FakeGitHub:
    def __init__(self):
        self.query_issues: dict[str, list[IssueCandidate]] = {}
        self.contains_issues: dict[str, list[IssueCandidate]] = {}
        self.repos: dict[str, RepoMeta] = {}
        self.docs: dict[str, RepoDocs] = {}
        self.maintainer: dict[str, list[list[dict]]] = {}
        self.timelines: dict[tuple[str, int], list[dict]] = {}
        self.trees: dict[str, list[str]] = {}
        self.files: dict[tuple[str, str], str] = {}
        self.user_repos: list[dict] = []
        self.missing_users: set[str] = set()
        self.search_calls: list[str] = []
        self.repo_search_calls: list[str] = []
        self.repo_search_results: list[RepoMeta] = []
        self.repo_calls: list[str] = []
        self.docs_calls: list[str] = []
        self.timeline_calls: list[tuple[str, int]] = []
        self.tree_calls: list[str] = []
        # Repo health / acceptance odds fakes.
        self.closed_pulls: dict[str, list[ClosedPR]] = {}
        self.open_prs: dict[str, int] = {}
        self.commits: dict[str, int] = {}
        self.beginner_issues: dict[str, list[IssueCandidate]] = {}
        self.open_pr_calls: list[str] = []
        self.closed_pr_calls: list[str] = []
        self.commit_calls: list[str] = []
        self.beginner_calls: list[str] = []
        self.readmes: dict[str, str] = {}
        self.readme_calls: list[str] = []

    async def get_user_repos(self, handle, max_pages=3):
        if handle in self.missing_users:
            raise GitHubNotFound("no such user")
        return self.user_repos

    async def get_readme(self, full_name):
        self.readme_calls.append(full_name)
        return self.readmes.get(full_name)

    async def search_repositories(self, query, per_page=30, sort="updated"):
        self.repo_search_calls.append(query)
        return list(self.repo_search_results[:per_page])

    async def count_open_pulls(self, full_name, cap=100):
        self.open_pr_calls.append(full_name)
        return min(self.open_prs.get(full_name, 0), cap)

    async def get_recent_closed_pulls(self, full_name, limit=10):
        self.closed_pr_calls.append(full_name)
        return list(self.closed_pulls.get(full_name, []))[:limit]

    async def count_recent_commits(self, full_name, since, cap=100):
        self.commit_calls.append(full_name)
        return min(self.commits.get(full_name, 10), cap)

    async def get_open_beginner_issues(self, full_name, labels=("good first issue", "help wanted"), per_page=100, body_limit=None):
        self.beginner_calls.append(full_name)
        return list(self.beginner_issues.get(full_name, []))[:per_page]

    async def search_issues(self, query, per_page=30, sort="updated"):
        self.search_calls.append(query)
        if query in self.query_issues:
            return list(self.query_issues[query])
        for needle, items in self.contains_issues.items():
            if needle in query:
                return list(items)
        return []

    async def get_repo(self, full_name):
        self.repo_calls.append(full_name)
        return self.repos.get(full_name)

    async def get_repo_docs(self, full_name):
        self.docs_calls.append(full_name)
        return self.docs.get(full_name, RepoDocs())

    async def collect_recent_issue_comments(self, full_name, sample_size=5):
        return self.maintainer.get(full_name, [])

    async def get_issue_timeline(self, full_name, number):
        self.timeline_calls.append((full_name, number))
        return self.timelines.get((full_name, number), [])

    async def get_repo_tree(self, full_name, branch, max_entries=120):
        self.tree_calls.append(full_name)
        return self.trees.get(full_name, [])[:max_entries]

    async def get_file_text(self, full_name, path):
        return self.files.get((full_name, path))


class FakeLLM:
    model = "fake-model"

    def __init__(self, *, scores=None, repo_scores=None, fail_queries=False, fail_numbers=(), fail_repo_scores=(), plans_fail=(), repo_queries=None, github_queries=None):
        self.calls = 0
        self.scores = scores or {}
        self.repo_scores = repo_scores or {}
        self.fail_queries = fail_queries
        self.fail_numbers = set(fail_numbers)
        self.fail_repo_scores = set(fail_repo_scores)
        self.plans_fail = set(plans_fail)
        self.repo_queries = list(repo_queries or [])
        self.github_queries = (
            list(github_queries)
            if github_queries is not None
            else ['is:issue is:open label:"good first issue" language:Python']
        )
        self.triage_calls: list[tuple[str, int]] = []
        self.repo_score_calls: list[str] = []
        self.plan_calls: list[tuple[str, int]] = []

    async def generate_queries(self, profile):
        self.calls += 1
        if self.fail_queries:
            raise LLMError("query generator down")
        return QueryPlan(
            repo_queries=self.repo_queries,
            github_queries=self.github_queries,
            web_queries=["new python cli github"],
        )

    async def score_repo(self, profile, repo, signals, starter_issues, **kwargs):
        self.calls += 1
        self.repo_score_calls.append(repo.full_name)
        if repo.full_name in self.fail_repo_scores:
            raise LLMError("repo score model timeout")
        value = self.repo_scores.get(repo.full_name, 65)
        if isinstance(value, tuple):
            score, why = value
        else:
            score, why = value, f"{repo.full_name} is a strong fit for your stack."
        return RepoScore(repo_fit_score=score, why_contribute=why)

    async def triage(self, profile, issue, repo):
        self.calls += 1
        self.triage_calls.append((repo.full_name, issue.number))
        if issue.number in self.fail_numbers:
            raise LLMError("model returned garbage twice")
        return TriageResult(
            fit_score=self.scores.get(issue.number, 60),
            summary=f"Summary for issue {issue.number}",
            skills_needed=["Python"],
            estimated_effort="1-3h",
            red_flags=[],
        )

    async def game_plan(self, profile, issue, repo, tree, contributing_path, docs_snippets):
        self.calls += 1
        self.plan_calls.append((repo.full_name, issue.number))
        if issue.number in self.plans_fail:
            raise LLMError("plan model timeout")
        return GamePlan(
            steps_markdown=f"1. Read {tree[0] if tree else 'README.md'}\n2. Run the tests",
            files_to_read=list(tree[:2]),
        )


class FakeWeb:
    name = "fake-web"

    def __init__(self, urls):
        self.urls = urls

    async def search(self, query, max_results=8):
        return [WebResult(title="result", url=url) for url in self.urls]


def build_scenario():
    gh = FakeGitHub()
    main_query = 'is:issue is:open label:"good first issue" language:Python'
    gh.repos = {
        "acme/alpha": repo_meta("acme/alpha", stars=100),
        "acme/beta": repo_meta("acme/beta", pushed_days_ago=90, stars=500),
        "acme/arch": repo_meta("acme/arch", archived=True, stars=300),
        "web/underrated": repo_meta("web/underrated", stars=50),
    }
    gh.query_issues = {
        main_query: [issue("acme/alpha", 1), issue("acme/alpha", 2, assignees=["someone"]), issue("acme/alpha", 3), issue("acme/alpha", 4), issue("acme/beta", 5), issue("acme/arch", 6)],
        'repo:web/underrated is:issue is:open no:assignee label:"good first issue"': [issue("web/underrated", 7)],
    }
    docs = RepoDocs(contributing_path="CONTRIBUTING.md", readme_text="# Demo\n## Installation\nnpm install\n## Contributing\nPRs welcome")
    for name in gh.repos:
        gh.docs[name] = docs
        gh.maintainer[name] = recent_comments()
    gh.timelines = {("acme/alpha", 3): cross_ref_open_pr(12)}
    gh.trees = {"acme/alpha": ["README.md", "src/app.py", "tests/test_app.py", "CONTRIBUTING.md"], "web/underrated": ["README.md", "lib/core.py"]}
    gh.files = {("acme/alpha", "CONTRIBUTING.md"): "Run pytest before opening a PR."}

    llm = FakeLLM(scores={1: 92, 4: 80, 7: 70})
    web = FakeWeb(["https://github.com/web/underrated", "https://github.com/acme/alpha"])
    settings = make_settings()
    storage = Storage(settings)
    pipeline = Pipeline(settings, github=gh, llm=llm, web_provider=web, storage=storage)
    return pipeline, gh, llm, storage, settings


async def test_full_scan_end_to_end():
    pipeline, gh, llm, storage, _ = build_scenario()
    events = []

    async def emit(event):
        events.append(event)

    result = await pipeline.run_scan("scan-1", ProfileRequest(handle="dev", skills=["Python"]), emit)

    assert result.scan_id == "scan-1"
    assert result.profile.source == "mixed"

    # Ranking: alpha (#1=92, #4=80, #2 assigned, #3 linked PR), web/underrated (#7=70)
    assert [r.repo.full_name for r in result.repos] == ["acme/alpha", "web/underrated"]
    assert [i.issue.number for i in result.repos[0].issues] == [1, 4]
    assert [i.issue.number for i in result.repos[1].issues] == [7]
    assert result.top_picks and [p.issue.number for p in result.top_picks] == [1, 4]
    assert result.repos[0].best_score == 92

    # Only passing issues were sent to the LLM, one issue per call.
    assert llm.triage_calls == [("acme/alpha", 1), ("acme/alpha", 4), ("web/underrated", 7)]
    # Game plans only for the top picks, in ranked order.
    assert llm.plan_calls == [("acme/alpha", 1), ("acme/alpha", 4)]
    assert result.top_picks[0].game_plan is not None
    assert result.top_picks[0].game_plan.files_to_read == ["README.md", "src/app.py"]
    assert all(p.game_plan is None for repo in result.repos for p in repo.issues if p.issue.number == 7)

    # Deterministic rejections are reported with reasons.
    stats = result.stats
    assert stats.discovered_issues == 7
    assert stats.unique_repos == 4
    # Web results mention both web/underrated and acme/alpha; alpha is deduped and not re-fetched.
    assert stats.web_repos_found == 2
    assert stats.issues_checked == 7
    assert stats.issues_passed_filters == 3
    assert stats.issues_scored == 3
    assert stats.scoring_failures == 0
    assert stats.rejection_counts == {"already_assigned": 1, "linked_open_pr": 1, "stale_repo": 1, "archived_repo": 1}
    assert stats.repos_scored == 2
    assert stats.repo_scoring_fallbacks == 0
    assert stats.llm_calls == 8  # 1 query gen + 2 repo scores + 3 triage + 2 game plans
    assert stats.duration_seconds >= 0

    # Best-repos view groups starter issues per repo with repo-level signals.
    assert [r.full_name for r in result.top_repos] == ["acme/alpha", "web/underrated"]
    alpha_top = result.top_repos[0]
    assert alpha_top.repo_fit_score > 0
    assert alpha_top.why_contribute
    assert alpha_top.stars == 100 and alpha_top.maintainer_speed in {"fast", "moderate", "slow", "unknown"}
    assert alpha_top.has_contributing and alpha_top.contributing_path == "CONTRIBUTING.md"
    assert alpha_top.contributing_excerpt == "Run pytest before opening a PR."
    assert [i.issue.number for i in alpha_top.starter_issues] == [1, 4]
    assert len(alpha_top.starter_issues) <= 3
    # One repo-scoring call per surviving repo, in deterministic priority order.
    assert sorted(llm.repo_score_calls) == ["acme/alpha", "web/underrated"]

    # Progress events arrive in stage order and include per-issue scores.
    started = [e.stage for e in events if e.type == "stage_started"]
    assert started == ["profile", "discovery", "filtering", "repo_scoring", "scoring", "game_plans"]
    repo_scored_events = [e for e in events if e.type == "repo_scored"]
    assert len(repo_scored_events) == 2
    assert {e.data["repo_fit_score"] for e in repo_scored_events} == {r.repo_fit_score for r in result.top_repos}
    scored_events = [e for e in events if e.type == "issue_scored"]
    assert len(scored_events) == 3
    assert {e.data["fit_score"] for e in scored_events} == {92, 80, 70}
    assert result.warnings == []

    # Scan history round-trips through storage (including top_repos).
    await storage.save_scan("client-1", result)
    stored = await storage.get_scan("client-1", "scan-1")
    assert stored.stats.issues_scored == 3
    assert [r.full_name for r in stored.top_repos] == ["acme/alpha", "web/underrated"]
    assert stored.top_repos[0].starter_issues[0].issue.number == 1
    history = await storage.list_scans("client-1")
    assert history[0].scan_id == "scan-1" and history[0].top_score == 92 and history[0].issue_count == 3


async def test_second_run_reuses_repo_cache():
    pipeline, gh, llm, _, _ = build_scenario()
    await pipeline.run_scan("scan-1", ProfileRequest(skills=["Python"]))
    assert len(gh.repo_calls) == 4
    assert len(gh.docs_calls) == 4
    assert len(gh.tree_calls) == 4

    assert len(gh.closed_pr_calls) == 4 and len(gh.commit_calls) == 4 and len(gh.open_pr_calls) == 4
    assert len(gh.beginner_calls) == 4

    await pipeline.run_scan("scan-2", ProfileRequest(skills=["Python"]))
    assert len(gh.repo_calls) == 4, "repo metadata should come from the TTL cache on the second run"
    assert len(gh.docs_calls) == 4
    # Repo health signals are cached together with the metadata/docs.
    assert len(gh.closed_pr_calls) == 4
    assert len(gh.commit_calls) == 4
    assert len(gh.open_pr_calls) == 4
    assert len(gh.beginner_calls) == 4
    # File trees are cached with repo context now (needed for CI/test scoring),
    # so the second run does not refetch them.
    assert len(gh.tree_calls) == 4


async def test_query_generation_failure_uses_fallback_templates():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None  # isolate fallback query generation from web discovery
    llm.fail_queries = True
    gh.contains_issues = {"language:Python": [issue("acme/alpha", 1)]}
    events = []

    async def emit(event):
        events.append(event)

    result = await pipeline.run_scan("scan-fb", ProfileRequest(skills=["Python"]), emit)
    assert result.stats.issues_scored == 1
    assert any("built-in search templates" in w for w in result.warnings)
    assert any("fallback" in e.message for e in events if e.stage == "discovery")
    assert all("is:issue" in q and "is:open" in q for q in result.github_queries)


async def test_partial_scoring_failure_falls_back_deterministically():
    pipeline, gh, llm, _, _ = build_scenario()
    llm.fail_numbers = {4}
    result = await pipeline.run_scan("scan-partial", ProfileRequest(skills=["Python"]))
    assert result.stats.issues_scored == 3
    assert result.stats.scoring_failures == 1
    assert result.stats.deterministic_issues == 1
    assert any("1 of 3 issue(s) could not be scored" in w for w in result.warnings)
    assert any("deterministic fallback" in w for w in result.warnings)
    assert result.top_picks[0].issue.number == 1
    fallback = next(p for p in result.top_picks if p.issue.number == 4)
    assert fallback.deterministic is True and fallback.game_plan is not None
    assert result.mode == "hybrid" and result.mode_reason


async def test_all_issue_scoring_failures_fall_back_deterministically():
    pipeline, gh, llm, _, _ = build_scenario()
    llm.fail_numbers = {1, 4, 7}
    # Even a fully dead model endpoint must not abort the scan.
    llm.fail_queries = True
    llm.fail_repo_scores = {"acme/alpha", "web/underrated"}
    llm.plans_fail = {1, 4, 7}
    result = await pipeline.run_scan("scan-bad", ProfileRequest(skills=["Python"]))
    assert result.stats.issues_scored >= 1
    assert result.stats.scoring_failures == result.stats.issues_scored
    assert result.stats.deterministic_issues == result.stats.issues_scored
    assert result.stats.repos_scored >= 1
    assert result.stats.deterministic_repos == result.stats.repos_scored
    assert result.mode == "deterministic"
    assert "deterministic" in (result.mode_reason or "").lower()
    assert result.top_picks
    assert all(pick.deterministic for pick in result.top_picks)
    assert all(pick.fit_score > 0 for pick in result.top_picks)
    assert all(pick.game_plan is not None for pick in result.top_picks)
    assert any("built-in search templates" in w for w in result.warnings)


async def test_no_passing_issues_returns_empty_result_without_scoring():
    pipeline, gh, llm, _, _ = build_scenario()
    gh.query_issues = {'is:issue is:open label:"good first issue" language:Python': [issue("acme/alpha", 2, assignees=["someone"])]}
    gh.trees = {}
    events = []

    async def emit(event):
        events.append(event)

    result = await pipeline.run_scan("scan-empty", ProfileRequest(skills=["Python"]), emit)
    assert result.repos == [] and result.top_picks == []
    assert result.stats.issues_scored == 0
    assert llm.triage_calls == []
    assert llm.plan_calls == []
    assert any("No issues passed the health filters" in e.message for e in events)


async def test_game_plan_failure_falls_back_to_deterministic_plan():
    pipeline, gh, llm, _, _ = build_scenario()
    llm.plans_fail = {1}
    result = await pipeline.run_scan("scan-plan-fail", ProfileRequest(skills=["Python"]))
    assert result.top_picks[0].issue.number == 1
    # The failed AI plan falls back to a deterministic plan built from the file tree.
    fallback_plan = result.top_picks[0].game_plan
    assert fallback_plan is not None
    assert "Read `CONTRIBUTING.md`" in fallback_plan.steps_markdown
    assert result.top_picks[1].game_plan is not None
    assert any("fell back to deterministic steps" in w for w in result.warnings)
    assert result.mode == "hybrid"


async def test_web_repos_are_capped_and_deduped():
    pipeline, gh, llm, _, _ = build_scenario()
    events = []

    async def emit(event):
        events.append(event)

    # Alpha is already found by GitHub search; only web/underrated should be added via web.
    result = await pipeline.run_scan("scan-web", ProfileRequest(skills=["Python"]), emit)
    assert result.stats.unique_repos == 4
    assert result.stats.web_repos_found == 2  # alpha is also mentioned on the web but already known
    web_progress = [e for e in events if e.data.get("web_repos_with_issues") is not None]
    assert web_progress and web_progress[0].data["web_repos_with_issues"] == 1
    assert "web/underrated" in [r.repo.full_name for r in result.repos]


# ---------------------------------------------------------------------------
# Repo-first discovery, star policy, repo health, and repo-level scoring
# ---------------------------------------------------------------------------


def closed_pr(number, *, hours=6.0, merged=True, association="CONTRIBUTOR", is_bot=False):
    created = NOW - timedelta(days=10 - (number % 5))
    ended = created + timedelta(hours=hours)
    return ClosedPR(
        number=number,
        created_at=created,
        closed_at=ended,
        merged_at=ended if merged else None,
        author=f"user{number}",
        author_association=association,
        is_bot=is_bot,
    )


def wire_repo(gh, name, *, stars=300, **meta_kwargs):
    repo = repo_meta(name, stars=stars, **meta_kwargs)
    gh.repos[name] = repo
    gh.docs[name] = RepoDocs(
        contributing_path="CONTRIBUTING.md",
        readme_text="# Demo\n## Installation\npip install demo",
    )
    gh.maintainer[name] = recent_comments()
    gh.files[(name, "CONTRIBUTING.md")] = "Run the tests before opening a PR."
    gh.trees[name] = ["README.md", "src/app.py", "CONTRIBUTING.md"]
    return repo


async def test_repo_first_discovery_searches_repos_then_fetches_beginner_issues():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    main_query = 'is:issue is:open label:"good first issue" language:Python'
    gh.query_issues = {}
    llm.repo_queries = ["language:Python"]
    small = repo_meta("repo/small", stars=320)
    gh.repo_search_results = [small]
    gh.docs["repo/small"] = RepoDocs(contributing_path="CONTRIBUTING.md", readme_text="# Small\n## Install\npip install small")
    gh.maintainer["repo/small"] = recent_comments()
    gh.files[("repo/small", "CONTRIBUTING.md")] = "Run the tests before opening a PR."
    gh.beginner_issues["repo/small"] = [issue("repo/small", 11), issue("repo/small", 12)]
    gh.trees["repo/small"] = ["README.md", "small/core.py"]

    result = await pipeline.run_scan("scan-repo-first", ProfileRequest(skills=["Python"]))

    assert len(gh.repo_search_calls) == 1
    sent = gh.repo_search_calls[0]
    assert "language:Python" in sent
    assert "stars:50..5000" in sent
    assert "archived:false" in sent and "pushed:>" in sent
    # Repo-search hit metadata came from the search response, not a get_repo call.
    assert "repo/small" not in gh.repo_calls
    assert result.stats.discovered_issues == 2
    assert [r.repo.full_name for r in result.repos] == ["repo/small"]
    assert result.top_repos and result.top_repos[0].full_name == "repo/small"
    assert result.top_repos[0].open_beginner_issues_count == 2
    assert [i.issue.number for i in result.top_repos[0].starter_issues] == [11, 12]
    assert result.top_repos[0].contributing_path == "CONTRIBUTING.md"
    assert result.top_repos[0].contributing_excerpt == "Run the tests before opening a PR."
    assert llm.triage_calls == [("repo/small", 11), ("repo/small", 12)]


async def test_profile_fit_spends_the_repo_budget_on_the_contributors_stack():
    """With a budget of one repo, the stack-matched repo beats a metadata-favoured off-stack one.

    The off-stack repo is smaller (a stronger star-band bonus) so it would win on
    metadata alone; only the profile-fit term lets the matching repo through.
    """
    settings = make_settings(max_repos_per_scan=1)
    gh = FakeGitHub()
    llm = FakeLLM(scores={21: 70, 31: 70})
    pipeline = Pipeline(settings, github=gh, llm=llm, web_provider=None, storage=Storage(settings))
    llm.repo_queries = ["language:Python", "language:Go"]

    off_stack = wire_repo(gh, "tiny/go", stars=300)
    off_stack.language = "Go"
    off_stack.description = "A small Go helper"
    matching = wire_repo(gh, "mature/py", stars=4000)
    matching.language = "Python"
    matching.description = "A Python helper library"
    gh.repo_search_results = [off_stack, matching]
    gh.beginner_issues["tiny/go"] = [issue("tiny/go", 21)]
    gh.beginner_issues["mature/py"] = [issue("mature/py", 31)]

    result = await pipeline.run_scan("scan-profile-fit", ProfileRequest(skills=["Python"]))

    assert [entry.full_name for entry in result.top_repos] == ["mature/py"]


async def test_issue_queries_are_normalized_before_github_search():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    llm.github_queries = [
        "is:issue is:open label:good first issue language:Python pushed:>2026-11-24",
        "is:issue is:open label:help wanted language:Python pushed:>2026-11-24",
    ]
    gh.query_issues = {}

    result = await pipeline.run_scan("scan-query-norm", ProfileRequest(skills=["Python"]))

    assert gh.search_calls == [
        'is:issue is:open label:"good first issue" language:Python updated:>2026-11-24',
        'is:issue is:open label:"help wanted" language:Python updated:>2026-11-24',
    ]
    assert result.stats.discovered_issues == 0


async def test_star_policy_filters_tiny_and_mega_repos_by_default():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    main_query = 'is:issue is:open label:"good first issue" language:Python'
    tiny = wire_repo(gh, "star/tiny", stars=49)
    small = wire_repo(gh, "star/small", stars=50)
    mid = wire_repo(gh, "star/mid", stars=5001)
    mega = wire_repo(gh, "star/mega", stars=20000)
    assert tiny and small and mid and mega
    gh.query_issues = {
        main_query: [issue("star/tiny", 1), issue("star/small", 2), issue("star/mid", 3), issue("star/mega", 4)]
    }
    gh.trees = {}

    result = await pipeline.run_scan("scan-stars", ProfileRequest(skills=["Python"]))

    assert {r.full_name for r in result.top_repos} == {"star/small", "star/mid"}
    assert "star/tiny" not in {r.full_name for r in result.top_repos}
    assert "star/mega" not in {r.full_name for r in result.top_repos}
    assert result.stats.rejection_counts == {"below_star_minimum": 1, "mega_repo_excluded": 1}
    assert result.stats.issues_checked == 2
    assert sorted(n for _, n in llm.triage_calls) == [2, 3]
    # Smaller sweet-spot repo outranks the 5k-20k repo.
    assert result.top_repos[0].full_name == "star/small"


async def test_include_mega_repos_and_max_stars_override_default_star_policy():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    main_query = 'is:issue is:open label:"good first issue" language:Python'
    wire_repo(gh, "star/tiny", stars=49)
    wire_repo(gh, "star/small", stars=300)
    wire_repo(gh, "star/mid", stars=5001)
    wire_repo(gh, "star/mega", stars=20000)
    gh.query_issues = {
        main_query: [issue("star/tiny", 1), issue("star/small", 2), issue("star/mid", 3), issue("star/mega", 4)]
    }
    gh.trees = {}

    included = await pipeline.run_scan(
        "scan-mega", ProfileRequest(skills=["Python"], include_mega_repos=True)
    )
    names = {r.full_name for r in included.top_repos}
    assert names == {"star/small", "star/mid", "star/mega"}
    assert included.stats.rejection_counts == {"below_star_minimum": 1}
    assert included.top_repos[-1].full_name == "star/mega"  # penalized, still allowed

    capped = await pipeline.run_scan(
        "scan-cap", ProfileRequest(skills=["Python"], max_stars=3000, include_mega_repos=True)
    )
    assert {r.full_name for r in capped.top_repos} == {"star/small"}
    assert capped.stats.rejection_counts == {"below_star_minimum": 1, "above_max_stars": 2}


async def test_repo_search_queries_use_explicit_max_stars_and_mega_toggle():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    gh.query_issues = {}
    gh.beginner_issues = {}
    llm.repo_queries = ["language:Rust"]

    await pipeline.run_scan("scan-q1", ProfileRequest(skills=["Python"], max_stars=1200))
    assert "stars:50..1200" in gh.repo_search_calls[-1]

    await pipeline.run_scan(
        "scan-q2", ProfileRequest(skills=["Python"], max_stars=25000, include_mega_repos=True)
    )
    assert "stars:50..25000" in gh.repo_search_calls[-1]

    await pipeline.run_scan("scan-q3", ProfileRequest(skills=["Python"], include_mega_repos=True))
    assert "stars:>=50" in gh.repo_search_calls[-1]


async def test_pr_acceptance_odds_signals_reach_top_repo():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    main_query = 'is:issue is:open label:"good first issue" language:Python'
    wire_repo(gh, "acme/fast", stars=420)
    gh.query_issues = {main_query: [issue("acme/fast", 1)]}
    # 10 closed PRs: 8 merged, 6 of the merged from outside contributors; 4h..?
    gh.closed_pulls["acme/fast"] = [
        closed_pr(1, hours=2, association="CONTRIBUTOR"),
        closed_pr(2, hours=4, association="FIRST_TIME_CONTRIBUTOR"),
        closed_pr(3, hours=6, association="NONE"),
        closed_pr(4, hours=8, association="NONE"),
        closed_pr(5, hours=10, association="CONTRIBUTOR"),
        closed_pr(6, hours=12, association="FIRST_TIME_CONTRIBUTOR"),
        closed_pr(7, hours=14, association="OWNER"),
        closed_pr(8, hours=16, association="MEMBER"),
        closed_pr(9, hours=20, merged=False, association="NONE"),
        closed_pr(10, hours=22, merged=False, association="NONE"),
    ]
    gh.open_prs["acme/fast"] = 12
    gh.commits["acme/fast"] = 15
    gh.beginner_issues["acme/fast"] = [issue("acme/fast", 1), issue("acme/fast", 2), issue("acme/fast", 3)]
    gh.trees = {}

    result = await pipeline.run_scan("scan-odds", ProfileRequest(skills=["Python"]))
    top = result.top_repos[0]
    assert top.full_name == "acme/fast"
    assert top.stars == 420
    assert top.last_pushed_at is not None
    assert top.closed_prs_sampled == 10 and top.merged_prs_sampled == 8 and top.outside_merged_prs == 6
    assert top.median_merge_hours == 11.0
    assert top.maintainer_speed == "fast"
    assert top.first_time_friendliness == 0.75
    assert top.commits_last_30d == 15
    assert top.open_prs == 12
    assert top.has_contributing and top.contributing_path == "CONTRIBUTING.md"
    assert top.open_beginner_issues_count == 3
    assert top.why_contribute and top.repo_fit_score > 0
    # Signals are fetched once per surviving repo.
    assert gh.closed_pr_calls == ["acme/fast"]


async def test_congested_pr_backlog_rejects_repo():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    main_query = 'is:issue is:open label:"good first issue" language:Python'
    wire_repo(gh, "acme/congested", stars=300)
    gh.query_issues = {main_query: [issue("acme/congested", 1)]}
    gh.open_prs["acme/congested"] = 100

    result = await pipeline.run_scan("scan-backlog", ProfileRequest(skills=["Python"]))
    assert result.repos == [] and result.top_repos == [] and result.top_picks == []
    assert result.stats.rejection_counts == {"pr_backlog_congested": 1}
    assert llm.repo_score_calls == [] and llm.triage_calls == []


async def test_repo_fit_score_boosts_small_fast_repo_over_larger_slow_repo():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    main_query = 'is:issue is:open label:"good first issue" language:Python'
    wire_repo(gh, "zeta/small", stars=300)
    wire_repo(gh, "alpha/large", stars=9000)
    gh.query_issues = {main_query: [issue("zeta/small", 1), issue("alpha/large", 2)]}
    gh.open_prs["zeta/small"] = 4
    gh.open_prs["alpha/large"] = 60
    gh.commits["zeta/small"] = 25
    gh.commits["alpha/large"] = 0
    gh.closed_pulls["zeta/small"] = [closed_pr(i, hours=2, association="CONTRIBUTOR") for i in range(1, 11)]
    gh.closed_pulls["alpha/large"] = [closed_pr(i, hours=400, association="OWNER") for i in range(1, 11)]
    gh.trees = {}
    llm.repo_scores = {"zeta/small": (70, "Small fast repo."), "alpha/large": (70, "Large slow repo.")}
    llm.scores = {1: 80, 2: 80}  # equal issue fit -> repo fit breaks the tie

    result = await pipeline.run_scan("scan-repo-fit", ProfileRequest(skills=["Python"]))
    assert [r.full_name for r in result.top_repos] == ["zeta/small", "alpha/large"]
    small, large = result.top_repos
    assert small.repo_fit_score == 90  # 70 + clamped +20
    assert large.repo_fit_score == 50  # 70 + clamped -20
    assert small.maintainer_speed == "fast" and large.maintainer_speed == "slow"
    assert small.first_time_friendliness == 1.0 and large.first_time_friendliness == 0.0
    assert [r.repo.full_name for r in result.repos] == ["zeta/small", "alpha/large"]
    # Equal issue scores: higher repo_fit_score wins the top pick.
    assert [p.issue.number for p in result.top_picks] == [1, 2]


async def test_repo_scoring_failure_falls_back_to_heuristic_without_aborting_scan():
    pipeline, gh, llm, _, _ = build_scenario()
    llm.fail_repo_scores = {"acme/alpha"}
    events = []

    async def emit(event):
        events.append(event)

    result = await pipeline.run_scan("scan-repo-fallback", ProfileRequest(skills=["Python"]), emit)
    assert result.stats.repos_scored == 2
    assert result.stats.repo_scoring_fallbacks == 1
    assert result.stats.issues_scored == 3
    fallback = next(r for r in result.top_repos if r.full_name == "acme/alpha")
    assert fallback.why_contribute
    assert "acme/alpha" in fallback.why_contribute and "stars" in fallback.why_contribute
    assert fallback.repo_fit_score == 73  # neutral 55 + deterministic signals (18 incl. test suite)
    scored_events = {e.data["repo_full_name"]: e for e in events if e.type == "repo_scored"}
    assert scored_events["acme/alpha"].data["fallback"] is True
    assert scored_events["web/underrated"].data["fallback"] is False
    assert any("fell back to heuristic" in w for w in result.warnings)


async def test_top_repo_keeps_only_top_three_starter_issues_but_scores_all():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    main_query = 'is:issue is:open label:"good first issue" language:Python'
    wire_repo(gh, "acme/many", stars=250)
    numbers = [1, 2, 3, 4, 5]
    gh.query_issues = {main_query: [issue("acme/many", n) for n in numbers]}
    gh.beginner_issues["acme/many"] = [issue("acme/many", n) for n in numbers]
    gh.trees = {}
    # Issue #5 fails AI scoring, gets a deterministic fallback score, and is
    # still ranked alongside the four AI-scored issues.
    llm.scores = {1: 61, 2: 95, 3: 70, 4: 88, 5: 99}
    llm.fail_numbers = {5}

    result = await pipeline.run_scan("scan-many", ProfileRequest(skills=["Python"]))
    assert result.stats.issues_scored == 5
    assert result.stats.deterministic_issues == 1
    assert len(result.repos) == 1 and len(result.repos[0].issues) == 5
    top = result.top_repos[0]
    assert len(top.starter_issues) == 3
    assert [i.issue.number for i in top.starter_issues][:2] == [2, 4]  # top scored first
    assert top.starter_issues[2].issue.number in {3, 5}
    assert top.open_beginner_issues_count == 5
    assert llm.repo_score_calls == ["acme/many"]


async def test_build_profile_combines_handle_and_manual_skills():
    pipeline, gh, _, _, _ = build_scenario()
    gh.user_repos = [
        {"name": "tool", "language": "Python", "pushed_at": NOW.isoformat(), "topics": ["fastapi"], "fork": False, "archived": False, "stargazers_count": 4}
    ]
    profile = await pipeline.build_profile(ProfileRequest(handle="@dev", skills=["React"]))
    assert profile.handle == "dev"
    assert profile.skills == ["React", "Python", "FastAPI"]
    assert profile.source == "mixed"

    with pytest.raises(PipelineError, match="valid GitHub username"):
        await pipeline.build_profile(ProfileRequest(handle="not a handle", skills=["Python"]))
    with pytest.raises(PipelineError, match="No skills found"):
        await pipeline.build_profile(ProfileRequest())

    gh.missing_users = {"ghost"}
    with pytest.raises(PipelineError, match="was not found"):
        await pipeline.build_profile(ProfileRequest(handle="ghost"))
    profile = await pipeline.build_profile(ProfileRequest(handle="ghost", skills=["Python"]))
    assert profile.note and "ghost" in profile.note
    assert profile.skills == ["Python"]


# ---------------------------------------------------------------------------
# Niche/domain focus, busywork filtering, and live AI trace
# ---------------------------------------------------------------------------


def wire_busywork_issues(gh):
    wire_repo(gh, "acme/tasks", stars=300)
    main_query = 'is:issue is:open label:"good first issue" language:Python'
    issues = [
        issue("acme/tasks", 1, title="Fix crash when loading empty config", body="The CLI crashes with a traceback."),
        issue("acme/tasks", 2, title="Fix typo in README", body="Typo."),
        issue("acme/tasks", 3, title="Add French translation to docs", body="Translate the README."),
        issue("acme/tasks", 4, title="Bump version to 2.0.0", body=""),
        issue("acme/tasks", 5, title="Good first issue", body=""),
    ]
    gh.query_issues = {main_query: list(issues)}
    gh.beginner_issues["acme/tasks"] = list(issues)
    gh.trees = {}
    return main_query


async def test_busywork_issues_are_skipped_by_default_and_included_on_opt_in():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    wire_busywork_issues(gh)

    result = await pipeline.run_scan("scan-busy", ProfileRequest(skills=["Python"]))
    assert sorted(n for _, n in llm.triage_calls) == [1]
    assert result.stats.issues_passed_filters == 1
    assert result.stats.rejection_counts == {
        "busywork_docs_typo": 1,
        "busywork_translation": 1,
        "busywork_version_bump": 1,
        "busywork_meta_ticket": 1,
    }

    pipeline2, gh2, llm2, _, _ = build_scenario()
    pipeline2.web_provider = None
    wire_busywork_issues(gh2)
    included = await pipeline2.run_scan(
        "scan-busy-opt-in", ProfileRequest(skills=["Python"], include_busywork=True)
    )
    assert sorted(n for _, n in llm2.triage_calls) == [1, 2, 3, 4, 5]
    assert included.stats.rejection_counts == {}
    assert included.stats.issues_passed_filters == 5

    # Asking for documentation/translation work in the niche text is an opt-in too.
    pipeline3, gh3, llm3, _, _ = build_scenario()
    pipeline3.web_provider = None
    wire_busywork_issues(gh3)
    niche_run = await pipeline3.run_scan(
        "scan-busy-niche", ProfileRequest(skills=["Python"], niche="documentation and translations")
    )
    assert sorted(n for _, n in llm3.triage_calls) == [1, 2, 3, 4, 5]
    assert niche_run.stats.rejection_counts == {}


async def test_niche_fallback_queries_steer_repo_and_issue_discovery():
    pipeline, gh, llm, _, _ = build_scenario()
    pipeline.web_provider = None
    llm.fail_queries = True

    result = await pipeline.run_scan(
        "scan-niche-queries", ProfileRequest(handle="dev", skills=["Python"], niche="CLI tools")
    )

    assert result.profile.niche == "CLI tools"
    assert "CLI tools" in result.profile.domains
    assert "cli" in result.profile.domain_topics
    assert any("topic:cli" in query for query in gh.repo_search_calls)
    joined_issue_queries = " ".join(result.github_queries).lower()
    assert "cli" in joined_issue_queries
    assert any("cli" in query.lower() for query in result.web_queries)


async def test_build_profile_uses_readmes_for_domain_inference_and_allows_niche_only():
    pipeline, gh, _, _, _ = build_scenario()
    gh.user_repos = [
        {
            "name": "perf",
            "full_name": "dev/perf",
            "description": "Misc utilities",
            "language": "Python",
            "pushed_at": NOW.isoformat(),
            "topics": [],
            "fork": False,
            "archived": False,
            "stargazers_count": 12,
        }
    ]
    gh.readmes["dev/perf"] = "# Speed audit\nCheck Core Web Vitals and bundle size."

    profile = await pipeline.build_profile(ProfileRequest(handle="dev", niche="Self-hosted"))
    assert gh.readme_calls == ["dev/perf"]
    assert profile.niche == "Self-hosted"
    assert profile.domains[0] == "Self-hosted"
    assert "Web performance" in profile.domains

    niche_only = await pipeline.build_profile(ProfileRequest(niche="CLI tools"))
    assert niche_only.skills == []
    assert niche_only.domains == ["CLI tools"]
    assert niche_only.niche == "CLI tools"


class PromptAwareCompletions:
    """Real LLMClient transport adapter that answers each micro-agent prompt."""

    def __init__(self):
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        system = kwargs["messages"][0]["content"]
        if "repo_queries" in system:
            content = {
                "repo_queries": ["language:Python"],
                "github_queries": ['is:issue is:open label:"good first issue" language:Python'],
                "web_queries": [],
            }
        elif "repo_fit_score" in system:
            content = {"repo_fit_score": 70, "why_contribute": "Good fit."}
        elif "steps_markdown" in system:
            content = {"steps_markdown": "1. Read README.md\n2. Run tests", "files_to_read": ["README.md"]}
        else:
            content = {
                "fit_score": 70,
                "summary": "Good issue.",
                "skills_needed": ["Python"],
                "estimated_effort": "1-3h",
                "red_flags": [],
            }
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(content)))],
            usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, total_tokens=30),
        )


class PromptAwareOpenAI:
    def __init__(self):
        self.completions = PromptAwareCompletions()
        self.chat = SimpleNamespace(completions=self.completions)


async def test_scan_emits_live_llm_trace_events_and_stores_trace():
    pipeline, _gh, _fake_llm, storage, settings = build_scenario()
    fake_openai = PromptAwareOpenAI()
    pipeline.llm = LLMClient(settings, client=fake_openai)
    events = []

    async def emit(event):
        events.append(event)

    result = await pipeline.run_scan("scan-trace", ProfileRequest(skills=["Python"]), emit)

    steps = [trace.step for trace in result.trace]
    assert steps.count("query_gen") == 1
    assert steps.count("repo_scoring") == 2
    assert steps.count("issue_scoring") == 3
    assert steps.count("game_plan") == 2
    assert len(result.trace) == 8
    assert result.stats.llm_calls == 8
    assert result.trace[0].step == "query_gen" and result.trace[0].target is None
    assert {t.target for t in result.trace if t.step == "repo_scoring"} == {"acme/alpha", "web/underrated"}
    assert {t.target for t in result.trace if t.step == "issue_scoring"} == {
        "acme/alpha#1",
        "acme/alpha#4",
        "web/underrated#7",
    }
    assert all(t.status == "ok" and t.total_tokens == 30 for t in result.trace)
    assert all(t.messages and t.raw_response for t in result.trace)
    assert all(len(t.messages) == 2 for t in result.trace)

    trace_events = [event for event in events if event.type == "llm_trace"]
    assert len(trace_events) == 8
    assert [event.data["step"] for event in trace_events] == steps
    assert trace_events[0].data["raw_response"] == result.trace[0].raw_response
    # Traces are emitted live: the query-gen trace arrives before later stages start.
    filtering_index = next(i for i, event in enumerate(events) if event.type == "stage_started" and event.stage == "filtering")
    query_trace_index = next(i for i, event in enumerate(events) if event.type == "llm_trace")
    assert query_trace_index < filtering_index

    await storage.save_scan("client-trace", result)
    stored = await storage.get_scan("client-trace", "scan-trace")
    assert stored is not None
    assert [trace.step for trace in stored.trace] == steps
    assert stored.trace[0].raw_response == result.trace[0].raw_response
    assert stored.trace[0].messages == result.trace[0].messages
