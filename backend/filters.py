"""Deterministic repo/issue health rules.

Nothing in this module touches the network or an LLM: every function is a pure
transformation of already-fetched GitHub data so the rules are cheap to test
and impossible for a model to influence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from .schemas import FilterResult, IssueCandidate, RepoMeta, RuleResult, utcnow

MAINTAINER_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})

_SETUP_HEADING = re.compile(
    r"^\s{0,3}#{1,6}\s*(install|installation|setup|set ?up|getting started|quick ?start|"
    r"development|local development|contributing|build|run locally|how to run)\b",
    re.IGNORECASE | re.MULTILINE,
)
_SETUP_COMMANDS = re.compile(
    r"\b(npm (install|ci)|pnpm (install|i)|yarn( install)?|pip install|poetry install|"
    r"uv sync|make (install|setup|dev|build)|cargo build|go (build|run)|"
    r"docker[ -]compose up|bundle install|composer install|dotnet build|uvicorn|"
    r"npm run dev|python -m)\b",
    re.IGNORECASE,
)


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
# Individual rules
# ---------------------------------------------------------------------------


def check_repo_fresh(pushed_at: datetime | None, now: datetime | None = None, window_days: int = 30) -> RuleResult:
    now = _as_utc(now or utcnow())
    pushed = _parse_dt(pushed_at)
    if pushed is None:
        return RuleResult(rule="repo_fresh", passed=False, reason_code="stale_unknown", detail="No last-push timestamp available.")
    age_days = (now - pushed).days
    fresh = pushed >= now - timedelta(days=window_days)
    shown_age = max(age_days, 0)
    if fresh:
        return RuleResult(rule="repo_fresh", passed=True, reason_code="repo_fresh", detail=f"Last push {shown_age}d ago (limit {window_days}d).")
    return RuleResult(rule="repo_fresh", passed=False, reason_code="stale_repo", detail=f"Last push {shown_age}d ago, older than {window_days}d.")


def check_unassigned(issue: IssueCandidate) -> RuleResult:
    if issue.assignees:
        return RuleResult(
            rule="unassigned",
            passed=False,
            reason_code="already_assigned",
            detail="Already assigned to " + ", ".join(f"@{login}" for login in issue.assignees) + ".",
        )
    return RuleResult(rule="unassigned", passed=True, reason_code="unassigned", detail="No assignee.")


def check_no_linked_open_pr(linked_open_prs: Iterable[dict[str, Any]]) -> RuleResult:
    prs = list(linked_open_prs)
    if prs:
        refs = ", ".join(f"#{pr.get('number', '?')}" for pr in prs)
        return RuleResult(rule="no_linked_open_pr", passed=False, reason_code="linked_open_pr", detail=f"Linked open PR(s): {refs}.")
    return RuleResult(rule="no_linked_open_pr", passed=True, reason_code="no_linked_pr", detail="No linked open pull requests.")


def is_maintainer_comment(comment: dict[str, Any]) -> bool:
    association = str(comment.get("author_association") or "").upper()
    if association not in MAINTAINER_ASSOCIATIONS:
        return False
    user = comment.get("user") or {}
    return user.get("type", "User") != "Bot"


def count_active_maintainer_issues(
    recent_issue_comments: Iterable[Iterable[dict[str, Any]]],
    now: datetime | None = None,
    reply_days: int = 14,
) -> tuple[int, int]:
    """Return (issues with a recent maintainer comment, issues sampled)."""
    now = _as_utc(now or utcnow())
    cutoff = now - timedelta(days=reply_days)
    sampled = 0
    active = 0
    for comments in recent_issue_comments:
        sampled += 1
        for comment in comments:
            if not is_maintainer_comment(comment):
                continue
            created = _parse_dt(comment.get("created_at"))
            if created is not None and created >= cutoff:
                active += 1
                break
    return active, sampled


def check_maintainer_activity(
    recent_issue_comments: list[list[dict[str, Any]]],
    now: datetime | None = None,
    reply_days: int = 14,
    min_replies: int = 2,
) -> RuleResult:
    active, sampled = count_active_maintainer_issues(recent_issue_comments, now=now, reply_days=reply_days)
    detail = f"{active}/{sampled} recent issues have a maintainer reply in the last {reply_days}d (need {min_replies})."
    if active >= min_replies:
        return RuleResult(rule="maintainer_active", passed=True, reason_code="maintainer_active", detail=detail)
    return RuleResult(rule="maintainer_active", passed=False, reason_code="maintainer_inactive", detail=detail)


def has_setup_guide(readme_text: str | None) -> bool:
    if not readme_text:
        return False
    return bool(_SETUP_HEADING.search(readme_text) or _SETUP_COMMANDS.search(readme_text))


def check_docs_present(contributing_path: str | None, readme_text: str | None) -> RuleResult:
    if contributing_path:
        return RuleResult(rule="docs_present", passed=True, reason_code="docs_contributing", detail=f"Found {contributing_path}.")
    if has_setup_guide(readme_text):
        return RuleResult(rule="docs_present", passed=True, reason_code="docs_readme", detail="README has a setup/install section.")
    return RuleResult(rule="docs_present", passed=False, reason_code="docs_missing", detail="No CONTRIBUTING file or setup guide found.")


def check_pr_backlog(open_prs: int | None, max_open_prs: int = 100) -> RuleResult:
    """Fail repos with a congested open-PR queue (``max_open_prs`` or more)."""
    if open_prs is None:
        return RuleResult(
            rule="pr_backlog_manageable",
            passed=True,
            reason_code="pr_backlog_unknown",
            detail="Open PR count unavailable.",
        )
    if open_prs >= max_open_prs:
        return RuleResult(
            rule="pr_backlog_manageable",
            passed=False,
            reason_code="pr_backlog_congested",
            detail=f"{open_prs}{'+' if open_prs >= max_open_prs else ''} open PRs (limit {max_open_prs}).",
        )
    return RuleResult(
        rule="pr_backlog_manageable",
        passed=True,
        reason_code="pr_backlog_ok",
        detail=f"{open_prs} open PRs (limit {max_open_prs}).",
    )


def evaluate_repo_rules(
    repo: RepoMeta,
    contributing_path: str | None,
    readme_text: str | None,
    recent_issue_comments: list[list[dict[str, Any]]],
    now: datetime | None = None,
    *,
    window_days: int = 30,
    reply_days: int = 14,
    min_replies: int = 2,
    open_prs: int | None = None,
    max_open_prs: int = 100,
) -> FilterResult:
    """Repo-level checks (shared by every issue in the repo).

    The PR-backlog rule is only included when ``open_prs`` is known, keeping
    callers that do not fetch PR data backward compatible.
    """
    rules = [
        check_repo_fresh(repo.pushed_at, now=now, window_days=window_days),
        check_maintainer_activity(recent_issue_comments, now=now, reply_days=reply_days, min_replies=min_replies),
        check_docs_present(contributing_path, readme_text),
    ]
    if open_prs is not None:
        rules.append(check_pr_backlog(open_prs, max_open_prs=max_open_prs))
    return FilterResult(rules=rules)


def evaluate_issue(
    issue: IssueCandidate,
    repo: RepoMeta,
    contributing_path: str | None,
    readme_text: str | None,
    recent_issue_comments: list[list[dict[str, Any]]],
    linked_open_prs: Iterable[dict[str, Any]],
    now: datetime | None = None,
    *,
    window_days: int = 30,
    reply_days: int = 14,
    min_replies: int = 2,
    open_prs: int | None = None,
    max_open_prs: int = 100,
) -> FilterResult:
    """All health rules for one issue, in spec order."""
    rules = [
        check_repo_fresh(repo.pushed_at, now=now, window_days=window_days),
        check_unassigned(issue),
        check_no_linked_open_pr(linked_open_prs),
        check_maintainer_activity(recent_issue_comments, now=now, reply_days=reply_days, min_replies=min_replies),
        check_docs_present(contributing_path, readme_text),
    ]
    if open_prs is not None:
        rules.append(check_pr_backlog(open_prs, max_open_prs=max_open_prs))
    return FilterResult(rules=rules)


# ---------------------------------------------------------------------------
# Deterministic busywork / low-value issue classification
# ---------------------------------------------------------------------------

_META_TITLE_RE = re.compile(
    r"^\s*(?:good[\s-]+first[\s-]+issue|beginner[\s-]+(?:issue|task)|first[\s-]+timer[\s-]+(?:issue|task)|"
    r"starter[\s-]+(?:issue|task)|help[\s-]+wanted|contribution[\s-]+(?:opportunity|guide)|"
    r"new[\s-]+contributor[\s-]+(?:task|issue)|meta(?:\s+(?:issue|ticket))?|"
    r"tracking[\s-]+(?:issue|ticket)|epic)\s*[:!.\-–—]*\s*$",
    re.IGNORECASE,
)
_META_PREFIX_RE = re.compile(
    r"^\s*(?:meta(?:\s+(?:issue|ticket))?|tracking[\s-]+(?:issue|ticket)|epic|roadmap)"
    r"\s*(?:[:!.\-–—]+\s*\S|\b(?:for|seeking|wanted)\b\s*\S)",
    re.IGNORECASE,
)
_TRANSLATION_RE = re.compile(
    r"\b(translat(?:e|es|ed|ing|ion|ions)|locali[sz](?:e|es|ed|ing|ation|ations)|i18n|l10n|"
    r"internationali[sz]ation)\b",
    re.IGNORECASE,
)
_LANGUAGE_NAMES = (
    r"(?:portuguese|spanish|french|german|chinese|japanese|korean|russian|arabic|hindi|italian|"
    r"dutch|polish|turkish|vietnamese|indonesian|ukrainian|persian|hebrew|thai|swedish|greek|czech|"
    r"romanian|hungarian|finnish|danish|norwegian|brazilian|mandarin|punjabi|bengali|tamil|telugu|"
    r"malay|filipino|bulgarian|serbian|croatian|slovak|slovenian|lithuanian|latvian|estonian)"
)
_TRANSLATION_LANGUAGE_RE = re.compile(
    rf"\b(add|support|create|translate|update|complete|missing|need(?:ed)?|implement|improve|provide)\b"
    rf"[^\n]{{0,50}}\b{_LANGUAGE_NAMES}\b"
    rf"|\b{_LANGUAGE_NAMES}\b[^\n]{{0,25}}\b(?:translation|translations|translate|locale|localization|"
    rf"localisation|i18n|l10n|language support)\b",
    re.IGNORECASE,
)
_STRONG_CODE_EXCEPTION_RE = re.compile(
    r"\b(framework|parser|pluralization|plural rules|icu|extract strings|migration|migrate|refactor|"
    r"race condition|memory leak|crash(?:es)?|regression)\b",
    re.IGNORECASE,
)
_EXPLICIT_TYPO_RE = re.compile(
    r"\b(typos?|misspell(?:ing|ings|ed)?|grammar|broken[\s-]+links?|dead[\s-]+links?|link[\s-]+rot|"
    r"wording|phrasing|punctuation|capitali[sz]ation)\b",
    re.IGNORECASE,
)
_DOCS_WORD_RE = re.compile(
    r"\b(readme|readme\.md|docs?|documentation|docstrings?|comments?|changelog|contributing\.md|"
    r"wiki)\b",
    re.IGNORECASE,
)
_DOCS_EDIT_VERB = (
    r"(?:fix(?:es|ing)?|update(?:s|ing)?|improv(?:e|es|ing)|clarif(?:y|ies|ying)|rewrit(?:e|es|ing)|"
    r"rephras(?:e|es|ing)|polish(?:es|ing)?|clean ?up|tweak(?:s|ing)?|adjust(?:s|ing)?|"
    r"add(?:s|ing)?|correct(?:s|ing)?|expand(?:s|ing)?|writ(?:e|es|ing)|edit(?:s|ing)?|"
    r"proofread(?:s|ing)?|review(?:s|ing)?|remov(?:e|es|ing))"
)
_DOCS_TARGET = r"(?:readme(?:\.md)?|docs?|documentation|docstrings?|changelog|contributing\.md|wiki)"
# The edit verb must be adjacent to the docs target, so "Add markdown rendering
# support to the docs site generator" is treated as real code work, not a docs tweak.
_DOCS_EDIT_ACTION_RE = re.compile(
    rf"\b{_DOCS_EDIT_VERB}\b[^\n]{{0,25}}\b{_DOCS_TARGET}\b",
    re.IGNORECASE,
)
_DOCS_STATE_RE = re.compile(
    r"\b(readme|readme\.md|docs?|documentation)\b[^\n]{0,40}\b(outdated|wrong|incorrect|missing|"
    r"broken|unclear|confusing|needs? (?:update|improvement|love)|could be better)\b",
    re.IGNORECASE,
)
_DOCUMENT_ACTION_RE = re.compile(
    r"^\s*(?:document\b|write\s+(?:docs|documentation|a\s+guide|guide)\b|"
    r"add\s+(?:docs|documentation|examples?\s+to\s+(?:the\s+)?readme)\b)",
    re.IGNORECASE,
)
_STRONG_DOCS_CODE_RE = re.compile(
    r"\b(fix(?:es|ing)?\s+(?:a\s+|the\s+)?(?:bug|crash|error|regression)|implement(?:s|ing|ation)?|"
    r"refactor(?:ing)?|performance|optimi[sz](?:e|ation)|memory leak|race condition|parser|compiler|"
    r"renderer|endpoint|build\s+(?:a|the)\s+doc|search\s+index)\b",
    re.IGNORECASE,
)
_LOW_VALUE_DOC_BODY_RE = re.compile(
    r"^\s*(?:please\s+)?(?:fix|update|correct|improve|rewrite|add|remove|adjust|tweak)\b[^\n]{0,25}"
    r"\b(?:readme|readme\.md|docs?|documentation|typos?|broken[\s-]+links?|dead[\s-]+links?|wording|grammar)\b",
    re.IGNORECASE,
)
_VERSION_BUMP_RE = re.compile(
    r"(?:\bbump(?:s|ing)?\b[^\n]{0,60}\b(?:version|versions|dependenc(?:y|ies)|deps|"
    r"from\s+v?\d|to\s+v?\d|v?\d+\.\d+)\b"
    r"|\b(?:update|upgrade|bump)\b\s+(?:the\s+)?(?:dependenc(?:y|ies)|deps|dependency versions?|"
    r"package versions?|version(?: number| bump)?|changelog|release notes?|lockfile|lock file)\b"
    r"|\b(?:prepare|cut|create|publish)\s+(?:a\s+)?(?:new\s+)?release\b"
    r"|\brelease\s+v?\d+\.\d+(?:\.\d+)?\b"
    r"|\b(?:chore|build)\(deps?\)\s*:"
    r"|\b(?:update|rename|re-?label|relabel|sync|standardize|reorganize|clean ?up|add|remove)\b[^\n]{0,20}"
    r"\b(?:issue|github|repo(?:sitory)?|triage|pr|pull request|project)\s+labels?\b"
    r"|\b(?:update|rename|sync|standardize|reorganize|clean ?up)\s+(?:the\s+)?labels?\s*$"
    r"|\bsync\s+(?:the\s+)?labels?\b"
    r"|\blabels?\s*(?:bump|cleanup|clean-up|sync|reorg)\b)",
    re.IGNORECASE,
)
_CODE_WORK_RE = re.compile(
    r"\b(bug|bugs|fix(?:es|ing)?|crash(?:es|ed|ing)?|error|exception|regression|feature|"
    r"implement(?:s|ing|ation)?|support for|add support|refactor(?:ing)?|performance|"
    r"optimi[sz](?:e|ation)|speed up|memory leak|race condition|test coverage|unit tests?|"
    r"integration tests?|tests?|api|cli|endpoint|parser|parsing|authentication|auth|database|query|"
    r"migration|concurren(?:t|cy)|async|thread(?:ing)?|compiler|render(?:ing|er)?|cache|caching|"
    r"validation|serialize|deserialize|protocol|sdk|plugin|extension|webhook|scheduler|algorithm|"
    r"state management|type system|typescript|python|rust|golang|javascript|react)\b",
    re.IGNORECASE,
)
_BUSYWORK_REQUEST_RE = re.compile(
    r"\b(?:docs?|documentation|technical writing|readme|translat(?:e|ion|ions)|i18n|l10n|"
    r"locali[sz]ation|typos?|spelling|grammar|broken links?|changelog|release notes?|"
    r"version bumps?|dependency updates?|meta(?:\s+issues?)?)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class BusyworkResult:
    """Pure classification of an issue as low-value busywork or real code work."""

    is_busywork: bool
    category: str | None = None  # translation | docs_typo | version_bump | meta_ticket
    reason_code: str | None = None
    code_work: bool = False
    detail: str = ""

    def prompt_note(self) -> str:
        if self.is_busywork:
            return (
                f"Deterministic pre-screen: likely low-value busywork ({self.category}: {self.detail}). "
                "Unless the contributor explicitly requested this kind of task, it must score in the 0-39 band."
            )
        if self.code_work:
            return (
                "Deterministic pre-screen: real code-work signals found; "
                "judge engineering impact and niche alignment."
            )
        return (
            "Deterministic pre-screen: no obvious code-work signals; verify the issue asks for a real bug fix, "
            "feature, performance, refactor, test, or API/CLI change before scoring 40+."
        )


def _busywork(category: str, detail: str) -> BusyworkResult:
    return BusyworkResult(
        is_busywork=True,
        category=category,
        reason_code=f"busywork_{category}",
        code_work=False,
        detail=detail,
    )


def _match_busywork_text(text: str) -> BusyworkResult | None:
    """Match low-value task patterns in a title/body snippet."""
    snippet = " ".join((text or "").split())
    if not snippet:
        return None
    if _META_TITLE_RE.match(snippet) or _META_PREFIX_RE.match(snippet):
        return _busywork("meta_ticket", snippet[:80])
    if _EXPLICIT_TYPO_RE.search(snippet):
        return _busywork("docs_typo", snippet[:80])
    if (_TRANSLATION_RE.search(snippet) or _TRANSLATION_LANGUAGE_RE.search(snippet)) and not _STRONG_CODE_EXCEPTION_RE.search(snippet):
        return _busywork("translation", snippet[:80])
    if _VERSION_BUMP_RE.search(snippet) and not _STRONG_CODE_EXCEPTION_RE.search(snippet):
        return _busywork("version_bump", snippet[:80])
    if _DOCUMENT_ACTION_RE.search(snippet):
        return _busywork("docs_typo", snippet[:80])
    docs_target = bool(_DOCS_WORD_RE.search(snippet))
    docs_edit = docs_target and bool(_DOCS_EDIT_ACTION_RE.search(snippet) or _DOCS_STATE_RE.search(snippet))
    if docs_edit and not _STRONG_DOCS_CODE_RE.search(snippet):
        return _busywork("docs_typo", snippet[:80])
    if _LOW_VALUE_DOC_BODY_RE.search(snippet) and not _STRONG_DOCS_CODE_RE.search(snippet):
        return _busywork("docs_typo", snippet[:80])
    return None


def classify_busywork(issue: IssueCandidate) -> BusyworkResult:
    """Classify translations, typos/docs tweaks, version bumps, and meta tickets.

    Title signals dominate.  The body is only consulted when the title has no
    real code-work signals, so a feature issue that mentions "update docs" in
    its acceptance criteria is not misclassified.
    """
    title = issue.title or ""
    body = issue.body or ""
    title_match = _match_busywork_text(title)
    if title_match is not None:
        return title_match
    title_has_code = bool(_CODE_WORK_RE.search(title))
    if not title_has_code and body.strip():
        # Body fallback: only inspect the first part of the body for a clear
        # low-value task, and only when the title is not already code-oriented.
        body_head = " ".join(body.strip().split())[:400]
        body_match = _match_busywork_text(body_head)
        if body_match is not None:
            return body_match
    code_work = bool(_CODE_WORK_RE.search(title) or _CODE_WORK_RE.search(body[:600]))
    return BusyworkResult(is_busywork=False, code_work=code_work)


def allows_busywork(niche: str | None) -> bool:
    """True when the contributor explicitly asked for docs/translation-style tasks."""
    return bool(niche and _BUSYWORK_REQUEST_RE.search(niche))
