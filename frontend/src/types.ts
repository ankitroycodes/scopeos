// Mirrors the JSON contracts in backend/schemas.py

export type Effort = "<1h" | "1-3h" | "3-8h" | ">1 day";
export type SpeedLabel = "fast" | "moderate" | "slow" | "unknown";

export interface Profile {
  handle: string | null;
  skills: string[];
  inferred_skills: string[];
  languages: Record<string, number>;
  niche: string | null;
  domains: string[];
  domain_topics: string[];
  repo_count: number;
  top_repos: string[];
  source: "github" | "manual" | "mixed";
  note: string | null;
}

export interface RepoMeta {
  full_name: string;
  html_url: string;
  description: string | null;
  stars: number;
  forks: number;
  open_issues: number;
  language: string | null;
  topics: string[];
  pushed_at: string | null;
  license: string | null;
  default_branch: string;
  archived: boolean;
}

export interface IssueCandidate {
  repo_full_name: string;
  number: number;
  title: string;
  url: string;
  labels: string[];
  body: string;
  state: string;
  author: string | null;
  assignees: string[];
  comments_count: number;
  created_at: string | null;
  updated_at: string | null;
}

export interface GamePlan {
  steps_markdown: string;
  files_to_read: string[];
}

export interface RuleResult {
  rule: string;
  passed: boolean;
  reason_code: string;
  detail: string;
}

export interface FilterResult {
  rules: RuleResult[];
}

export interface RankedIssue {
  issue: IssueCandidate;
  repo: RepoMeta;
  fit_score: number;
  base_score?: number | null;
  preference_delta?: number;
  exploration?: boolean;
  deterministic?: boolean;
  summary: string;
  skills_needed: string[];
  estimated_effort: Effort;
  red_flags: string[];
  game_plan: GamePlan | null;
  health: FilterResult | null;
}

export interface RankedRepo {
  repo: RepoMeta;
  issues: RankedIssue[];
}

// A repo-level recommendation with its top starter issues.
export interface TopRepo {
  full_name: string;
  html_url: string;
  description: string | null;
  default_branch: string;
  language: string | null;
  topics: string[];
  license: string | null;
  forks: number;
  stars: number;
  last_pushed_at: string | null;
  repo_fit_score: number;
  why_contribute: string;
  maintainer_speed: SpeedLabel;
  median_merge_hours: number | null;
  first_time_friendliness: number | null;
  closed_prs_sampled: number;
  merged_prs_sampled: number;
  outside_merged_prs: number;
  commits_last_30d: number | null;
  open_prs: number | null;
  has_contributing: boolean;
  contributing_path: string | null;
  contributing_excerpt: string | null;
  open_beginner_issues_count: number;
  starter_issues: RankedIssue[];
}

export interface ScanStats {
  discovered_issues: number;
  deduped_issues?: number;
  hidden_by_feedback?: number;
  unique_repos: number;
  web_repos_found: number;
  issues_checked: number;
  issues_passed_filters: number;
  issues_scored: number;
  scoring_failures: number;
  deterministic_issues?: number;
  repos_scored: number;
  repo_scoring_fallbacks: number;
  deterministic_repos?: number;
  preference_adjusted?: number;
  exploration_picks?: number;
  llm_calls: number;
  rejection_counts: Record<string, number>;
  duration_seconds: number;
}

export interface LLMTraceMessage {
  role?: string;
  content?: unknown;
  [key: string]: unknown;
}

// One raw OpenAI-compatible call captured by the backend LLM wrapper.
export interface LLMTrace {
  step: "query_gen" | "issue_scoring" | "repo_scoring" | "game_plan" | string;
  target: string | null;
  model: string;
  messages: LLMTraceMessage[];
  raw_response: string;
  latency_ms: number;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  status: "ok" | "error";
  error: string | null;
  timestamp?: string;
}

export type ScanMode = "ai" | "hybrid" | "deterministic";

// ---------------------------------------------------------------------------
// Repository Inspector (POST /repos/inspect)
// ---------------------------------------------------------------------------
export type InspectorMode = "ai" | "deterministic";
export type CiStatus = "passing" | "failing" | "running" | "configured" | "none" | "unknown";
export type TestabilityLabel = "high" | "medium" | "low";
export type InspectorOpportunityCategory = "ci" | "tests" | "docs" | "code" | "dx";

export interface InspectedIssue extends RankedIssue {
  testability: TestabilityLabel;
  testability_reason: string;
}

export interface InspectorOpportunity {
  title: string;
  category: InspectorOpportunityCategory;
  evidence: string;
  evidence_path: string | null;
  effort: Effort;
  why_mergeable: string;
  proposed_pr_steps: string[];
}

export interface RepoInspectRequest {
  repo: string;
  max_issues?: number;
  include_ai_ideas?: boolean;
}

export interface RepoInspectResult {
  repo: RepoMeta;
  inspected_at: string;
  mode: InspectorMode;
  mode_reason: string | null;
  languages: Record<string, number>;
  stack: string[];
  license: string | null;
  last_pushed_at: string | null;
  open_prs: number | null;
  maintainer_speed: SpeedLabel;
  median_merge_hours: number | null;
  first_time_friendliness: number | null;
  closed_prs_sampled: number;
  merged_prs_sampled: number;
  outside_merged_prs: number;
  commits_last_30d: number | null;
  ci_status: CiStatus;
  ci_workflows: string[];
  has_contributing: boolean;
  contributing_path: string | null;
  has_tests: boolean;
  top_level_tree: string[];
  hidden_by_feedback: number;
  issues: InspectedIssue[];
  opportunities: InspectorOpportunity[];
  warnings: string[];
  trace: LLMTrace[];
}

export interface ScanResult {
  scan_id: string;
  created_at: string;
  profile: Profile;
  mode?: ScanMode;
  mode_reason?: string | null;
  repos: RankedRepo[];
  top_repos: TopRepo[];
  top_picks: RankedIssue[];
  github_queries: string[];
  web_queries: string[];
  stats: ScanStats;
  warnings: string[];
  trace: LLMTrace[];
}

export type FeedbackState = "done" | "not_interested";
export type FeedbackTarget = "issue" | "repo";

export interface IssueFeedback {
  id: string;
  target_type: FeedbackTarget;
  state: FeedbackState;
  key: string;
  repo_full_name: string;
  issue_number: number | null;
  issue_url: string | null;
  title: string;
  created_at: string;
  updated_at: string;
  issue: RankedIssue | null;
  repo: RepoMeta | null;
}

export interface FeedbackRequest {
  state: FeedbackState;
  target_type?: FeedbackTarget;
  issue?: RankedIssue;
  repo?: RepoMeta;
}

export type ScanEventType =
  | "stage_started"
  | "stage_progress"
  | "repo_scored"
  | "issue_scored"
  | "llm_trace"
  | "warning"
  | "done"
  | "error";

export interface ScanEvent {
  type: ScanEventType;
  stage: string;
  message: string;
  data: Record<string, unknown>;
  timestamp: string;
}

export interface ScanStatus {
  scan_id: string;
  status: "queued" | "running" | "done" | "error";
  events: ScanEvent[];
  result: ScanResult | null;
  error: string | null;
  trace: LLMTrace[];
}

export interface Bookmark {
  id: string;
  created_at: string;
  issue: RankedIssue;
}

export interface ScanHistoryItem {
  scan_id: string;
  created_at: string;
  handle: string | null;
  skills: string[];
  status: string;
  top_score: number;
  issue_count: number;
  repo_count: number;
  duration_seconds: number;
}

export interface LLMStatus {
  reachable: boolean;
  base_url: string;
  model: string;
  latency_ms: number | null;
  json_mode: boolean | null;
  error: string | null;
}

export interface HealthResponse {
  status: string;
  github_configured: boolean;
  supabase_configured: boolean;
  web_search_configured: boolean;
}

export interface ScanRequest {
  handle: string | null;
  skills: string[];
  niche?: string | null;
  include_busywork?: boolean;
  include_practice_repos?: boolean;
  max_stars?: number | null;
  include_mega_repos?: boolean;
}

// In-app settings (secrets are only ever returned masked)
export interface SecretState {
  is_set: boolean;
  last4: string | null;
}

export interface SettingsView {
  github_token: SecretState;
  llm_base_url: string;
  llm_api_key: SecretState;
  llm_model: string;
  tavily_api_key: SecretState;
  supabase_url: string;
  supabase_service_role_key: SecretState;
  github_configured: boolean;
  supabase_configured: boolean;
  web_search_configured: boolean;
  env_file: string;
  persistence: "local_file" | "hosted" | "unwritable";
}

export interface SettingsUpdate {
  github_token?: string | null;
  llm_base_url?: string | null;
  llm_api_key?: string | null;
  llm_model?: string | null;
  tavily_api_key?: string | null;
  supabase_url?: string | null;
  supabase_service_role_key?: string | null;
}

export interface LLMTestRequest {
  llm_base_url?: string | null;
  llm_api_key?: string | null;
  llm_model?: string | null;
}
