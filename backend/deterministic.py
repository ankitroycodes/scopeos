"""100% deterministic GitHub-API-only scoring, summaries, and game plans.

The AI model is an optional enhancer: when it is offline, times out, errors,
or returns invalid output, the pipeline scores repositories and issues with
these pure functions instead.  Inputs are limited to GitHub metadata and the
repo signals already collected by the pipeline.
"""

from __future__ import annotations

from datetime import datetime, timezone

from .repo_policy import (
    MEGA_REPO_THRESHOLD,
    SWEET_SPOT_MAX_STARS,
    humanize_hours,
    profile_fit_points,
)
from .schemas import (
    Effort,
    GamePlan,
    IssueCandidate,
    Profile,
    RepoMeta,
    RepoSignals,
    TriageResult,
    utcnow,
)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _days_since(value: datetime | None, now: datetime) -> float | None:
    if value is None:
        return None
    return max(0.0, (_as_utc(now) - _as_utc(value)).total_seconds() / 86400.0)


def _stack(profile: Profile | None) -> set[str]:
    if profile is None:
        return set()
    terms = {name.strip().lower() for name in profile.languages if name.strip()}
    terms |= {skill.strip().lower() for skill in profile.skills if skill.strip()}
    return terms


def deterministic_repo_fit_score(
    repo: RepoMeta,
    signals: RepoSignals,
    profile: Profile | None,
    *,
    now: datetime | None = None,
    max_open_prs: int = 100,
) -> int:
    """Fit score in 0..100 derived only from repo metadata and PR signals.

    Explicitly uses: ``pushed_at`` recency, median review/merge speed, the
    outside-contributor merge rate, and open PR competition/backlog (plus
    commits, CONTRIBUTING, star band, and profile fit as smaller factors).
    """
    now = now or utcnow()
    score = 50

    days = _days_since(repo.pushed_at, now)
    if days is None:
        score -= 4
    elif days <= 7:
        score += 10
    elif days <= 30:
        score += 6
    elif days <= 90:
        score += 0
    else:
        score -= 10

    hours = signals.median_merge_hours
    if hours is not None:
        if hours <= 24:
            score += 14
        elif hours <= 48:
            score += 12
        elif hours <= 168:
            score += 6
        elif hours <= 336:
            score -= 2
        else:
            score -= 10
    else:
        score += {"fast": 10, "moderate": 4, "slow": -8, "unknown": 0}.get(signals.maintainer_speed, 0)

    if signals.first_time_friendliness is not None:
        score += int(round((signals.first_time_friendliness - 0.5) * 16))

    if signals.open_prs is not None:
        if signals.open_prs <= 5:
            score += 8
        elif signals.open_prs <= 15:
            score += 4
        elif signals.open_prs <= 30:
            score += 0
        elif signals.open_prs < max_open_prs:
            score -= 6
        else:
            score -= 14

    if signals.commits_last_30d is not None:
        if signals.commits_last_30d >= 10:
            score += 4
        elif signals.commits_last_30d >= 3:
            score += 2
        elif signals.commits_last_30d == 0:
            score -= 3
    if signals.has_contributing:
        score += 2

    if repo.stars >= MEGA_REPO_THRESHOLD:
        score -= 8
    elif repo.stars > SWEET_SPOT_MAX_STARS:
        score -= 3
    elif repo.stars <= 1000:
        score += 4
    else:
        score += 2

    profile_points = max(0, profile_fit_points(repo, profile))
    score += int(round(profile_points * 0.25))
    return max(0, min(100, score))


def deterministic_issue_match_points(issue: IssueCandidate, repo: RepoMeta, profile: Profile | None, *, now: datetime) -> int:
    points = 0
    labels = {" ".join(str(label).strip().lower().split()) for label in issue.labels or []}
    if "good first issue" in labels:
        points += 8
    if "help wanted" in labels:
        points += 4
    if labels & {"testing", "tests", "test", "cli", "bug"}:
        points += 2

    stack = _stack(profile)
    if repo.language and repo.language.strip().lower() in stack:
        points += 6

    extra_terms: set[str] = set()
    if profile is not None:
        extra_terms |= {topic.strip().lower() for topic in profile.domain_topics if topic.strip()}
        if profile.niche:
            extra_terms |= {word for word in profile.niche.lower().split() if len(word) >= 3}
        for skill in profile.skills:
            cleaned = skill.strip().lower()
            if len(cleaned) >= 3:
                extra_terms.add(cleaned)
    issue_text = f"{issue.title} {' '.join(issue.labels or [])}".lower()
    matches = sum(1 for term in extra_terms if term in issue_text)
    points += min(4, 2 * matches)

    updated_days = _days_since(issue.updated_at, now)
    if updated_days is not None and updated_days <= 7:
        points += 3
    elif updated_days is not None and updated_days <= 30:
        points += 1
    return max(0, min(20, points))


def deterministic_issue_fit_score(
    issue: IssueCandidate,
    repo: RepoMeta,
    signals: RepoSignals,
    profile: Profile | None,
    *,
    now: datetime | None = None,
    max_open_prs: int = 100,
) -> int:
    now = now or utcnow()
    repo_score = deterministic_repo_fit_score(
        repo, signals, profile, now=now, max_open_prs=max_open_prs
    )
    issue_component = 58 + deterministic_issue_match_points(issue, repo, profile, now=now)
    combined = int(round(0.65 * repo_score + 0.35 * issue_component))
    return max(0, min(100, combined))


def _effort_for(issue: IssueCandidate) -> Effort:
    labels = {" ".join(str(label).strip().lower().split()) for label in issue.labels or []}
    body_length = len((issue.body or "").strip())
    if "good first issue" in labels and body_length <= 800:
        return "<1h"
    if body_length > 3000 or ("help wanted" in labels and body_length > 1800):
        return ">1 day"
    if body_length > 1200:
        return "3-8h"
    return "1-3h"


def _red_flags(repo: RepoMeta, signals: RepoSignals, *, now: datetime, max_open_prs: int) -> list[str]:
    flags: list[str] = []
    if signals.median_merge_hours is not None and signals.median_merge_hours > 168:
        flags.append("Slow maintainer reviews")
    elif signals.maintainer_speed == "slow":
        flags.append("Slow maintainer reviews")
    if signals.first_time_friendliness is not None and signals.first_time_friendliness < 0.35:
        flags.append("Few outside contributor PRs merged")
    if signals.open_prs is not None and (
        signals.open_prs >= max_open_prs or signals.open_prs >= max(50, max_open_prs // 2)
    ):
        flags.append("Congested PR queue")
    days = _days_since(repo.pushed_at, now)
    if days is None or days > 90:
        flags.append("Repository not pushed recently")
    return flags


def deterministic_triage(
    issue: IssueCandidate,
    repo: RepoMeta,
    signals: RepoSignals,
    profile: Profile | None,
    *,
    now: datetime | None = None,
    max_open_prs: int = 100,
) -> TriageResult:
    now = now or utcnow()
    fit_score = deterministic_issue_fit_score(
        issue, repo, signals, profile, now=now, max_open_prs=max_open_prs
    )
    days = _days_since(repo.pushed_at, now)
    bits: list[str] = []
    if days is not None:
        bits.append(f"pushed {round(days)}d ago")
    if signals.median_merge_hours is not None:
        bits.append(f"PRs merged in ~{humanize_hours(signals.median_merge_hours)}")
    if signals.first_time_friendliness is not None:
        bits.append(f"{round(signals.first_time_friendliness * 100)}% of merged PRs from outside contributors")
    if signals.open_prs is not None:
        bits.append(f"{signals.open_prs} open PR{'s' if signals.open_prs != 1 else ''}")
    signal_text = ", ".join(bits) if bits else "limited repo signals"
    labels = ", ".join(issue.labels[:2]) if issue.labels else "your stack"
    summary = (
        f"Deterministic match ({labels}): {repo.full_name} has {signal_text}; "
        f"fit {fit_score}/100 from repo activity and PR acceptance signals."
    )
    skills: list[str] = []
    if repo.language:
        skills.append(repo.language)
    if profile is not None:
        for skill in profile.skills[:2]:
            if skill.lower() not in {item.lower() for item in skills}:
                skills.append(skill)
    return TriageResult(
        fit_score=fit_score,
        summary=summary,
        skills_needed=skills,
        estimated_effort=_effort_for(issue),
        red_flags=_red_flags(repo, signals, now=now, max_open_prs=max_open_prs),
    )


def deterministic_issue_summary(
    issue: IssueCandidate,
    repo: RepoMeta,
    signals: RepoSignals,
    profile: Profile | None,
    *,
    now: datetime | None = None,
    max_open_prs: int = 100,
) -> str:
    return deterministic_triage(
        issue, repo, signals, profile, now=now, max_open_prs=max_open_prs
    ).summary


def deterministic_game_plan(
    issue: IssueCandidate,
    repo: RepoMeta,
    tree: list[str],
    contributing_path: str | None = None,
    contributing_excerpt: str | None = None,
) -> GamePlan:
    """A basic but actionable PR plan built only from the GitHub file tree."""
    files: list[str] = []
    preferred = {path.lower() for path in tree if path.lower() in {"readme.md", "readme.rst"}}
    if contributing_path:
        preferred.add(contributing_path.lower())
    for path in tree:
        if path.lower() in preferred and path not in files:
            files.append(path)
    for path in tree:
        lower = path.lower()
        if path in files:
            continue
        if "test" in lower or lower.endswith((".py", ".ts", ".tsx", ".js", ".go", ".rs", ".java", ".rb")):
            files.append(path)
        if len(files) >= 4:
            break
    if not files:
        files = list(tree[:4])
    if contributing_path and contributing_path not in files:
        files.insert(0, contributing_path)

    first_line = (
        f"1. Read `{contributing_path}` and the README to confirm contribution expectations."
        if contributing_path
        else "1. Read the README and a few recently merged PRs to match project conventions."
    )
    steps = [
        first_line,
        f"2. Locate the code path for issue #{issue.number} (\"{issue.title}\") and note the smallest change that resolves it.",
        "3. Make the change in a focused branch and add or update a regression test.",
        f"4. Run the repository's tests and lint/format checks locally before opening a PR against `{repo.default_branch}`.",
        "5. Open a PR that links the issue, describes the change and test results, and keep it small enough for a fast review.",
    ]
    if contributing_excerpt:
        excerpt = " ".join(str(contributing_excerpt).split())[:400]
        if excerpt:
            steps.insert(1, f"CONTRIBUTING excerpt: {excerpt}")
    return GamePlan(steps_markdown="\n".join(steps), files_to_read=files[:6])
