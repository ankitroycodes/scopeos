"""Deterministic repo-first discovery, star policy, and PR acceptance odds.

Everything here is pure: no network or LLM calls.  The pipeline uses these
functions to bias discovery toward smaller, active repositories, to summarize
the last closed pull requests, and to adjust LLM repo scores deterministically.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .domains import domain_search_plan
from .schemas import ClosedPR, Profile, RepoMeta, RepoSignals, SpeedLabel, utcnow

# Default star sweet spot.  Repo-search queries target this range, and repos
# inside it receive a score boost.
MIN_STARS = 50
SWEET_SPOT_MAX_STARS = 5000
MEGA_REPO_THRESHOLD = 20000

# Maintainer speed badge thresholds (median hours to merge or close a PR).
FAST_MEDIAN_HOURS = 48.0  # <= 2 days
MODERATE_MEDIAN_HOURS = 168.0  # <= 7 days

# Pull-request authors with these associations are maintainers/insiders.
MAINTAINER_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})

_SANITIZED_QUALIFIER = re.compile(r"(?i)(?:^|\s)(?:stars|pushed|archived):\S+")


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _parse_dt(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _as_utc(value)
    if isinstance(value, str):
        try:
            return _as_utc(datetime.fromisoformat(value.replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# Star policy & repo-search query enrichment
# ---------------------------------------------------------------------------


def star_filter_reason(
    stars: int,
    *,
    max_stars: int | None = None,
    include_mega_repos: bool = False,
) -> str | None:
    """Return a rejection reason code, or ``None`` when the repo is eligible."""
    if stars < MIN_STARS:
        return "below_star_minimum"
    if max_stars is not None and stars > max_stars:
        return "above_max_stars"
    if not include_mega_repos and stars >= MEGA_REPO_THRESHOLD:
        return "mega_repo_excluded"
    return None


def search_star_bounds(
    *,
    max_stars: int | None = None,
    include_mega_repos: bool = False,
) -> tuple[int, int | None]:
    """Stars range used in repository search queries.

    Default (no max, mega-repos off) is the 50..5,000 sweet spot.  When the
    user sets a max stars value, that ceiling is honoured (clamped below the
    mega threshold unless mega-repos are enabled).  With mega-repos enabled
    and no explicit max, there is no upper bound.
    """
    lower = MIN_STARS
    if include_mega_repos:
        upper = max_stars
    elif max_stars is None:
        upper = SWEET_SPOT_MAX_STARS
    else:
        upper = min(max_stars, MEGA_REPO_THRESHOLD - 1)
    return lower, upper


def stars_qualifier(*, max_stars: int | None = None, include_mega_repos: bool = False) -> str:
    lower, upper = search_star_bounds(max_stars=max_stars, include_mega_repos=include_mega_repos)
    if upper is None:
        return f"stars:>={lower}"
    return f"stars:{lower}..{upper}"


def enrich_repo_query(
    query: str,
    *,
    now: datetime | None = None,
    max_stars: int | None = None,
    include_mega_repos: bool = False,
    window_days: int = 30,
) -> str:
    """Add enforced activity/star qualifiers to a repository search query.

    LLM-provided ``stars:``, ``pushed:`` and ``archived:`` qualifiers are
    stripped so the request's star policy and freshness window always win.
    """
    now = _as_utc(now or utcnow())
    pushed_since = (now - timedelta(days=window_days)).strftime("%Y-%m-%d")
    base = _SANITIZED_QUALIFIER.sub(" ", " ".join(query.split())).strip()
    enforced = [
        "archived:false",
        f"pushed:>{pushed_since}",
        stars_qualifier(max_stars=max_stars, include_mega_repos=include_mega_repos),
    ]
    return " ".join([base, *enforced]).strip() if base else " ".join(enforced)


# ---------------------------------------------------------------------------
# PR acceptance odds
# ---------------------------------------------------------------------------


def speed_label(median_hours: float | None) -> SpeedLabel:
    if median_hours is None:
        return "unknown"
    if median_hours <= FAST_MEDIAN_HOURS:
        return "fast"
    if median_hours <= MODERATE_MEDIAN_HOURS:
        return "moderate"
    return "slow"


@dataclass
class PullSummary:
    sampled: int = 0
    merged: int = 0
    outside_merged: int = 0
    median_hours: float | None = None
    speed: SpeedLabel = "unknown"
    friendliness: float | None = None


def summarize_closed_pulls(pulls: Iterable[ClosedPR], *, sample_size: int = 10) -> PullSummary:
    """Summarize the most recent closed PRs for maintainer speed and friendliness.

    ``sampled`` is the number of non-bot PRs considered (up to ``sample_size``).
    ``first_time_friendliness`` is ``outside_merged / merged`` over merged PRs
    from outside contributors (author association not OWNER/MEMBER/COLLABORATOR),
    or ``None`` when no merged PRs were sampled.

    ``median_hours`` is the median time from PR creation to merge (or close for
    unmerged PRs) across sampled PRs with valid timestamps.
    """
    items = [pull for pull in pulls if not pull.is_bot][: max(0, sample_size)]
    durations: list[float] = []
    merged = 0
    outside_merged = 0
    for pull in items:
        end = pull.merged_at or pull.closed_at
        created = pull.created_at
        if created is not None and end is not None:
            hours = (_as_utc(end) - _as_utc(created)).total_seconds() / 3600.0
            if hours >= 0:
                durations.append(hours)
        if pull.merged_at is not None:
            merged += 1
            association = (pull.author_association or "NONE").upper()
            if association not in MAINTAINER_ASSOCIATIONS:
                outside_merged += 1
    median_hours = round(statistics.median(durations), 2) if durations else None
    friendliness = round(outside_merged / merged, 4) if merged else None
    return PullSummary(
        sampled=len(items),
        merged=merged,
        outside_merged=outside_merged,
        median_hours=median_hours,
        speed=speed_label(median_hours),
        friendliness=friendliness,
    )


# ---------------------------------------------------------------------------
# Deterministic scoring & discovery priority
# ---------------------------------------------------------------------------


def repo_signal_adjustment(
    *,
    stars: int,
    speed: SpeedLabel = "unknown",
    friendliness: float | None = None,
    commits_last_30d: int | None = None,
    open_prs: int | None = None,
    has_contributing: bool = False,
    max_open_prs: int = 100,
) -> int:
    """Bounded score adjustment ([-20, +20]) applied to the LLM repo score.

    Boosts smaller sweet-spot repos where PRs get merged quickly and by
    outside contributors; penalizes mega/large repos, slow maintainers, and
    heavy PR backlogs.
    """
    adjustment = 0
    if stars >= MEGA_REPO_THRESHOLD:
        adjustment -= 12
    elif stars > SWEET_SPOT_MAX_STARS:
        adjustment -= 4
    elif stars <= 1000:
        adjustment += 8
    else:
        adjustment += 5

    adjustment += {"fast": 8, "moderate": 3, "slow": -6, "unknown": 0}[speed]

    if friendliness is not None:
        adjustment += round((friendliness - 0.5) * 16)

    if commits_last_30d is not None:
        if commits_last_30d >= 10:
            adjustment += 4
        elif commits_last_30d >= 3:
            adjustment += 2
        elif commits_last_30d == 0:
            adjustment -= 3

    if open_prs is not None:
        if open_prs >= max_open_prs:
            adjustment -= 10
        elif open_prs >= max(50, max_open_prs // 2):
            adjustment -= 3
        elif open_prs <= 10:
            adjustment += 2

    if has_contributing:
        adjustment += 2

    return max(-20, min(20, adjustment))


def _stack_terms(profile: Profile) -> set[str]:
    """Lower-cased languages and skills the contributor works in."""
    languages = {name.lower() for name in profile.languages}
    skills = {skill.strip().lower() for skill in profile.skills if skill.strip()}
    return languages | skills


def profile_fit_points(repo: RepoMeta, profile: Profile | None) -> int:
    """Deterministic 'does this repo match this contributor?' score, roughly 0..40.

    Discovery used to rank candidates by stars, freshness and issue count only,
    so the scan budget could be spent on popular, active repos in a stack the
    contributor never uses. This score lets the pipeline spend the budget on
    repos that match the contributor first:

    * language match with the contributor's languages or skills (strongest),
    * GitHub topics overlapping the contributor's skills, domain topics or niche,
    * niche/domain keywords appearing in the repo name or description,
    * skill names mentioned in the name or description,
    * a penalty when the repo is in a clearly different stack and shares no
      topic or keyword with the contributor (only when the profile has a stack).

    Pure function: no network calls, no LLM calls.
    """
    if profile is None:
        return 0
    stack = _stack_terms(profile)
    terms = domain_search_plan(profile)
    keyword_terms = [kw.lower() for kw in terms.keywords if len(kw) >= 3]
    topic_terms = {topic.lower() for topic in terms.topics}
    topic_terms |= {topic.lower() for topic in profile.domain_topics}
    topic_terms |= {skill.replace(" ", "-") for skill in stack}

    repo_language = (repo.language or "").lower()
    language_hit = bool(repo_language) and repo_language in stack
    points = 14 if language_hit else 0

    repo_topics = {topic.lower() for topic in repo.topics}
    topic_hits = len(repo_topics & topic_terms)
    points += min(18, 6 * topic_hits)

    text = f"{repo.full_name} {repo.description or ''}".lower()
    keyword_hits = sum(1 for kw in keyword_terms if kw in text)
    points += min(12, 4 * keyword_hits)

    skill_mentions = 0
    for skill in profile.skills:
        cleaned = skill.strip().lower()
        if len(cleaned) >= 3 and re.search(rf"(?<![a-z0-9]){re.escape(cleaned)}(?![a-z0-9])", text):
            skill_mentions += 1
    points += min(6, 3 * skill_mentions)

    off_stack = bool(stack) and bool(repo_language) and not language_hit and topic_hits == 0 and keyword_hits == 0
    if off_stack:
        points -= 12
    return max(-12, min(40, points))


def discovery_priority(
    repo: RepoMeta,
    *,
    issue_count: int = 0,
    sources: Iterable[str] = (),
    now: datetime | None = None,
    window_days: int = 30,
    profile: Profile | None = None,
) -> int:
    """Pre-selection priority from metadata and (optionally) profile fit.

    Profile fit dominates the ordering so the limited deep-check budget goes to
    repositories the contributor can actually work in; stars and freshness
    break ties within a fit band.
    """
    now = _as_utc(now or utcnow())
    source_set = set(sources)
    score = profile_fit_points(repo, profile)
    if repo.stars >= MEGA_REPO_THRESHOLD:
        score -= 40
    elif repo.stars > SWEET_SPOT_MAX_STARS:
        score -= 10
    elif repo.stars <= 1000:
        score += 15
    else:
        score += 10

    pushed = _parse_dt(repo.pushed_at)
    if pushed is not None and pushed >= now - timedelta(days=window_days):
        score += 15
    else:
        score -= 20

    if "repo_search" in source_set or "web" in source_set:
        score += 5

    if repo.open_issues >= 500:
        score -= 10
    elif repo.open_issues <= 50:
        score += 5

    score += 2 * min(max(issue_count, 0), 5)
    return score


# ---------------------------------------------------------------------------
# Fallbacks
# ---------------------------------------------------------------------------


def humanize_hours(hours: float | None) -> str:
    if hours is None:
        return "an unknown time"
    if hours < 1:
        return f"{max(1, round(hours * 60))} min"
    if hours < 48:
        return f"{hours:.1f} h"
    return f"{hours / 24:.1f} d"


def fallback_repo_fit_score() -> int:
    """Neutral base score used when the LLM repo-scoring call fails.

    Deterministic repo signals are added separately by the pipeline, exactly as
    they are for LLM-produced base scores.
    """
    return 55


def fallback_why_contribute(repo: RepoMeta, signals: RepoSignals, profile: Profile) -> str:
    """Deterministic blurb used when the LLM repo-scoring call fails."""
    stack = repo.language or "open-source"
    first = f"{repo.full_name} is a {stack} project with {repo.stars:,} stars"
    activity: list[str] = []
    if signals.commits_last_30d is not None:
        capped = "100+" if signals.commits_last_30d >= 100 else str(signals.commits_last_30d)
        activity.append(f"{capped} commits in the last 30 days")
    if signals.median_merge_hours is not None:
        activity.append(f"a median {humanize_hours(signals.median_merge_hours)} to merge or close recent PRs")
    if signals.first_time_friendliness is not None:
        activity.append(f"{round(signals.first_time_friendliness * 100)}% of recent merged PRs came from outside contributors")
    if signals.open_prs is not None:
        activity.append(f"{signals.open_prs} open PRs in the queue")
    if activity:
        first += " with " + ", ".join(activity)
    first += "."

    skills = ", ".join(profile.skills[:3])
    docs = " and a CONTRIBUTING guide" if signals.has_contributing else ""
    second = f"It is a strong place to build {stack} experience{docs}"
    if skills:
        second += f" and lines up with your skills in {skills}"
    second += "."
    return f"{first} {second}"
