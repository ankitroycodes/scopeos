from datetime import datetime, timedelta, timezone

from backend.profile import build_profile, is_valid_handle
from backend.prompts import fallback_query_plan
from backend.schemas import Profile

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)


def repo(name, language, days_ago=10, topics=None, fork=False, archived=False, stars=0):
    return {
        "name": name,
        "language": language,
        "pushed_at": (NOW - timedelta(days=days_ago)).isoformat(),
        "topics": topics or [],
        "fork": fork,
        "archived": archived,
        "stargazers_count": stars,
    }


def test_handle_validation():
    assert is_valid_handle("octocat")
    assert is_valid_handle("Ankit-Roy")
    assert is_valid_handle("a")
    assert not is_valid_handle("")
    assert not is_valid_handle("bad_underscore")
    assert not is_valid_handle("-leading")
    assert not is_valid_handle("trailing-")
    assert not is_valid_handle("has space")
    assert not is_valid_handle("a" * 40)


def test_language_mix_weights_recent_repos_more():
    repos = [
        repo("a", "Python", days_ago=10),
        repo("b", "Python", days_ago=400),
        repo("c", "TypeScript", days_ago=400),
    ]
    profile = build_profile("dev", repos, [], now=NOW)
    assert profile.languages["Python"] > profile.languages["TypeScript"]
    assert abs(sum(profile.languages.values()) - 1.0) < 0.01
    assert profile.inferred_skills[0] == "Python"
    assert "TypeScript" in profile.inferred_skills
    assert profile.source == "github"
    assert profile.repo_count == 3


def test_topics_map_to_tool_skills():
    repos = [repo("game", "GDScript", topics=["godot", "game-development", "unrelated"])]
    profile = build_profile("dev", repos, [], now=NOW)
    assert "Godot" in profile.inferred_skills
    assert "Game Development" in profile.inferred_skills
    assert profile.skills[0] == "GDScript"


def test_forks_and_archived_repos_are_ignored():
    repos = [repo("mine", "Rust", 20), repo("dead", "COBOL", 5, archived=True), repo("copy", "PHP", 5, fork=True)]
    profile = build_profile("dev", repos, [], now=NOW)
    assert profile.inferred_skills == ["Rust"]
    assert profile.repo_count == 3


def test_manual_skills_merge_and_set_source():
    repos = [repo("a", "Python", 20)]
    profile = build_profile("dev", repos, ["React", "python"], now=NOW)
    assert profile.source == "mixed"
    assert profile.skills == ["React", "python"]  # manual first, deduped case-insensitively
    assert "Python" not in profile.skills[2:]


def test_manual_only_profile():
    profile = build_profile(None, [], ["Python", "FastAPI"], now=NOW)
    assert profile.source == "manual"
    assert profile.skills == ["Python", "FastAPI"]
    assert profile.inferred_skills == []
    assert profile.handle is None


def test_empty_handle_profile_has_note():
    profile = build_profile("ghost", [], [], now=NOW)
    assert profile.source == "github"
    assert profile.skills == []
    assert profile.note and "ghost" in profile.note


def test_top_repos_sorted_by_stars():
    repos = [repo("small", "Python", stars=1), repo("big", "Python", stars=500), repo("mid", "Go", stars=50)]
    profile = build_profile("dev", repos, [], now=NOW)
    assert profile.top_repos == ["big", "mid", "small"]


def test_fallback_queries_are_safe_and_target_user_stack():
    profile = Profile(handle=None, skills=["Python", "React", "Godot"], source="manual")
    plan = fallback_query_plan(profile, now=NOW, max_queries=5)
    assert 3 <= len(plan.github_queries) <= 5
    for query in plan.github_queries:
        assert "is:issue" in query and "is:open" in query and "no:assignee" in query
        assert "updated:>2026-11-24" in query
        assert "pushed:" not in query
        assert 'label:"good first issue"' in query or 'label:"help wanted"' in query
        assert "label:good first issue" not in query and "label:help wanted" not in query
        assert not any(q in query for q in ("repo:", "user:", "org:"))
    joined = " ".join(plan.github_queries)
    assert "language:Python" in joined
    assert "language:JavaScript" in joined
    assert "language:GDScript" in joined
    assert len(plan.web_queries) == 2
    assert "github" in plan.web_queries[0].lower()
