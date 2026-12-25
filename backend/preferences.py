"""Deterministic preference weighting and issue identity helpers.

Two separate concerns live here:

* hard exclusion keys — a stable identity for an issue (``repo#number``) so
  ``done`` / ``not_interested`` decisions survive rescans and URL variants;
* soft preference weighting — bounded score nudges learned from the user's
  decision history, plus a small deterministic exploration allowance so the
  ranking does not collapse into an echo chamber.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable

from .schemas import IssueCandidate, IssueFeedback, RankedIssue, RepoMeta

# Soft preference bounds.  Done history can lift a score by at most +15,
# not-interested history can suppress by at most -20.  Neither is a hard ban.
PREFERENCE_MAX_BOOST = 15
PREFERENCE_MAX_SUPPRESS = 20
PREFERENCE_SCALE = 5.0

# Share of candidates that ignore preference nudges (and receive a tiny nudge
# of their own) so new interests can still surface.
EXPLORATION_FRACTION = 0.18
EXPLORATION_BOOST = 2

_ISSUE_URL_RE = re.compile(r"/issues/(\d+)")
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+#._-]{2,}")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "when",
        "issue", "issues", "bug", "fix", "add", "support", "using", "have",
        "should", "would", "could", "please", "need", "needs", "not", "are",
        "was", "were", "has", "can", "will", "you", "your", "our", "its",
    }
)


def normalize_repo_name(full_name: str) -> str:
    return str(full_name or "").strip().strip("/").lower()


def issue_identity(repo_full_name: str, number: int | None = None, url: str | None = None) -> str:
    """Stable key for an issue, independent of URL casing or query strings."""
    repo = normalize_repo_name(repo_full_name)
    if not repo and url:
        match = re.match(r"https?://github\.com/([^/]+/[^/#?]+)", str(url), re.IGNORECASE)
        if match:
            repo = normalize_repo_name(match.group(1))
    resolved = number
    if resolved is None and url:
        match = _ISSUE_URL_RE.search(str(url))
        if match:
            resolved = int(match.group(1))
    if repo and resolved is not None:
        return f"{repo}#{resolved}"
    if url:
        return str(url).strip().rstrip("/").split("?")[0].lower()
    return f"{repo}#{resolved}"


def repo_identity(full_name: str) -> str:
    return f"repo:{normalize_repo_name(full_name)}"


def feedback_identity(feedback: IssueFeedback) -> str:
    if feedback.target_type == "repo":
        return repo_identity(feedback.repo_full_name)
    return issue_identity(feedback.repo_full_name, feedback.issue_number, feedback.issue_url)


# ---------------------------------------------------------------------------
# Tag extraction
# ---------------------------------------------------------------------------


def _normalize_label(label: str) -> str:
    return " ".join(str(label or "").strip().lower().split())


def _keywords(*texts: str | None, limit: int = 10) -> list[str]:
    words: list[str] = []
    seen: set[str] = set()
    for text in texts:
        for word in _WORD_RE.findall(str(text or "").lower()):
            if len(word) < 3 or word in _STOPWORDS or word.isdigit():
                continue
            if word not in seen:
                seen.add(word)
                words.append(word)
            if len(words) >= limit:
                return words
    return words


def extract_repo_tags(repo: RepoMeta | None) -> set[str]:
    if repo is None:
        return set()
    tags: set[str] = set()
    if repo.language:
        tags.add(f"lang:{repo.language.strip().lower()}")
    for topic in repo.topics or []:
        cleaned = str(topic).strip().lower()
        if cleaned:
            tags.add(f"topic:{cleaned}")
    for word in _keywords(repo.description):
        tags.add(f"kw:{word}")
    return tags


def extract_candidate_tags(
    issue: IssueCandidate | None,
    repo: RepoMeta | None,
    skills_needed: Iterable[str] = (),
) -> set[str]:
    tags = extract_repo_tags(repo)
    if issue is not None:
        for label in issue.labels or []:
            normalized = _normalize_label(label)
            if normalized:
                tags.add(f"label:{normalized}")
        for word in _keywords(issue.title):
            tags.add(f"kw:{word}")
    for skill in skills_needed or ():
        cleaned = str(skill).strip().lower()
        if cleaned:
            tags.add(f"skill:{cleaned}")
    return tags


def extract_issue_tags(ranked: RankedIssue) -> set[str]:
    return extract_candidate_tags(ranked.issue, ranked.repo, ranked.skills_needed)


def extract_feedback_tags(feedback: IssueFeedback) -> set[str]:
    if feedback.target_type == "repo":
        return extract_repo_tags(feedback.repo)
    if feedback.issue is not None:
        return extract_issue_tags(feedback.issue)
    # Fall back to whatever metadata survived without the full snapshot.
    tags: set[str] = {f"repo:{normalize_repo_name(feedback.repo_full_name)}"}
    for word in _keywords(feedback.title):
        tags.add(f"kw:{word}")
    return tags


# ---------------------------------------------------------------------------
# Weight learning
# ---------------------------------------------------------------------------


@dataclass
class PreferenceWeights:
    tag_scores: dict[str, float] = field(default_factory=dict)
    done_count: int = 0
    not_interested_count: int = 0

    @property
    def active(self) -> bool:
        return bool(self.tag_scores) and (self.done_count + self.not_interested_count) > 0


def build_preference_weights(decisions: Iterable[IssueFeedback]) -> PreferenceWeights:
    """Learn bounded per-tag weights from ``done`` vs ``not_interested`` history."""
    done_tags: Counter[str] = Counter()
    skip_tags: Counter[str] = Counter()
    done_count = 0
    not_interested_count = 0

    for decision in decisions:
        if decision.target_type == "issue" and decision.issue is None and not decision.issue_url:
            continue
        tags = extract_feedback_tags(decision)
        if not tags:
            continue
        if decision.state == "done":
            done_count += 1
            done_tags.update(tags)
        elif decision.state == "not_interested":
            not_interested_count += 1
            skip_tags.update(tags)

    scores: dict[str, float] = {}
    for tag in set(done_tags) | set(skip_tags):
        positives = done_tags[tag]
        negatives = skip_tags[tag]
        if positives == negatives:
            continue
        # Smoothed polarity in roughly [-1, 1].
        scores[tag] = (positives - negatives) / (positives + negatives + 0.5)
    return PreferenceWeights(
        tag_scores=scores,
        done_count=done_count,
        not_interested_count=not_interested_count,
    )


def preference_delta_for_tags(tags: Iterable[str], weights: PreferenceWeights) -> int:
    if not weights.active:
        return 0
    raw = sum(weights.tag_scores.get(tag, 0.0) for tag in tags)
    if raw == 0:
        return 0
    delta = int(round(raw * PREFERENCE_SCALE))
    return max(-PREFERENCE_MAX_SUPPRESS, min(PREFERENCE_MAX_BOOST, delta))


# ---------------------------------------------------------------------------
# Exploration allowance
# ---------------------------------------------------------------------------


def exploration_fraction(key: str) -> float:
    digest = hashlib.sha256(f"{key}|scopeos-exploration".encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") / float(2**32)


def is_exploration_pick(key: str, fraction: float = EXPLORATION_FRACTION) -> bool:
    return exploration_fraction(key) < fraction


@dataclass(frozen=True)
class PreferenceAdjustment:
    delta: int
    exploration: bool
    score: int


def apply_preference_weighting(
    base_score: int,
    *,
    key: str,
    tags: Iterable[str],
    weights: PreferenceWeights,
) -> PreferenceAdjustment:
    """Return the bounded soft adjustment for one candidate.

    When no history exists the score is untouched.  Roughly 18% of candidates
    (chosen by a stable hash of the issue key) are exploration picks: they
    ignore history weighting entirely and get a small deterministic nudge so
    the feed keeps surfacing unfamiliar repos and topics.
    """
    base = max(0, min(100, int(base_score)))
    if not weights.active:
        return PreferenceAdjustment(delta=0, exploration=False, score=base)
    if is_exploration_pick(key):
        return PreferenceAdjustment(
            delta=0,
            exploration=True,
            score=max(0, min(100, base + EXPLORATION_BOOST)),
        )
    delta = preference_delta_for_tags(tags, weights)
    return PreferenceAdjustment(
        delta=delta,
        exploration=False,
        score=max(0, min(100, base + delta)),
    )
