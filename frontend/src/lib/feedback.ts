import type { FeedbackState, RankedIssue } from "../types";

/** Deterministic issue key matching backend `issue_identity` (repo#number). */
export function issueFeedbackKey(ranked: Pick<RankedIssue, "issue">): string {
  return `${ranked.issue.repo_full_name.trim().toLowerCase()}#${ranked.issue.number}`;
}

/** Deterministic repository key matching backend `repo_identity`. */
export function repoFeedbackKey(fullName: string): string {
  return `repo:${fullName.trim().toLowerCase()}`;
}

export function feedbackStateLabel(state: FeedbackState): string {
  return state === "done" ? "Done" : "Not interested";
}
