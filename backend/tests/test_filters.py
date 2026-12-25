from datetime import datetime, timedelta, timezone

import pytest

from backend.filters import (
    allows_busywork,
    check_docs_present,
    check_maintainer_activity,
    check_no_linked_open_pr,
    check_pr_backlog,
    check_repo_fresh,
    check_unassigned,
    classify_busywork,
    evaluate_issue,
    evaluate_repo_rules,
    has_setup_guide,
)
from backend.schemas import IssueCandidate, RepoMeta

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def make_issue(**overrides) -> IssueCandidate:
    data = dict(
        repo_full_name="acme/demo",
        number=1,
        title="Fix typo in README",
        url="https://github.com/acme/demo/issues/1",
        body="There is a typo.",
        assignees=[],
    )
    data.update(overrides)
    return IssueCandidate(**data)


def make_repo(**overrides) -> RepoMeta:
    data = dict(
        full_name="acme/demo",
        html_url="https://github.com/acme/demo",
        stars=120,
        pushed_at=NOW - timedelta(days=3),
    )
    data.update(overrides)
    return RepoMeta(**data)


def comment(association="OWNER", days_ago=2, user_type="User", login="maintainer"):
    return {
        "author_association": association,
        "created_at": (NOW - timedelta(days=days_ago)).isoformat(),
        "user": {"login": login, "type": user_type},
    }


# ---------------------------------------------------------------------------
# repo_fresh
# ---------------------------------------------------------------------------


def test_fresh_repo_passes():
    rule = check_repo_fresh(NOW - timedelta(days=5), NOW, window_days=30)
    assert rule.passed
    assert rule.reason_code == "repo_fresh"


def test_exactly_thirty_days_is_still_fresh():
    rule = check_repo_fresh(NOW - timedelta(days=30), NOW, window_days=30)
    assert rule.passed


def test_stale_repo_fails():
    rule = check_repo_fresh(NOW - timedelta(days=31), NOW, window_days=30)
    assert not rule.passed
    assert rule.reason_code == "stale_repo"


def test_missing_push_date_fails_as_unknown():
    rule = check_repo_fresh(None, NOW)
    assert not rule.passed
    assert rule.reason_code == "stale_unknown"


def test_naive_datetime_is_treated_as_utc():
    naive = (NOW - timedelta(days=60)).replace(tzinfo=None)
    rule = check_repo_fresh(naive, NOW)
    assert not rule.passed
    assert rule.reason_code == "stale_repo"


# ---------------------------------------------------------------------------
# unassigned & linked PR
# ---------------------------------------------------------------------------


def test_unassigned_issue_passes():
    assert check_unassigned(make_issue()).passed


def test_assigned_issue_fails():
    rule = check_unassigned(make_issue(assignees=["alice", "bob"]))
    assert not rule.passed
    assert rule.reason_code == "already_assigned"
    assert "@alice" in rule.detail and "@bob" in rule.detail


def test_no_linked_pr_passes():
    rule = check_no_linked_open_pr([])
    assert rule.passed
    assert rule.reason_code == "no_linked_pr"


def test_linked_open_pr_fails():
    rule = check_no_linked_open_pr([{"number": 12}, {"number": 15}])
    assert not rule.passed
    assert rule.reason_code == "linked_open_pr"
    assert "#12" in rule.detail and "#15" in rule.detail


# ---------------------------------------------------------------------------
# maintainer activity
# ---------------------------------------------------------------------------


def test_maintainer_activity_passes_with_recent_owner_and_member_replies():
    recent = [[comment("OWNER", 1)], [comment("MEMBER", 3)], [comment("CONTRIBUTOR", 1)]]
    rule = check_maintainer_activity(recent, NOW, reply_days=14, min_replies=2)
    assert rule.passed
    assert rule.reason_code == "maintainer_active"


def test_maintainer_activity_fails_when_replies_are_old():
    recent = [[comment("OWNER", 20)], [comment("COLLABORATOR", 30)], []]
    rule = check_maintainer_activity(recent, NOW, reply_days=14, min_replies=2)
    assert not rule.passed
    assert rule.reason_code == "maintainer_inactive"


def test_maintainer_activity_ignores_non_maintainers_and_bots():
    recent = [
        [comment("CONTRIBUTOR", 1)],
        [comment("NONE", 1)],
        [comment("OWNER", 1, user_type="Bot")],
        [comment("MEMBER", 1)],
    ]
    rule = check_maintainer_activity(recent, NOW, reply_days=14, min_replies=2)
    assert not rule.passed
    assert "1/4" in rule.detail


def test_maintainer_activity_fails_with_no_sampled_issues():
    rule = check_maintainer_activity([], NOW)
    assert not rule.passed
    assert rule.reason_code == "maintainer_inactive"


# ---------------------------------------------------------------------------
# docs
# ---------------------------------------------------------------------------


def test_docs_pass_when_contributing_exists():
    rule = check_docs_present("CONTRIBUTING.md", None)
    assert rule.passed
    assert rule.reason_code == "docs_contributing"


def test_docs_pass_with_readme_setup_heading():
    rule = check_docs_present(None, "# Demo\n\n## Installation\nClone and run it.")
    assert rule.passed
    assert rule.reason_code == "docs_readme"


def test_docs_pass_with_setup_commands():
    assert has_setup_guide("# Demo\nRun `npm install` then `npm run dev`.")
    assert has_setup_guide("## Getting Started\npip install demo")
    assert has_setup_guide("## Local development\nuv sync")


def test_docs_fail_without_contributing_or_setup_guide():
    rule = check_docs_present(None, "# Demo\nA tiny library for doing things. Star us!")
    assert not rule.passed
    assert rule.reason_code == "docs_missing"
    rule2 = check_docs_present(None, None)
    assert not rule2.passed


# ---------------------------------------------------------------------------
# combined evaluation
# ---------------------------------------------------------------------------


def test_evaluate_issue_returns_five_rules_in_order():
    result = evaluate_issue(
        make_issue(),
        make_repo(),
        "CONTRIBUTING.md",
        "# Demo\n## Install\nnpm install",
        [[comment("OWNER", 1)], [comment("MEMBER", 1)]],
        [],
        NOW,
    )
    assert [r.rule for r in result.rules] == [
        "repo_fresh",
        "unassigned",
        "no_linked_open_pr",
        "maintainer_active",
        "docs_present",
    ]
    assert result.passed
    assert result.failed_rules == []


def test_evaluate_issue_reports_failed_rules():
    result = evaluate_issue(
        make_issue(assignees=["alice"]),
        make_repo(pushed_at=NOW - timedelta(days=90)),
        None,
        "# Demo\nJust a description.",
        [],
        [{"number": 7}],
        NOW,
    )
    assert not result.passed
    codes = [r.reason_code for r in result.failed_rules]
    assert codes == ["stale_repo", "already_assigned", "linked_open_pr", "maintainer_inactive", "docs_missing"]


# ---------------------------------------------------------------------------
# PR backlog
# ---------------------------------------------------------------------------


def test_pr_backlog_manageable_below_limit():
    rule = check_pr_backlog(0, max_open_prs=100)
    assert rule.passed and rule.reason_code == "pr_backlog_ok"
    rule = check_pr_backlog(99, max_open_prs=100)
    assert rule.passed
    assert "99 open PRs" in rule.detail


def test_pr_backlog_congested_at_or_above_limit():
    rule = check_pr_backlog(100, max_open_prs=100)
    assert not rule.passed
    assert rule.reason_code == "pr_backlog_congested"
    assert "100+ open PRs" in rule.detail
    assert not check_pr_backlog(250, max_open_prs=100).passed


def test_pr_backlog_unknown_passes():
    rule = check_pr_backlog(None, max_open_prs=100)
    assert rule.passed and rule.reason_code == "pr_backlog_unknown"


def test_evaluate_repo_rules_includes_backlog_only_when_known():
    repo = make_repo()
    without = evaluate_repo_rules(repo, "CONTRIBUTING.md", None, [[comment("OWNER", 1)], [comment("MEMBER", 1)]], NOW)
    assert [r.rule for r in without.rules] == ["repo_fresh", "maintainer_active", "docs_present"]
    assert without.passed

    with_ok = evaluate_repo_rules(
        repo, "CONTRIBUTING.md", None, [[comment("OWNER", 1)], [comment("MEMBER", 1)]], NOW, open_prs=12, max_open_prs=100
    )
    assert [r.rule for r in with_ok.rules][-1] == "pr_backlog_manageable"
    assert with_ok.passed

    congested = evaluate_repo_rules(
        repo, "CONTRIBUTING.md", None, [[comment("OWNER", 1)], [comment("MEMBER", 1)]], NOW, open_prs=100, max_open_prs=100
    )
    assert not congested.passed
    assert congested.failed_rules[0].reason_code == "pr_backlog_congested"


def test_evaluate_issue_adds_backlog_rule_when_open_prs_known():
    issue = make_issue()
    repo = make_repo()
    recent = [[comment("OWNER", 1)], [comment("MEMBER", 1)]]
    result = evaluate_issue(
        issue, repo, "CONTRIBUTING.md", "# Demo", recent, [], NOW, open_prs=150, max_open_prs=100
    )
    assert [r.rule for r in result.rules][-1] == "pr_backlog_manageable"
    assert not result.passed
    assert result.failed_rules[0].reason_code == "pr_backlog_congested"


# ---------------------------------------------------------------------------
# Busywork classifier
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title,body,category,reason",
    [
        ("Add Portuguese translation", "Translate all UI strings.", "translation", "busywork_translation"),
        ("Translate README to Spanish", "", "translation", "busywork_translation"),
        ("i18n: add French locale", "", "translation", "busywork_translation"),
        ("Add Hindi language support", "", "translation", "busywork_translation"),
        ("Fix typo in README", "", "docs_typo", "busywork_docs_typo"),
        ("Fix broken link in docs", "", "docs_typo", "busywork_docs_typo"),
        ("Update README wording", "", "docs_typo", "busywork_docs_typo"),
        ("Clarify installation documentation", "", "docs_typo", "busywork_docs_typo"),
        ("Update onboarding notes", "There is a typo in the README.", "docs_typo", "busywork_docs_typo"),
        ("Update docs", "The README section is outdated and confusing.", "docs_typo", "busywork_docs_typo"),
        ("Bump version to 2.0.0", "", "version_bump", "busywork_version_bump"),
        ("chore(deps): bump requests from 2.31 to 2.32", "", "version_bump", "busywork_version_bump"),
        ("Update dependencies", "", "version_bump", "busywork_version_bump"),
        ("Prepare release", "", "version_bump", "busywork_version_bump"),
        ("Update issue labels", "", "version_bump", "busywork_version_bump"),
        ("Rename repo labels", "", "version_bump", "busywork_version_bump"),
        ("Label cleanup", "", "version_bump", "busywork_version_bump"),
        ("Sync labels with repository settings", "", "version_bump", "busywork_version_bump"),
        ("Good first issue", "", "meta_ticket", "busywork_meta_ticket"),
        ("Meta: label new contributors", "", "meta_ticket", "busywork_meta_ticket"),
        ("Tracking issue for v1", "", "meta_ticket", "busywork_meta_ticket"),
    ],
)
def test_busywork_titles_are_classified(title, body, category, reason):
    issue = make_issue(title=title, body=body)
    verdict = classify_busywork(issue)
    assert verdict.is_busywork
    assert verdict.category == category
    assert verdict.reason_code == reason
    assert not verdict.code_work
    assert category in verdict.prompt_note()
    assert "0-39" in verdict.prompt_note()


@pytest.mark.parametrize(
    "title,body",
    [
        ("Fix crash in i18n pluralization parser", "The ICU parser crashes on plural rules."),
        ("Implement translation framework with ICU support", "Add a framework for extracting strings."),
        ("Fix markdown parser crash on nested tables", "Rendering tables throws an exception."),
        ("Add markdown rendering support to the docs site generator", "The docs site should render tables."),
        ("Fix bug in README badge generator", "The badge generator crashes on private repos."),
        ("Add search endpoint for docs", "Implement the docs search endpoint in the API."),
        ("Improve API error handling", "Return clearer errors for validation failures."),
        ("Refactor database query planner", "Reduce allocations and speed up joins."),
        ("Add labels to chart component", "Render axis labels for large datasets."),
    ],
)
def test_real_code_work_is_not_classified_as_busywork(title, body):
    verdict = classify_busywork(make_issue(title=title, body=body))
    assert not verdict.is_busywork
    assert verdict.code_work
    assert "code-work" in verdict.prompt_note() or "engineering impact" in verdict.prompt_note()


def test_body_is_only_checked_when_title_lacks_code_work():
    issue = make_issue(
        title="Add per-user rate limiting to the API",
        body="Please also update the README docs and fix typos in the contribution guide.",
    )
    verdict = classify_busywork(issue)
    assert not verdict.is_busywork
    assert verdict.code_work


def test_generic_issue_without_code_signals_is_not_busywork_but_not_code_work():
    verdict = classify_busywork(make_issue(title="Question about project direction", body="Thoughts?"))
    assert not verdict.is_busywork
    assert not verdict.code_work
    assert "verify" in verdict.prompt_note().lower()


def test_allows_busywork_only_when_niche_requests_it():
    assert not allows_busywork(None)
    assert not allows_busywork("CLI tools, self-hosted")
    assert not allows_busywork("Security")
    assert allows_busywork("documentation")
    assert allows_busywork("translations and i18n")
    assert allows_busywork("fix typos")
    assert allows_busywork("release notes")
