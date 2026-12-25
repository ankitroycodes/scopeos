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


# Practice / tutorial / sandbox repositories exist to rehearse the GitHub
# workflow (first PR, planted bugs, Hacktoberfest practice) rather than to ship
# real software.  They are skipped by default so limited scan slots go to real
# projects, while legitimate repos that merely use "good first issue" labels are
# untouched.
_PRACTICE_NAME_RE = re.compile(
    r"(?:^|[-_.])("
    r"first[-_.]?contributions?|first[-_.]?prs?|make[-_.]?a[-_.]?pull[-_.]?request|"
    r"open[-_.]?source[-_.]?issue[-_.]?contributions?|hacktoberfest[-_.]?practice|"
    r"beginner[-_.]?code|practice[-_.]?(?:repo|repository|git|github|open[-_.]?source)|"
    r"git(?:hub)?[-_.]?practice|open[-_.]?source[-_.]?practice|contribution[-_.]?practice|"
    r"pull[-_.]?request[-_.]?practice"
    r")(?:$|[-_.])",
    re.IGNORECASE,
)
_PRACTICE_TEXT_RE = re.compile(
    r"(?:"
    r"\b(?:practice|practicing|practise)\b[^.\n]{0,70}\b(?:open[-_ ]?source|git|github|"
    r"contribut\w*|pull[-_ ]?requests?|workflow|commits?)\b|"
    r"\b(?:open[-_ ]?source|git|github|contribut\w*|pull[-_ ]?requests?|hacktoberfest)[-_ ]?practice\b|"
    r"\bplanted[-_ ]+(?:bugs?|issues?|errors?)\b|"
    r"\bfirst[-_](?:contributions?|prs?)\b|"
    r"\bmake[-_ ]+a[-_ ]+pull[-_ ]+request\b|"
    r"\bmake[-_ ]+(?:your[-_ ]+)?first[-_ ]+(?:pull[-_ ]+request|contributions?|open[-_ ]+source[-_ ]+contributions?)\b|"
    r"\bopen[-_ ]+source[-_ ]+issue[-_ ]+contributions?\b|"
    r"\bhacktoberfest[-_ ]+practice\b|"
    r"\bbeginner[-_ ]+code\b|"
    r"\b(?:sandbox|practice|tutorial)[-_ ]+(?:repo(?:sitory)?|project)\b[^.\n]{0,50}"
    r"\b(?:practice|practise|learn|learning|test|experiment|contribut\w*|beginner)\b|"
    r"\b(?:learn|learning)\b[^.\n]{0,50}\b(?:contribut\w*|open[-_ ]?source|git|github|"
    r"pull[-_ ]?requests?)\b|"
    r"\btutorial[-_ ]+(?:repo(?:sitory)?|project)\b"
    r")",
    re.IGNORECASE,
)
_PRACTICE_TOPICS = frozenset(
    {
        "first-contributions",
        "first-pr",
        "first-timers",
        "make-a-pull-request",
        "open-source-practice",
        "practice",
        "practice-repo",
        "git-practice",
        "github-practice",
        "hacktoberfest-practice",
        "beginner-code",
        "tutorial-repo",
        "sandbox-repo",
    }
)


def practice_repo_reason(repo: RepoMeta) -> str | None:
    """Return ``"practice_repo"`` for tutorial/practice/sandbox repositories."""
    name = repo.full_name.rsplit("/", 1)[-1]
    if _PRACTICE_NAME_RE.search(name):
        return "practice_repo"
    topics = {
        " ".join(topic.strip().lower().replace("_", "-").split())
        for topic in repo.topics
        if topic and topic.strip()
    }
    if topics & _PRACTICE_TOPICS:
        return "practice_repo"
    description = repo.description or ""
    if description and _PRACTICE_TEXT_RE.search(description):
        return "practice_repo"
    return None


def is_practice_repo(repo: RepoMeta) -> bool:
    return practice_repo_reason(repo) is not None


# ---------------------------------------------------------------------------
# CI / test infrastructure detection (pure, from tree + manifests)
# ---------------------------------------------------------------------------

_CI_FILENAMES = frozenset(
    {
        ".travis.yml",
        ".gitlab-ci.yml",
        "azure-pipelines.yml",
        "appveyor.yml",
        "bitbucket-pipelines.yml",
        "jenkinsfile",
        "codecov.yml",
        ".drone.yml",
    }
)
_TEST_DIR_NAMES = frozenset({"test", "tests", "spec", "specs", "__tests__", "testing", "e2e"})
_TEST_FILE_SUFFIXES = (
    "_test.py", "_test.go", "_test.rs", ".test.ts", ".test.tsx", ".test.js",
    ".test.jsx", ".spec.ts", ".spec.tsx", ".spec.js", ".spec.jsx", "test.java",
    "tests.cs", "_spec.rb",
)


def detect_ci_workflows(tree: Iterable[str]) -> list[str]:
    """Return CI workflow/config paths discovered in a repository file tree."""
    workflows: list[str] = []
    for raw in tree or ():
        path = str(raw or "").strip("/")
        if not path:
            continue
        lower = path.lower()
        base = lower.rsplit("/", 1)[-1]
        is_workflow = lower.startswith(".github/workflows/") and lower.endswith((".yml", ".yaml"))
        is_ci_file = (
            base in _CI_FILENAMES
            or lower.startswith(".circleci/")
            or lower.startswith(".buildkite/")
        )
        if (is_workflow or is_ci_file) and path not in workflows:
            workflows.append(path)
    return workflows


def detect_has_tests(tree: Iterable[str], manifests: dict[str, str] | None = None) -> bool:
    """Detect an automated test suite from tree paths or package/pyproject manifests."""
    for raw in tree or ():
        path = str(raw or "").strip("/")
        if not path:
            continue
        lower = path.lower()
        parts = [part for part in lower.split("/") if part]
        base = parts[-1] if parts else lower
        if any(part in _TEST_DIR_NAMES for part in parts[:-1]):
            return True
        if base.startswith("test_") or base.endswith(_TEST_FILE_SUFFIXES):
            return True
        if base in {"pytest.ini", "jest.config.js", "jest.config.ts", "vitest.config.ts", "vitest.config.js"}:
            return True
    for name, text in (manifests or {}).items():
        if not text:
            continue
        lowered = str(text).lower()
        if name.lower().endswith("package.json"):
            m = re.search(r'"test"\s*:\s*"([^"]*)"', text)
            if m and not re.match(r"\s*(?:echo\b|exit\s+0\b|true\b)", m.group(1).strip().lower()):
                return True
        elif "pytest" in lowered and ("[tool.pytest" in lowered or "pytest" in lowered):
            return True
    return False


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
    has_ci: bool = False,
    has_tests: bool = False,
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
    if has_ci:
        adjustment += 1
    if has_tests:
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


# Bounded boost when the contributor has previously finished work in the same
# repository (feedback state "done").  It rewards returning to a project they
# already know instead of treating every scan as a blank slate.
REPEAT_CONTRIBUTOR_BOOST = 10


def repeat_contributor_boost(
    repo: RepoMeta | str,
    done_repos: Iterable[str] = (),
) -> int:
    """Return a small bounded boost when ``repo`` is in the done history."""
    name = repo.full_name if isinstance(repo, RepoMeta) else str(repo)
    key = name.strip().strip("/").lower()
    if not key:
        return 0
    done = {
        str(item).strip().strip("/").lower()
        for item in done_repos
        if str(item).strip()
    }
    return REPEAT_CONTRIBUTOR_BOOST if key in done else 0


def discovery_priority(
    repo: RepoMeta,
    *,
    issue_count: int = 0,
    sources: Iterable[str] = (),
    now: datetime | None = None,
    window_days: int = 30,
    profile: Profile | None = None,
    done_repos: Iterable[str] = (),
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

    if practice_repo_reason(repo):
        score -= 80

    score += repeat_contributor_boost(repo, done_repos)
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
    if signals.has_ci or signals.has_tests:
        extras: list[str] = []
        if signals.has_ci:
            extras.append("CI workflows")
        if signals.has_tests:
            extras.append("an automated test suite")
        docs += f", plus {' and '.join(extras)}"
    second = f"It is a strong place to build {stack} experience{docs}"
    if skills:
        second += f" and lines up with your skills in {skills}"
    second += "."
    return f"{first} {second}"
