import type { LLMTrace, RankedIssue, SpeedLabel, TopRepo } from "../types";

const CLIENT_KEY = "scopeos.clientId";

export function getClientId(): string {
  try {
    let id = localStorage.getItem(CLIENT_KEY);
    if (!id) {
      id = typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `c-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      localStorage.setItem(CLIENT_KEY, id);
    }
    return id;
  } catch {
    return "anonymous";
  }
}

// Copy text using the async Clipboard API, falling back to a hidden textarea
// (needed on plain HTTP origins where navigator.clipboard is unavailable).
export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to the legacy path below.
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
}

export function formatCompact(value: number): string {
  if (!Number.isFinite(value)) return "0";
  if (value < 1000) return String(value);
  return new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(value);
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "unknown";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "unknown";
  const seconds = Math.max(0, (Date.now() - date.getTime()) / 1000);
  if (seconds < 60) return "just now";
  const minutes = seconds / 60;
  if (minutes < 60) return `${Math.floor(minutes)}m ago`;
  const hours = minutes / 60;
  if (hours < 24) return `${Math.floor(hours)}h ago`;
  const days = hours / 24;
  if (days < 30) return `${Math.floor(days)}d ago`;
  const months = days / 30;
  if (months < 12) return `${Math.floor(months)}mo ago`;
  return `${Math.floor(days / 365)}y ago`;
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

// Quick niche/focus tags offered in the search form (mirrors backend/domains.py).
export const QUICK_NICHE_TAGS = [
  "CLI tools",
  "Self-hosted",
  "DevTools",
  "AI/ML tooling",
  "Game dev",
  "Web performance",
  "Audio/Media",
  "Security",
] as const;

export const TRACE_STEP_LABELS: Record<string, string> = {
  query_gen: "Query plan",
  repo_scoring: "Repo score",
  issue_scoring: "Issue score",
  game_plan: "Game plan",
};

export function traceStepLabel(step: string): string {
  return TRACE_STEP_LABELS[step] || step.replace(/_/g, " ");
}

export function formatTraceLatency(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)}s`;
}

export function traceTokenSummary(trace: LLMTrace): string {
  const prompt = trace.prompt_tokens;
  const completion = trace.completion_tokens;
  const total = trace.total_tokens;
  if (prompt != null && completion != null && total != null) return `${prompt}+${completion}=${total} tok`;
  if (total != null) return `${total} tok`;
  if (prompt != null || completion != null) return `${prompt ?? 0}+${completion ?? 0} tok`;
  return "tokens n/a";
}

// Render the exact chat messages sent to the model as readable monospace text.
export function formatPromptMessages(messages: LLMTrace["messages"]): string {
  if (!messages?.length) return "(no messages captured)";
  return messages
    .map((message, index) => {
      const role = String(message.role || "message").toUpperCase();
      const content = message.content;
      let body: string;
      if (typeof content === "string") body = content;
      else if (content == null) body = "";
      else {
        try {
          body = JSON.stringify(content, null, 2);
        } catch {
          body = String(content);
        }
      }
      return `===== ${index + 1}. ${role} =====\n${body}`;
    })
    .join("\n\n");
}

export function scoreTier(score: number): "high" | "mid" | "low" {
  if (score >= 80) return "high";
  if (score >= 60) return "mid";
  return "low";
}

export const REASON_LABELS: Record<string, string> = {
  stale_repo: "Stale repo",
  stale_unknown: "Unknown last push",
  already_assigned: "Already assigned",
  linked_open_pr: "Linked open PR",
  maintainer_inactive: "Inactive maintainers",
  docs_missing: "No setup docs",
  archived_repo: "Archived repo",
  pr_backlog_congested: "Congested PR queue",
  practice_repo: "Practice/tutorial repo",
  below_star_minimum: "Under 50 stars",
  above_max_stars: "Above star cap",
  mega_repo_excluded: "Mega-repo excluded",
  fetch_error: "Fetch failed",
  rate_limited: "GitHub rate limited",
  timeline_unavailable: "Timeline unavailable",
  busywork_translation: "Translation busywork",
  busywork_docs_typo: "Docs/typo tweak",
  busywork_version_bump: "Version bump",
  busywork_meta_ticket: "Meta ticket",
};

export function reasonLabel(code: string): string {
  return REASON_LABELS[code] || code.replace(/_/g, " ");
}

export const RULE_LABELS: Record<string, string> = {
  repo_fresh: "Recent commit",
  unassigned: "Unassigned",
  no_linked_open_pr: "No linked PR",
  maintainer_active: "Active maintainers",
  docs_present: "Setup docs",
  pr_backlog_manageable: "Manageable PR queue",
};

export const SPEED_LABELS: Record<SpeedLabel, string> = {
  fast: "Fast reviews",
  moderate: "Moderate reviews",
  slow: "Slow reviews",
  unknown: "Review speed unknown",
};

export function formatDuration(hours: number | null | undefined): string {
  if (hours == null || !Number.isFinite(hours)) return "—";
  if (hours < 1) return `${Math.max(1, Math.round(hours * 60))}m`;
  if (hours < 48) return `${hours.toFixed(hours < 10 ? 1 : 0)}h`;
  return `${(hours / 24).toFixed(1)}d`;
}

export function speedDescription(speed: SpeedLabel, medianHours: number | null): string {
  const label = SPEED_LABELS[speed] || SPEED_LABELS.unknown;
  if (speed === "unknown" || medianHours == null) return label;
  return `${label} · median ${formatDuration(medianHours)}`;
}

export function friendlinessDescription(rate: number | null): string {
  if (rate == null || !Number.isFinite(rate)) return "Merge rate unknown";
  return `${Math.round(rate * 100)}% outside PRs merged`;
}

export function openPrsDescription(openPrs: number | null): string {
  if (openPrs == null) return "PR queue unknown";
  return openPrs >= 100 ? "100+ open PRs" : `${openPrs} open PR${openPrs === 1 ? "" : "s"}`;
}

export function buildContextPrompt(ranked: RankedIssue): string {
  const { issue, repo, game_plan: plan } = ranked;
  const lines: string[] = [
    `I want to contribute to ${repo.full_name} by solving issue #${issue.number}: ${issue.title}`,
    issue.url,
    "",
    `Why ScopeOS picked it (fit score ${ranked.fit_score}/100): ${ranked.summary}`,
    `Estimated effort: ${ranked.estimated_effort}`,
    ranked.skills_needed.length ? `Skills needed: ${ranked.skills_needed.join(", ")}` : "",
    "",
    `Repository: ${repo.html_url}`,
    `Stack: ${repo.language || "unknown"}${repo.topics.length ? ` · topics: ${repo.topics.join(", ")}` : ""}`,
    "",
  ].filter((line, index) => line !== "" || index > 0);

  if (plan) {
    lines.push("Starting plan:", plan.steps_markdown.trim(), "");
    if (plan.files_to_read.length) {
      lines.push(`Files to read first: ${plan.files_to_read.join(", ")}`, "");
    }
  }
  lines.push(
    "Help me get oriented in this repository, confirm the issue is still available, and walk me through the smallest correct change plus how to test it before opening a pull request.",
  );
  return lines.join("\n");
}

export function buildRepoContextPrompt(repo: TopRepo): string {
  const lines: string[] = [
    `I want to contribute to ${repo.full_name}: ${repo.html_url}`,
    "",
    `Why ScopeOS recommends it (repo fit ${repo.repo_fit_score}/100): ${repo.why_contribute}`,
    "",
    `Stack: ${repo.language || "unknown"}${repo.topics.length ? ` · topics: ${repo.topics.join(", ")}` : ""}`,
    `Stars: ${repo.stars} · Forks: ${repo.forks}${repo.license ? ` · License: ${repo.license}` : ""}`,
    `Review speed: ${speedDescription(repo.maintainer_speed, repo.median_merge_hours)}`,
    `First-time friendliness: ${friendlinessDescription(repo.first_time_friendliness)} (${repo.outside_merged_prs} of ${repo.merged_prs_sampled} merged PRs from outside contributors, ${repo.closed_prs_sampled} closed PRs sampled)`,
    `Activity: ${repo.commits_last_30d == null ? "commit count unknown" : `${repo.commits_last_30d} commits in the last 30 days`} · ${openPrsDescription(repo.open_prs)}`,
    repo.has_contributing && repo.contributing_path
      ? `CONTRIBUTING guide: ${repo.contributing_path} (${repo.html_url}/blob/${repo.default_branch}/${repo.contributing_path})`
      : "CONTRIBUTING guide: none detected",
    "",
  ];
  if (repo.contributing_excerpt) {
    lines.push("CONTRIBUTING excerpt:", repo.contributing_excerpt.trim(), "");
  }
  if (repo.starter_issues.length) {
    lines.push("Starter issues:");
    for (const ranked of repo.starter_issues) {
      lines.push(`- #${ranked.issue.number} ${ranked.issue.title} (fit ${ranked.fit_score}/100): ${ranked.issue.url}`);
    }
    lines.push("");
  }
  lines.push(
    "Help me get oriented in this repository, pick the smallest appropriate starter issue, and walk me through the change plus how to test it before opening a pull request.",
  );
  return lines.join("\n");
}
