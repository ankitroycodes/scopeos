from datetime import datetime, timedelta, timezone

from backend.domains import (
    DOMAIN_SPECS,
    QUICK_NICHE_TAGS,
    detect_domains,
    domain_search_plan,
    domains_for_niche,
    infer_profile_focus,
    normalize_niche,
    slugify_terms,
)
from backend.profile import build_profile
from backend.prompts import build_query_messages, fallback_query_plan, profile_text
from backend.schemas import Profile

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)


def repo(name, *, description="", topics=None, language="Python", days_ago=10, stars=10):
    return {
        "name": name,
        "full_name": f"dev/{name}",
        "description": description,
        "topics": topics or [],
        "language": language,
        "pushed_at": (NOW - timedelta(days=days_ago)).isoformat(),
        "fork": False,
        "archived": False,
        "stargazers_count": stars,
    }


def test_quick_tags_all_map_to_domains():
    for tag in QUICK_NICHE_TAGS:
        assert domains_for_niche(tag), tag
    names = {spec.name for spec in DOMAIN_SPECS}
    assert len(names) == 16
    for tag in QUICK_NICHE_TAGS:
        assert domains_for_niche(tag)[0] in names


def test_detect_domains_matches_aliases_and_word_boundaries():
    assert detect_domains("A self-hosted observability stack for Kubernetes") == [
        "Self-hosted",
        "Observability",
        "DevOps & Infra",
    ]
    assert detect_domains("CLI tooling and developer tools") == ["CLI tools", "DevTools"]
    # "client" / "maintain" must not trigger the "cli" / "ai" aliases.
    assert detect_domains("A client library that helps maintain state") == []
    assert domains_for_niche("  AI/ML tooling  ") == ["AI/ML tooling"]
    assert normalize_niche("   ") is None
    assert normalize_niche("  CLI   tools ") == "CLI tools"


def test_free_text_niche_gets_slug_fallback_without_known_domain():
    assert slugify_terms("Embedded Systems, Firmware") == ["embedded-systems", "firmware"]
    profile = Profile(niche="Embedded systems")
    terms = domain_search_plan(profile)
    assert "embedded-systems" in terms.topics
    assert terms.keywords[0] == "embedded systems"
    focus = infer_profile_focus([], niche="Embedded systems")
    assert focus[0][0] == "Embedded systems"
    assert "embedded-systems" in focus[1]


def test_infer_domains_from_descriptions_topics_and_readmes():
    repos = [
        repo("cli", description="A fast terminal UI for git", topics=["command-line"]),
        repo("infra", description="Homelab automation", topics=["self-hosted"]),
        repo("docs", description="Misc utilities", topics=["web-performance"]),
    ]
    readmes = {"dev/docs": "# Speed\nTools for Core Web Vitals and bundle size audits."}
    profile = build_profile("dev", repos, [], now=NOW, readmes=readmes, niche="Security")
    assert profile.domains[0] == "Security"  # explicit niche always leads
    assert "CLI tools" in profile.domains
    assert "Self-hosted" in profile.domains
    assert "Web performance" in profile.domains
    assert "cli" in profile.domain_topics
    assert "self-hosted" in profile.domain_topics
    assert "security" in profile.domain_topics  # canonical topic from the explicit niche
    # Language tags are noise, not domain topics.
    assert "python" not in profile.domain_topics
    assert "Security" in profile_text(profile)
    assert "topic:security" in profile_text(profile)


def test_domain_search_plan_blends_explicit_niche_with_inferred_domains():
    profile = Profile(
        skills=["Python"],
        niche="self-hosted, observability",
        domains=["Self-hosted", "Observability", "CLI tools"],
        domain_topics=["self-hosted", "prometheus", "cli"],
    )
    terms = domain_search_plan(profile)
    assert "self-hosted" in terms.topics
    assert "observability" in terms.topics
    assert "self-hosted" in terms.keywords
    assert "observability" in terms.keywords


def test_fallback_queries_use_topic_and_niche_keywords_when_focus_present():
    profile = Profile(handle=None, skills=["Python"], niche="CLI tools", source="manual")
    plan = fallback_query_plan(profile, now=NOW, max_queries=5, max_repo_queries=3)
    assert any("topic:cli" in query for query in plan.repo_queries)
    assert any("language:Python" in query for query in plan.repo_queries)
    assert any('"cli"' in query or '"terminal"' in query or '"tui"' in query for query in plan.repo_queries)
    for query in plan.github_queries:
        assert "is:issue" in query and "is:open" in query and "no:assignee" in query
        assert "updated:>2026-11-24" in query
        assert "pushed:" not in query
        assert "label:good first issue" not in query and "label:help wanted" not in query
    joined = " ".join(plan.github_queries)
    assert "cli" in joined.lower()
    assert len(plan.web_queries) == 3
    assert all("CLI tools" in query for query in plan.web_queries)


def test_query_prompt_describes_niche_topic_targeting():
    profile = Profile(skills=["Python"], niche="CLI tools", domains=["CLI tools"], domain_topics=["cli"])
    messages = build_query_messages(profile, now=NOW)
    system = messages[0]["content"]
    user = messages[1]["content"]
    assert "topic:<tag>" in system
    assert "Niche / focus: CLI tools" in user
    assert "topic:cli" in user
