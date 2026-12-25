"""Pydantic contracts shared across the pipeline, API, and LLM validation."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import unquote, urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

_REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalize_repo_ref(value: str) -> str:
    """Normalize ``owner/repo`` or a GitHub repository URL to ``owner/repo``."""
    text = " ".join(str(value or "").split()).strip()
    if not text:
        raise ValueError("Enter a GitHub repository as owner/repo or a GitHub URL.")
    if "://" in text:
        parsed = urlparse(text)
        if parsed.netloc.lower() not in {"github.com", "www.github.com"}:
            raise ValueError("Only github.com repository URLs are supported.")
        parts = [unquote(part) for part in parsed.path.split("/") if part]
    else:
        lowered = text.lower()
        if lowered.startswith("github.com/") or lowered.startswith("www.github.com/"):
            text = text.split("/", 1)[1]
        text = text.split("?", 1)[0].split("#", 1)[0]
        parts = [unquote(part) for part in text.strip("/").split("/") if part]
    if len(parts) < 2:
        raise ValueError("Enter a GitHub repository as owner/repo or a GitHub URL.")
    owner, repo = parts[0], parts[1]
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo or owner in {".", ".."} or repo in {".", ".."}:
        raise ValueError("Enter a valid GitHub owner/repo.")
    if not _REPO_SEGMENT_RE.match(owner) or not _REPO_SEGMENT_RE.match(repo):
        raise ValueError("Enter a valid GitHub owner/repo (letters, digits, '.', '_' or '-').")
    return f"{owner}/{repo}"


# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------


class ProfileRequest(BaseModel):
    handle: str | None = None
    skills: list[str] = Field(default_factory=list)
    # Optional niche/domain focus (free text and/or quick tags) used to steer
    # query generation and scoring toward the contributor's actual domain.
    niche: str | None = Field(default=None, max_length=300)
    # Skip low-value busywork (translations, typos, docs wording, version bumps,
    # meta tickets) unless the contributor explicitly opts in.
    include_busywork: bool = False
    # Skip practice/tutorial/sandbox repos (first-contributions, planted bugs,
    # Hacktoberfest practice) by default unless explicitly requested.
    include_practice_repos: bool = False
    # Optional star ceiling for discovery. Mega-repos (>= 20k stars) are excluded
    # unless include_mega_repos is explicitly enabled.
    max_stars: int | None = Field(default=None, ge=1, le=1_000_000)
    include_mega_repos: bool = False

    @field_validator("handle")
    @classmethod
    def _clean_handle(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip().lstrip("@").strip()
        return value or None

    @field_validator("niche")
    @classmethod
    def _clean_niche(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = " ".join(value.split()).strip()
        return cleaned or None

    @field_validator("skills")
    @classmethod
    def _clean_skills(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for skill in value:
            cleaned = skill.strip()
            if cleaned and cleaned.lower() not in seen:
                seen.add(cleaned.lower())
                result.append(cleaned)
        return result


class Profile(BaseModel):
    handle: str | None = None
    skills: list[str] = Field(default_factory=list)
    inferred_skills: list[str] = Field(default_factory=list)
    languages: dict[str, float] = Field(default_factory=dict)
    # Domain/niche focus: explicit user input plus domains inferred from repo
    # descriptions, topics, and READMEs.
    niche: str | None = None
    domains: list[str] = Field(default_factory=list)
    domain_topics: list[str] = Field(default_factory=list)
    repo_count: int = 0
    top_repos: list[str] = Field(default_factory=list)
    source: Literal["github", "manual", "mixed"] = "manual"
    note: str | None = None


# ---------------------------------------------------------------------------
# GitHub entities
# ---------------------------------------------------------------------------


class RepoMeta(BaseModel):
    full_name: str
    html_url: str
    description: str | None = None
    stars: int = 0
    forks: int = 0
    open_issues: int = 0
    language: str | None = None
    topics: list[str] = Field(default_factory=list)
    pushed_at: datetime | None = None
    license: str | None = None
    default_branch: str = "main"
    archived: bool = False


class IssueCandidate(BaseModel):
    repo_full_name: str
    number: int
    title: str
    url: str
    labels: list[str] = Field(default_factory=list)
    body: str = ""
    state: str = "open"
    author: str | None = None
    assignees: list[str] = Field(default_factory=list)
    comments_count: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def is_assigned(self) -> bool:
        return bool(self.assignees)


class ClosedPR(BaseModel):
    """Minimal closed-pull-request record used to estimate maintainer odds."""

    number: int
    created_at: datetime | None = None
    closed_at: datetime | None = None
    merged_at: datetime | None = None
    author: str | None = None
    author_association: str = "NONE"
    is_bot: bool = False


SpeedLabel = Literal["fast", "moderate", "slow", "unknown"]


class RepoSignals(BaseModel):
    """Repo-level health and PR-acceptance signals."""

    open_prs: int | None = None
    closed_prs_sampled: int = 0
    merged_prs_sampled: int = 0
    outside_merged_prs: int = 0
    median_merge_hours: float | None = None
    maintainer_speed: SpeedLabel = "unknown"
    first_time_friendliness: float | None = Field(default=None, ge=0, le=1)
    commits_last_30d: int | None = None
    has_contributing: bool = False
    has_ci: bool = False
    has_tests: bool = False
    open_beginner_issues_count: int = 0


# ---------------------------------------------------------------------------
# Deterministic filters
# ---------------------------------------------------------------------------

FilterRuleName = Literal[
    "repo_fresh",
    "unassigned",
    "no_linked_open_pr",
    "maintainer_active",
    "docs_present",
    "pr_backlog_manageable",
]


class RuleResult(BaseModel):
    rule: FilterRuleName
    passed: bool
    reason_code: str
    detail: str


class FilterResult(BaseModel):
    rules: list[RuleResult] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(rule.passed for rule in self.rules)

    @property
    def failed_rules(self) -> list[RuleResult]:
        return [rule for rule in self.rules if not rule.passed]


# ---------------------------------------------------------------------------
# LLM outputs (strictly validated)
# ---------------------------------------------------------------------------

Effort = Literal["<1h", "1-3h", "3-8h", ">1 day"]

_EFFORT_ALIASES = {
    "<1h": "<1h",
    "under 1 hour": "<1h",
    "quick": "<1h",
    "trivial": "<1h",
    "1-3h": "1-3h",
    "1-3 hours": "1-3h",
    "small": "1-3h",
    "low": "1-3h",
    "3-8h": "3-8h",
    "3-8 hours": "3-8h",
    "medium": "3-8h",
    "moderate": "3-8h",
    ">1 day": ">1 day",
    ">1d": ">1 day",
    "1 day": ">1 day",
    "1+ day": ">1 day",
    "large": ">1 day",
    "high": ">1 day",
}


class QueryPlan(BaseModel):
    repo_queries: list[str] = Field(default_factory=list, max_length=6)
    github_queries: list[str] = Field(default_factory=list, max_length=6)
    web_queries: list[str] = Field(default_factory=list, max_length=4)

    @field_validator("repo_queries", "github_queries", "web_queries")
    @classmethod
    def _clean_queries(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        cleaned: list[str] = []
        for item in value:
            item = " ".join(str(item).split())
            if item and item.lower() not in seen:
                seen.add(item.lower())
                cleaned.append(item)
        return cleaned


class TriageResult(BaseModel):
    fit_score: int = Field(ge=0, le=100)
    summary: str = Field(min_length=1)
    skills_needed: list[str] = Field(default_factory=list)
    estimated_effort: Effort
    red_flags: list[str] = Field(default_factory=list)

    @field_validator("fit_score", mode="before")
    @classmethod
    def _coerce_score(cls, value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip()
            if text.endswith("/100"):
                text = text[:-4].strip()
            value = text
        if isinstance(value, float):
            return int(round(value))
        return value

    @field_validator("estimated_effort", mode="before")
    @classmethod
    def _normalize_effort(cls, value: Any) -> Any:
        if isinstance(value, str):
            key = value.strip().lower()
            return _EFFORT_ALIASES.get(key, value.strip())
        return value

    @field_validator("skills_needed", "red_flags", mode="before")
    @classmethod
    def _coerce_list(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return value


class GamePlan(BaseModel):
    steps_markdown: str = Field(min_length=1)
    files_to_read: list[str] = Field(default_factory=list)


TestabilityLabel = Literal["high", "medium", "low"]
InspectorOpportunityCategory = Literal["ci", "tests", "docs", "code", "dx"]
CiStatus = Literal["passing", "failing", "running", "configured", "none", "unknown"]


def _normalize_effort_value(value: Any) -> Any:
    if isinstance(value, str):
        return _EFFORT_ALIASES.get(value.strip().lower(), value.strip())
    return value


def _string_list(value: Any) -> Any:
    if value is None:
        return []
    if isinstance(value, str):
        lines = [line.strip(" -•\t") for line in value.splitlines() if line.strip()]
        return lines or [value.strip()] if value.strip() else []
    return value


class InspectorOpportunity(BaseModel):
    """One proactive, unfiled PR opportunity proposed for an inspected repo."""

    title: str = Field(min_length=1)
    category: InspectorOpportunityCategory
    evidence: str = Field(min_length=1)
    evidence_path: str | None = None
    effort: Effort = "1-3h"
    why_mergeable: str = Field(min_length=1)
    proposed_pr_steps: list[str] = Field(default_factory=list)

    @field_validator("category", mode="before")
    @classmethod
    def _normalize_category(cls, value: Any) -> Any:
        if isinstance(value, str):
            key = value.strip().lower().replace("-", "_").replace(" ", "_")
            aliases = {
                "documentation": "docs", "doc": "docs", "readme": "docs",
                "testing": "tests", "test": "tests",
                "developer_experience": "dx", "devx": "dx", "tooling": "dx",
                "ci_cd": "ci", "cicd": "ci", "workflow": "ci",
                "bug": "code", "feature": "code", "refactor": "code",
            }
            return aliases.get(key, key)
        return value

    @field_validator("effort", mode="before")
    @classmethod
    def _normalize_effort(cls, value: Any) -> Any:
        return _normalize_effort_value(value)

    @field_validator("proposed_pr_steps", mode="before")
    @classmethod
    def _clean_steps(cls, value: Any) -> Any:
        steps = _string_list(value)
        return [str(step).strip() for step in steps if str(step).strip()] if isinstance(steps, list) else steps

    @field_validator(
        "title", "evidence", "evidence_path", "why_mergeable", mode="before"
    )
    @classmethod
    def _clean_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            return " ".join(value.split())
        return value


class InspectorIssueAnalysis(BaseModel):
    """AI analysis of one open issue returned by the inspector prompt."""

    number: int = Field(ge=1)
    fit_score: int = Field(ge=0, le=100)
    summary: str = Field(min_length=1)
    testability: TestabilityLabel = "medium"
    testability_reason: str = ""
    estimated_effort: Effort = "1-3h"
    red_flags: list[str] = Field(default_factory=list)
    steps_markdown: str = ""
    files_to_read: list[str] = Field(default_factory=list)

    @field_validator("fit_score", mode="before")
    @classmethod
    def _coerce_score(cls, value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip()
            if text.endswith("/100"):
                text = text[:-4].strip()
            value = text
        if isinstance(value, float):
            return int(round(value))
        return value

    @field_validator("testability", mode="before")
    @classmethod
    def _normalize_testability(cls, value: Any) -> Any:
        if isinstance(value, str):
            key = value.strip().lower()
            if key.startswith("high"):
                return "high"
            if key.startswith("med"):
                return "medium"
            if key.startswith("low"):
                return "low"
        return value

    @field_validator("estimated_effort", mode="before")
    @classmethod
    def _normalize_effort(cls, value: Any) -> Any:
        return _normalize_effort_value(value)

    @field_validator("red_flags", "files_to_read", mode="before")
    @classmethod
    def _clean_lists(cls, value: Any) -> Any:
        return _string_list(value)

    @field_validator("summary", "testability_reason", "steps_markdown", mode="before")
    @classmethod
    def _clean_text(cls, value: Any) -> Any:
        if value is None:
            return ""
        if isinstance(value, list):
            return "\n".join(str(item) for item in value)
        if isinstance(value, str):
            return value.strip()
        return value


class InspectorAIResult(BaseModel):
    issues: list[InspectorIssueAnalysis] = Field(default_factory=list)
    opportunities: list[InspectorOpportunity] = Field(default_factory=list)


class RepoScore(BaseModel):
    """LLM judgment of a repository as a place to contribute."""

    repo_fit_score: int = Field(ge=0, le=100)
    why_contribute: str = Field(min_length=1)

    @field_validator("repo_fit_score", mode="before")
    @classmethod
    def _coerce_score(cls, value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip()
            if text.endswith("/100"):
                text = text[:-4].strip()
            value = text
        if isinstance(value, float):
            return int(round(value))
        return value

    @field_validator("why_contribute", mode="before")
    @classmethod
    def _clean_why(cls, value: Any) -> Any:
        if isinstance(value, list):
            value = " ".join(str(item) for item in value)
        if isinstance(value, str):
            return " ".join(value.split())
        return value


# ---------------------------------------------------------------------------
# Scan results
# ---------------------------------------------------------------------------


class RankedIssue(BaseModel):
    issue: IssueCandidate
    repo: RepoMeta
    fit_score: int = Field(ge=0, le=100)
    # Score before soft preference weighting / deterministic fallback details.
    base_score: int | None = None
    preference_delta: int = 0
    exploration: bool = False
    deterministic: bool = False
    summary: str
    skills_needed: list[str] = Field(default_factory=list)
    estimated_effort: Effort = "1-3h"
    red_flags: list[str] = Field(default_factory=list)
    game_plan: GamePlan | None = None
    health: FilterResult | None = None


class InspectedIssue(RankedIssue):
    """An inspected open issue with repo-inspection-specific testability notes."""

    testability: TestabilityLabel = "medium"
    testability_reason: str = ""


class RankedRepo(BaseModel):
    repo: RepoMeta
    issues: list[RankedIssue] = Field(default_factory=list)

    @property
    def best_score(self) -> int:
        return max((issue.fit_score for issue in self.issues), default=0)


class TopRepo(BaseModel):
    """A ranked repository recommendation with its top starter issues."""

    full_name: str
    html_url: str
    description: str | None = None
    default_branch: str = "main"
    language: str | None = None
    topics: list[str] = Field(default_factory=list)
    license: str | None = None
    forks: int = 0
    stars: int = 0
    last_pushed_at: datetime | None = None
    repo_fit_score: int = Field(ge=0, le=100)
    why_contribute: str = ""
    maintainer_speed: SpeedLabel = "unknown"
    median_merge_hours: float | None = None
    first_time_friendliness: float | None = None
    closed_prs_sampled: int = 0
    merged_prs_sampled: int = 0
    outside_merged_prs: int = 0
    commits_last_30d: int | None = None
    open_prs: int | None = None
    has_contributing: bool = False
    contributing_path: str | None = None
    contributing_excerpt: str | None = None
    open_beginner_issues_count: int = 0
    starter_issues: list[RankedIssue] = Field(default_factory=list)


class LLMTrace(BaseModel):
    """One raw LLM call made by the wrapper (emitted live and stored on the scan)."""

    step: str
    target: str | None = None
    model: str
    messages: list[dict[str, Any]] = Field(default_factory=list)
    raw_response: str = ""
    latency_ms: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    status: Literal["ok", "error"] = "ok"
    error: str | None = None
    timestamp: datetime = Field(default_factory=utcnow)


class RepoInspectRequest(BaseModel):
    """Input for POST /repos/inspect (owner/repo or a GitHub repository URL)."""

    repo: str = Field(min_length=3, max_length=300)
    max_issues: int = Field(default=8, ge=1, le=30)
    include_ai_ideas: bool = True

    @field_validator("repo")
    @classmethod
    def _normalize_repo(cls, value: str) -> str:
        return normalize_repo_ref(value)


class RepoInspectResult(BaseModel):
    """Repository health, ranked open issues, and proactive PR opportunities."""

    repo: RepoMeta
    inspected_at: datetime = Field(default_factory=utcnow)
    mode: Literal["ai", "deterministic"] = "deterministic"
    mode_reason: str | None = None
    languages: dict[str, int] = Field(default_factory=dict)
    stack: list[str] = Field(default_factory=list)
    license: str | None = None
    last_pushed_at: datetime | None = None
    open_prs: int | None = None
    maintainer_speed: SpeedLabel = "unknown"
    median_merge_hours: float | None = None
    first_time_friendliness: float | None = None
    closed_prs_sampled: int = 0
    merged_prs_sampled: int = 0
    outside_merged_prs: int = 0
    commits_last_30d: int | None = None
    ci_status: CiStatus = "unknown"
    ci_workflows: list[str] = Field(default_factory=list)
    has_contributing: bool = False
    contributing_path: str | None = None
    has_tests: bool = False
    top_level_tree: list[str] = Field(default_factory=list)
    hidden_by_feedback: int = 0
    issues: list[InspectedIssue] = Field(default_factory=list)
    opportunities: list[InspectorOpportunity] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    trace: list[LLMTrace] = Field(default_factory=list)


class ScanStats(BaseModel):
    discovered_issues: int = 0
    deduped_issues: int = 0
    hidden_by_feedback: int = 0
    unique_repos: int = 0
    web_repos_found: int = 0
    issues_checked: int = 0
    issues_passed_filters: int = 0
    issues_scored: int = 0
    scoring_failures: int = 0
    deterministic_issues: int = 0
    repos_scored: int = 0
    repo_scoring_fallbacks: int = 0
    deterministic_repos: int = 0
    preference_adjusted: int = 0
    exploration_picks: int = 0
    llm_calls: int = 0
    rejection_counts: dict[str, int] = Field(default_factory=dict)
    duration_seconds: float = 0.0


class ScanResult(BaseModel):
    scan_id: str
    created_at: datetime = Field(default_factory=utcnow)
    profile: Profile
    # "ai" = every scoring step used the model; "hybrid" = some deterministic
    # fallbacks; "deterministic" = fully offline GitHub-API-only pipeline.
    mode: Literal["ai", "hybrid", "deterministic"] = "ai"
    mode_reason: str | None = None
    repos: list[RankedRepo] = Field(default_factory=list)
    top_repos: list[TopRepo] = Field(default_factory=list)
    top_picks: list[RankedIssue] = Field(default_factory=list)
    github_queries: list[str] = Field(default_factory=list)
    web_queries: list[str] = Field(default_factory=list)
    stats: ScanStats = Field(default_factory=ScanStats)
    warnings: list[str] = Field(default_factory=list)
    trace: list[LLMTrace] = Field(default_factory=list)


class ScanEvent(BaseModel):
    type: Literal[
        "stage_started",
        "stage_progress",
        "repo_scored",
        "issue_scored",
        "llm_trace",
        "warning",
        "done",
        "error",
    ]
    stage: str
    message: str
    data: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=utcnow)


class ScanStatus(BaseModel):
    scan_id: str
    status: Literal["queued", "running", "done", "error"]
    events: list[ScanEvent] = Field(default_factory=list)
    result: ScanResult | None = None
    error: str | None = None
    trace: list[LLMTrace] = Field(default_factory=list)


class ScanRequest(ProfileRequest):
    pass


class ScanCreated(BaseModel):
    scan_id: str


# ---------------------------------------------------------------------------
# Bookmarks & history
# ---------------------------------------------------------------------------


class BookmarkRequest(BaseModel):
    issue: RankedIssue


class Bookmark(BaseModel):
    id: str
    created_at: datetime
    issue: RankedIssue


class ScanHistoryItem(BaseModel):
    scan_id: str
    created_at: datetime
    handle: str | None = None
    skills: list[str] = Field(default_factory=list)
    status: str = "done"
    top_score: int = 0
    issue_count: int = 0
    repo_count: int = 0
    duration_seconds: float = 0.0


# ---------------------------------------------------------------------------
# Persistent done / not-interested feedback
# ---------------------------------------------------------------------------

FeedbackState = Literal["done", "not_interested"]
FeedbackTarget = Literal["issue", "repo"]


class FeedbackRequest(BaseModel):
    state: FeedbackState
    target_type: FeedbackTarget = "issue"
    issue: RankedIssue | None = None
    repo: RepoMeta | None = None

    @model_validator(mode="after")
    def _require_target(self) -> "FeedbackRequest":
        if self.target_type == "issue":
            if self.issue is None:
                raise ValueError("issue is required when target_type is 'issue'")
        else:
            if self.repo is None and self.issue is not None:
                self.repo = self.issue.repo
            if self.repo is None:
                raise ValueError("repo is required when target_type is 'repo'")
        return self


class IssueFeedback(BaseModel):
    id: str
    target_type: FeedbackTarget = "issue"
    state: FeedbackState
    key: str
    repo_full_name: str
    issue_number: int | None = None
    issue_url: str | None = None
    title: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    issue: RankedIssue | None = None
    repo: RepoMeta | None = None


# ---------------------------------------------------------------------------
# LLM status
# ---------------------------------------------------------------------------


class LLMStatus(BaseModel):
    reachable: bool
    base_url: str
    model: str
    latency_ms: int | None = None
    json_mode: bool | None = None
    error: str | None = None


class HealthResponse(BaseModel):
    status: str = "ok"
    github_configured: bool
    supabase_configured: bool
    web_search_configured: bool


# ---------------------------------------------------------------------------
# In-app settings API
# ---------------------------------------------------------------------------


class SecretState(BaseModel):
    """Never carries the secret itself — only whether it is set and its last 4 chars."""

    is_set: bool = False
    last4: str | None = None


class SettingsView(BaseModel):
    """Shape returned by GET/POST /api/settings (secrets masked)."""

    github_token: SecretState = Field(default_factory=SecretState)
    llm_base_url: str = ""
    llm_api_key: SecretState = Field(default_factory=SecretState)
    llm_model: str = ""
    tavily_api_key: SecretState = Field(default_factory=SecretState)
    supabase_url: str = ""
    supabase_service_role_key: SecretState = Field(default_factory=SecretState)
    github_configured: bool = False
    supabase_configured: bool = False
    web_search_configured: bool = False
    env_file: str = ""
    persistence: Literal["local_file", "hosted", "unwritable"] = "local_file"


class SettingsUpdate(BaseModel):
    """Partial update for POST /api/settings.

    Omitted (or ``null``) fields keep their current value.  For secret fields an
    empty string explicitly clears the saved secret; any other string replaces it.
    """

    github_token: str | None = None
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    tavily_api_key: str | None = None
    supabase_url: str | None = None
    supabase_service_role_key: str | None = None


class LLMTestRequest(BaseModel):
    """Draft LLM values for POST /llm/test. Omitted fields use saved settings."""

    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
