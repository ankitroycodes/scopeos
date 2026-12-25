from datetime import datetime, timedelta, timezone

from backend.repo_policy import (
    FAST_MEDIAN_HOURS,
    MEGA_REPO_THRESHOLD,
    MIN_STARS,
    MODERATE_MEDIAN_HOURS,
    SWEET_SPOT_MAX_STARS,
    discovery_priority,
    enrich_repo_query,
    fallback_repo_fit_score,
    fallback_why_contribute,
    profile_fit_points,
    repo_signal_adjustment,
    search_star_bounds,
    speed_label,
    star_filter_reason,
    stars_qualifier,
    summarize_closed_pulls,
)
from backend.schemas import ClosedPR, Profile, RepoMeta, RepoSignals

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def make_repo(full_name="acme/demo", *, stars=120, pushed_days_ago=2, open_issues=12, archived=False):
    return RepoMeta(
        full_name=full_name,
        html_url=f"https://github.com/{full_name}",
        stars=stars,
        open_issues=open_issues,
        language="Python",
        pushed_at=NOW - timedelta(days=pushed_days_ago),
        archived=archived,
    )


def make_pr(number, *, hours=10.0, merged=True, association="CONTRIBUTOR", is_bot=False, created=None):
    created = created or (NOW - timedelta(days=5))
    end = created + timedelta(hours=hours)
    return ClosedPR(
        number=number,
        created_at=created,
        closed_at=end,
        merged_at=end if merged else None,
        author=f"user{number}",
        author_association=association,
        is_bot=is_bot,
    )


# ---------------------------------------------------------------------------
# Star policy & repo-search queries
# ---------------------------------------------------------------------------


def test_star_filter_boundaries():
    assert MIN_STARS == 50 and SWEET_SPOT_MAX_STARS == 5000 and MEGA_REPO_THRESHOLD == 20000
    assert star_filter_reason(49) == "below_star_minimum"
    assert star_filter_reason(50) is None
    assert star_filter_reason(5000) is None
    assert star_filter_reason(5001) is None  # allowed but penalized later
    assert star_filter_reason(19999) is None
    assert star_filter_reason(20000) == "mega_repo_excluded"
    assert star_filter_reason(250000) == "mega_repo_excluded"


def test_star_filter_respects_max_stars_and_mega_toggle():
    assert star_filter_reason(3000, max_stars=2000) == "above_max_stars"
    assert star_filter_reason(2000, max_stars=2000) is None
    assert star_filter_reason(20000, include_mega_repos=True) is None
    assert star_filter_reason(30000, max_stars=25000, include_mega_repos=True) == "above_max_stars"
    assert star_filter_reason(23000, max_stars=25000, include_mega_repos=False) == "mega_repo_excluded"
    assert star_filter_reason(30, max_stars=2000) == "below_star_minimum"


def test_search_star_bounds_and_qualifier():
    assert search_star_bounds() == (50, 5000)
    assert search_star_bounds(max_stars=2000) == (50, 2000)
    assert search_star_bounds(max_stars=10000) == (50, 10000)
    assert search_star_bounds(max_stars=25000) == (50, 19999)  # mega-repos still gated off
    assert search_star_bounds(max_stars=25000, include_mega_repos=True) == (50, 25000)
    assert search_star_bounds(include_mega_repos=True) == (50, None)
    assert search_star_bounds(max_stars=800, include_mega_repos=True) == (50, 800)

    assert stars_qualifier() == "stars:50..5000"
    assert stars_qualifier(max_stars=1500) == "stars:50..1500"
    assert stars_qualifier(include_mega_repos=True) == "stars:>=50"
    assert stars_qualifier(max_stars=25000, include_mega_repos=True) == "stars:50..25000"


def test_enrich_repo_query_injects_enforced_qualifiers_and_strips_model_ones():
    query = "language:Python good-first-issues:>0 stars:>10000 pushed:<2020-01-01 archived:true"
    enriched = enrich_repo_query(query, now=NOW, window_days=30)
    assert enriched.startswith("language:Python good-first-issues:>0 ")
    assert "stars:>10000" not in enriched
    assert "pushed:<2020-01-01" not in enriched
    assert "archived:true" not in enriched
    assert "archived:false" in enriched
    assert "pushed:>2026-11-24" in enriched
    assert "stars:50..5000" in enriched

    # Explicit request settings always win.
    custom = enrich_repo_query("language:Go", now=NOW, max_stars=1200)
    assert "stars:50..1200" in custom
    mega = enrich_repo_query("language:Go", now=NOW, max_stars=25000, include_mega_repos=True)
    assert "stars:50..25000" in mega


def test_enrich_repo_query_handles_empty_and_uppercase_qualifiers():
    assert enrich_repo_query("", now=NOW) == "archived:false pushed:>2026-11-24 stars:50..5000"
    enriched = enrich_repo_query("STARS:>5 language:Rust", now=NOW)
    assert "STARS:>5" not in enriched
    assert "language:Rust" in enriched
    assert enriched.count("stars:") == 1


# ---------------------------------------------------------------------------
# PR acceptance odds
# ---------------------------------------------------------------------------


def test_speed_labels():
    assert speed_label(None) == "unknown"
    assert speed_label(0.5) == "fast"
    assert speed_label(FAST_MEDIAN_HOURS) == "fast"
    assert speed_label(FAST_MEDIAN_HOURS + 0.1) == "moderate"
    assert speed_label(MODERATE_MEDIAN_HOURS) == "moderate"
    assert speed_label(MODERATE_MEDIAN_HOURS + 0.1) == "slow"


def test_summarize_closed_pulls_median_speed_and_friendliness():
    pulls = [
        make_pr(1, hours=2, association="CONTRIBUTOR"),
        make_pr(2, hours=10, association="FIRST_TIME_CONTRIBUTOR"),
        make_pr(3, hours=30, merged=False, association="NONE"),  # closed, not merged
        make_pr(4, hours=100, association="OWNER"),  # maintainer merge
        make_pr(5, hours=2, association="NONE", is_bot=True),  # bots ignored
    ]
    summary = summarize_closed_pulls(pulls, sample_size=10)
    assert summary.sampled == 4  # bot excluded
    assert summary.merged == 3
    assert summary.outside_merged == 2  # CONTRIBUTOR + FIRST_TIME_CONTRIBUTOR
    assert summary.friendliness == round(2 / 3, 4)
    # Durations: 2, 10, 30 (closed), 100 -> median = (10 + 30) / 2 = 20h
    assert summary.median_hours == 20.0
    assert summary.speed == "fast"  # 20h <= 48h


def test_summarize_closed_pulls_even_and_odd_medians_use_speed_thresholds():
    fast = summarize_closed_pulls([make_pr(i, hours=4) for i in range(1, 4)])
    assert fast.median_hours == 4.0
    assert fast.speed == "fast"

    moderate = summarize_closed_pulls([make_pr(i, hours=60 + i) for i in range(1, 5)])
    assert moderate.median_hours == 62.5
    assert moderate.speed == "moderate"

    slow = summarize_closed_pulls([make_pr(i, hours=200 + i) for i in range(1, 4)], sample_size=3)
    assert slow.median_hours == 202.0
    assert slow.speed == "slow"


def test_summarize_closed_pulls_respects_sample_size_and_missing_data():
    pulls = [make_pr(i, hours=float(i)) for i in range(1, 16)]
    summary = summarize_closed_pulls(pulls, sample_size=10)
    assert summary.sampled == 10
    assert summary.median_hours == 5.5  # median of 1..10

    empty = summarize_closed_pulls([], sample_size=10)
    assert empty.sampled == 0 and empty.merged == 0
    assert empty.median_hours is None and empty.friendliness is None
    assert empty.speed == "unknown"

    # Closed-without-merge sample: speed known, friendliness undefined.
    closed_only = summarize_closed_pulls([make_pr(1, hours=300, merged=False), make_pr(2, hours=500, merged=False)])
    assert closed_only.merged == 0 and closed_only.friendliness is None
    assert closed_only.median_hours == 400.0 and closed_only.speed == "slow"

    # Broken timestamps are ignored for duration but still counted as merged.
    broken = ClosedPR(number=9, created_at=None, closed_at=None, merged_at=NOW, author_association="CONTRIBUTOR")
    summary_broken = summarize_closed_pulls([broken])
    assert summary_broken.sampled == 1 and summary_broken.merged == 1
    assert summary_broken.median_hours is None and summary_broken.friendliness == 1.0


def test_maintainer_associations_are_not_counted_as_outside_contributors():
    pulls = [
        make_pr(1, association="OWNER"),
        make_pr(2, association="MEMBER"),
        make_pr(3, association="COLLABORATOR"),
        make_pr(4, association="NONE"),
    ]
    summary = summarize_closed_pulls(pulls)
    assert summary.merged == 4
    assert summary.outside_merged == 1
    assert summary.friendliness == 0.25


def test_summarize_friendliness_can_be_zero_and_one():
    none_outside = summarize_closed_pulls([make_pr(1, association="OWNER"), make_pr(2, association="MEMBER")])
    assert none_outside.friendliness == 0.0
    all_outside = summarize_closed_pulls([make_pr(1, association="CONTRIBUTOR"), make_pr(2, association="FIRST_TIMER")])
    assert all_outside.friendliness == 1.0


# ---------------------------------------------------------------------------
# Deterministic scoring & discovery priority
# ---------------------------------------------------------------------------


def test_repo_signal_adjustment_rewards_small_fast_friendly_active_repos():
    good = repo_signal_adjustment(
        stars=300,
        speed="fast",
        friendliness=0.9,
        commits_last_30d=20,
        open_prs=5,
        has_contributing=True,
    )
    bad = repo_signal_adjustment(
        stars=80000,
        speed="slow",
        friendliness=0.0,
        commits_last_30d=0,
        open_prs=150,
        has_contributing=False,
    )
    assert good == 20  # clamped from a larger positive sum
    assert bad == -20  # clamped from a larger negative sum
    assert good > bad


def test_repo_signal_adjustment_is_bounded_and_monotonic():
    values = []
    for stars in (60, 2000, 10000, 50000):
        for speed in ("fast", "moderate", "slow", "unknown"):
            for friendliness in (None, 0.0, 0.5, 1.0):
                for commits in (None, 0, 5, 50):
                    for open_prs in (None, 0, 60, 150):
                        for contributing in (False, True):
                            value = repo_signal_adjustment(
                                stars=stars,
                                speed=speed,
                                friendliness=friendliness,
                                commits_last_30d=commits,
                                open_prs=open_prs,
                                has_contributing=contributing,
                            )
                            assert -20 <= value <= 20
                            values.append(value)
    assert len(set(values)) > 5

    base = dict(stars=200, speed="moderate", friendliness=0.5, commits_last_30d=5, open_prs=20, has_contributing=False)
    assert repo_signal_adjustment(**base) > repo_signal_adjustment(**{**base, "stars": 30000})
    assert repo_signal_adjustment(**base) > repo_signal_adjustment(**{**base, "stars": 8000})
    assert repo_signal_adjustment(**base) > repo_signal_adjustment(**{**base, "speed": "slow"})
    assert repo_signal_adjustment(**base) > repo_signal_adjustment(**{**base, "friendliness": 0.0})
    assert repo_signal_adjustment(**base) > repo_signal_adjustment(**{**base, "commits_last_30d": 0})
    assert repo_signal_adjustment(**base) > repo_signal_adjustment(**{**base, "open_prs": 150})
    assert repo_signal_adjustment(**base) < repo_signal_adjustment(**{**base, "has_contributing": True})


def test_discovery_priority_prefers_small_fresh_repos_over_stale_and_mega():
    small = make_repo("acme/small", stars=300, pushed_days_ago=2, open_issues=20)
    mega = make_repo("acme/mega", stars=90000, pushed_days_ago=2, open_issues=5000)
    stale = make_repo("acme/stale", stars=300, pushed_days_ago=90, open_issues=20)
    large_fresh = make_repo("acme/large", stars=12000, pushed_days_ago=2, open_issues=20)
    assert discovery_priority(small, now=NOW) > discovery_priority(large_fresh, now=NOW)
    assert discovery_priority(small, now=NOW) > discovery_priority(mega, now=NOW)
    assert discovery_priority(small, now=NOW) > discovery_priority(stale, now=NOW)

    # Source diversity and more matching issues add a bounded bonus.
    assert discovery_priority(small, sources=("repo_search",), now=NOW) > discovery_priority(small, now=NOW)
    many = discovery_priority(small, issue_count=5, now=NOW)
    few = discovery_priority(small, issue_count=1, now=NOW)
    assert many > few
    assert discovery_priority(small, issue_count=50, now=NOW) == many  # capped


def test_fallback_helpers_are_neutral_base_and_descriptive_blurb():
    assert fallback_repo_fit_score() == 55
    repo = make_repo("acme/small", stars=320)
    signals = RepoSignals(
        open_prs=7,
        median_merge_hours=6.0,
        maintainer_speed="fast",
        first_time_friendliness=0.75,
        commits_last_30d=18,
        has_contributing=True,
    )
    profile = Profile(skills=["Python", "React"], source="manual")
    blurb = fallback_why_contribute(repo, signals, profile)
    assert "acme/small" in blurb and "320 stars" in blurb
    assert "18 commits" in blurb
    assert "6.0 h" in blurb
    assert "75%" in blurb
    assert "7 open PRs" in blurb
    assert "CONTRIBUTING" in blurb
    assert "Python, React" in blurb

    sparse = fallback_why_contribute(make_repo("acme/quiet"), RepoSignals(), Profile(skills=[], source="manual"))
    assert "acme/quiet" in sparse and "unknown" not in sparse


# ---------------------------------------------------------------------------
# Profile fit (repo-first discovery ranking)
# ---------------------------------------------------------------------------


def make_profile(**overrides):
    base = {
        "skills": ["Python"],
        "languages": {"Python": 1.0},
        "domains": [],
        "domain_topics": [],
        "niche": None,
    }
    base.update(overrides)
    return Profile(**base)


def test_profile_fit_is_zero_without_a_profile():
    assert profile_fit_points(make_repo("acme/x"), None) == 0


def test_profile_fit_rewards_language_and_topic_match():
    profile = make_profile(skills=["Python", "FastAPI"], languages={"Python": 1.0})
    matching = make_repo("acme/api")
    matching.topics = ["fastapi"]
    other_language = make_repo("acme/tool")
    other_language.language = "Go"
    assert profile_fit_points(matching, profile) > profile_fit_points(make_repo("acme/plain"), profile)
    assert profile_fit_points(matching, profile) > profile_fit_points(other_language, profile)


def test_profile_fit_penalises_off_stack_repos_without_overlap():
    profile = make_profile()
    off_stack = make_repo("acme/gotool")
    off_stack.language = "Go"
    off_stack.description = "A small Go utility"
    assert profile_fit_points(off_stack, profile) < 0


def test_profile_fit_keeps_off_stack_repo_when_topic_overlaps():
    profile = make_profile(domain_topics=["cli"])
    repo = make_repo("acme/gotool")
    repo.language = "Go"
    repo.topics = ["cli"]
    assert profile_fit_points(repo, profile) >= 0


def test_profile_fit_uses_niche_keywords_and_domain_topics():
    profile = make_profile(
        skills=["Rust"],
        languages={"Rust": 1.0},
        niche="CLI tools",
        domains=["CLI tools"],
    )
    cli_rust = make_repo("acme/rcli")
    cli_rust.language = "Rust"
    cli_rust.topics = ["cli", "command-line"]
    cli_rust.description = "A command line tool written in Rust"
    plain_rust = make_repo("acme/rlib")
    plain_rust.language = "Rust"
    assert profile_fit_points(cli_rust, profile) > profile_fit_points(plain_rust, profile)


def test_profile_fit_is_bounded():
    profile = make_profile(skills=["Python", "FastAPI", "Django"], domain_topics=["a", "b", "c", "d", "e"])
    crowded = make_repo("acme/everything")
    crowded.topics = ["python", "fastapi", "django", "a", "b", "c", "d", "e"]
    crowded.description = "python fastapi django"
    assert -12 <= profile_fit_points(crowded, profile) <= 40


def test_discovery_priority_prefers_profile_fit_over_raw_stars():
    profile = make_profile()
    fitting = make_repo("acme/fits", stars=900)
    popular_off_stack = make_repo("acme/popular", stars=4900)
    popular_off_stack.language = "Go"
    popular_off_stack.description = "Go framework"
    with_profile = (
        discovery_priority(fitting, profile=profile, now=NOW),
        discovery_priority(popular_off_stack, profile=profile, now=NOW),
    )
    assert with_profile[0] > with_profile[1]


def test_discovery_priority_without_profile_is_unchanged():
    repo = make_repo("acme/x", stars=900)
    assert discovery_priority(repo, now=NOW) == discovery_priority(repo, now=NOW, profile=None)
