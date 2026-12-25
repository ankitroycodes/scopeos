import { useEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { feedbackStateLabel, issueFeedbackKey, repoFeedbackKey } from "../lib/feedback";
import {
  buildRepoContextPrompt,
  copyToClipboard,
  formatCompact,
  friendlinessDescription,
  openPrsDescription,
  speedDescription,
  timeAgo,
} from "../lib/format";
import type { FeedbackState, IssueFeedback, RankedIssue, RepoMeta, TopRepo } from "../types";
import BookmarkButton from "./BookmarkButton";
import FeedbackActions from "./FeedbackActions";

function friendlinessClass(rate: number | null): string {
  if (rate == null) return "neutral";
  if (rate >= 0.5) return "good";
  if (rate < 0.25) return "warn";
  return "neutral";
}

function activityClass(commits: number | null): string {
  if (commits == null) return "neutral";
  if (commits === 0) return "warn";
  if (commits >= 5) return "good";
  return "neutral";
}

function backlogClass(openPrs: number | null): string {
  if (openPrs == null) return "neutral";
  if (openPrs >= 100) return "warn";
  if (openPrs <= 20) return "good";
  return "neutral";
}

interface Props {
  repo: TopRepo;
  /** Filter the results' issue list down to this repository. */
  onViewIssues: (fullName: string) => void;
  onOpen: (issue: RankedIssue) => void;
  isBookmarked: (url: string) => boolean;
  onToggleBookmark: (issue: RankedIssue) => void;
  bookmarkBusyUrl: string | null;
  feedbackByKey: Map<string, IssueFeedback>;
  feedbackBusyKey: string | null;
  onSetFeedback: (issue: RankedIssue, state: FeedbackState) => void;
  onRemoveFeedback: (feedback: IssueFeedback) => void;
  onSetRepoFeedback: (repo: RepoMeta, state: FeedbackState) => void;
}

export default function RepoCard({
  repo,
  onViewIssues,
  onOpen,
  isBookmarked,
  onToggleBookmark,
  bookmarkBusyUrl,
  feedbackByKey,
  feedbackBusyKey,
  onSetFeedback,
  onRemoveFeedback,
  onSetRepoFeedback,
}: Props) {
  const [expanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState(false);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
    },
    [],
  );

  const starterIssues = [...repo.starter_issues].sort((a, b) => b.fit_score - a.fit_score);
  const contributingUrl =
    repo.has_contributing && repo.contributing_path
      ? `${repo.html_url}/blob/${repo.default_branch}/${repo.contributing_path
          .split("/")
          .map(encodeURIComponent)
          .join("/")}`
      : null;
  const moreIssuesUrl = `${repo.html_url}/issues?q=${encodeURIComponent('is:issue is:open label:"good first issue"')}`;

  const stop = (event: MouseEvent) => event.stopPropagation();

  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (event.target !== event.currentTarget) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onViewIssues(repo.full_name);
    }
  };

  const copyPrompt = async (event: MouseEvent) => {
    event.stopPropagation();
    const ok = await copyToClipboard(buildRepoContextPrompt(repo));
    if (ok) {
      setCopied(true);
      setCopyError(false);
      if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => setCopied(false), 2200);
    } else {
      setCopied(false);
      setCopyError(true);
    }
  };

  const remainingStarterIssues = Math.max(0, repo.open_beginner_issues_count - starterIssues.length);
  const metaLine = [repo.language, `${formatCompact(repo.stars)} stars`, repo.license || "no license"].join(" · ");
  const description = repo.description || repo.why_contribute;
  const repoFeedback = feedbackByKey.get(repoFeedbackKey(repo.full_name));
  const repoBusy = feedbackBusyKey === repoFeedbackKey(repo.full_name);
  const repoSnapshot: RepoMeta = starterIssues[0]?.repo ?? {
    full_name: repo.full_name,
    html_url: repo.html_url,
    description: repo.description,
    stars: repo.stars,
    forks: repo.forks,
    open_issues: repo.open_beginner_issues_count,
    language: repo.language,
    topics: repo.topics,
    pushed_at: repo.last_pushed_at,
    license: repo.license,
    default_branch: repo.default_branch,
    archived: false,
  };

  return (
    <div className={`repo-entry ${expanded ? "expanded" : ""}`}>
      <article
        className="item repo-item"
        role="button"
        tabIndex={0}
        aria-label={`View starter issues for ${repo.full_name}`}
        onClick={() => onViewIssues(repo.full_name)}
        onKeyDown={onKeyDown}
      >
        <div className="main-col">
          <div className="repo-head">
            <h3 className="m0">
              <a className="repo-name-link" href={repo.html_url} target="_blank" rel="noreferrer noopener" onClick={stop}>
                {repo.full_name}
              </a>
            </h3>
            {repoFeedback && (
              <span className={`tag ${repoFeedback.state === "done" ? "ok" : "peach"}`}>Repo {feedbackStateLabel(repoFeedback.state)}</span>
            )}
          </div>
          <div className="repo-feedback-row">
            {repoFeedback ? (
              <>
                <span className="small">Future scans will skip this repository and its issues.</span>
                <button
                  type="button"
                  className="btn ghost sm"
                  disabled={repoBusy}
                  onClick={(event) => {
                    event.stopPropagation();
                    onRemoveFeedback(repoFeedback);
                  }}
                >
                  {repoBusy ? "Undoing…" : "Undo repo decision"}
                </button>
              </>
            ) : (
              <>
                <span className="small">Exclude repo from future scans:</span>
                <button
                  type="button"
                  className="btn ghost sm"
                  disabled={repoBusy}
                  title="Mark this repository as done — hide it and its issues from future scan results"
                  onClick={(event) => {
                    event.stopPropagation();
                    onSetRepoFeedback(repoSnapshot, "done");
                  }}
                >
                  Done with repo
                </button>
                <button
                  type="button"
                  className="btn ghost sm"
                  disabled={repoBusy}
                  title="Not interested in this repository — hide it and its issues from future scan results"
                  onClick={(event) => {
                    event.stopPropagation();
                    onSetRepoFeedback(repoSnapshot, "not_interested");
                  }}
                >
                  Not interested in repo
                </button>
              </>
            )}
          </div>
          <div className="meta">{metaLine}</div>
          {description && <div className="desc">{description}</div>}
          {repo.topics.length > 0 && (
            <div className="tag-row">
              {repo.topics.slice(0, 5).map((topic) => (
                <span key={topic} className="tag">
                  {topic}
                </span>
              ))}
            </div>
          )}
          <div className="row between mt8">
            <div className="small">
              {speedDescription(repo.maintainer_speed, repo.median_merge_hours)} · {friendlinessDescription(repo.first_time_friendliness)} ·{" "}
              {openPrsDescription(repo.open_prs)} · updated {timeAgo(repo.last_pushed_at)}
            </div>
            <button
              type="button"
              className="link-toggle"
              aria-expanded={expanded}
              onClick={(event) => {
                event.stopPropagation();
                setExpanded((prev) => !prev);
              }}
            >
              {expanded ? "Hide signals & CONTRIBUTING ▲" : "Signals & CONTRIBUTING ▼"}
            </button>
          </div>
        </div>
        <div className="item-side">
          <div className="score" title={`Repo fit score: ${repo.repo_fit_score}/100 (LLM fit + deterministic repo signals)`}>
            {repo.repo_fit_score}
            <small>REPO FIT</small>
          </div>
          <button
            type="button"
            className="btn ghost sm"
            onClick={(event) => {
              event.stopPropagation();
              onViewIssues(repo.full_name);
            }}
          >
            View issues
          </button>
        </div>
      </article>

      {expanded && (
        <div className="repo-details">
          {repo.why_contribute && <p className="repo-why">{repo.why_contribute}</p>}

          <div className="repo-signals">
            <span
              className={`signal-badge speed-${repo.maintainer_speed}`}
              title={`Median time from PR open to merge/close across the last ${repo.closed_prs_sampled} closed PRs`}
            >
              {speedDescription(repo.maintainer_speed, repo.median_merge_hours)}
            </span>
            <span
              className={`signal-badge ${friendlinessClass(repo.first_time_friendliness)}`}
              title={`${repo.outside_merged_prs} of ${repo.merged_prs_sampled} merged PRs came from outside contributors (${repo.closed_prs_sampled} closed PRs sampled, bots excluded)`}
            >
              {friendlinessDescription(repo.first_time_friendliness)}
            </span>
            <span className={`signal-badge ${activityClass(repo.commits_last_30d)}`} title="Commits pushed in the last 30 days (capped at 100)">
              {repo.commits_last_30d == null ? "commits unknown" : `${repo.commits_last_30d} commits / 30d`}
            </span>
            <span className={`signal-badge ${backlogClass(repo.open_prs)}`} title="Open pull requests (100+ means a congested queue)">
              {openPrsDescription(repo.open_prs)}
            </span>
            <span className={`signal-badge ${repo.has_contributing ? "good" : "neutral"}`}>
              {repo.has_contributing ? repo.contributing_path || "CONTRIBUTING" : "No CONTRIBUTING file"}
            </span>
            <span className="signal-badge neutral" title="Open good-first-issue and help-wanted issues">
              {repo.open_beginner_issues_count} starter issue{repo.open_beginner_issues_count === 1 ? "" : "s"}
            </span>
          </div>

          {starterIssues.length > 0 && (
            <>
              <div className="label">
                Starter issues <span>Sorted by issue fit</span>
              </div>
              <ul className="issue-list">
                {starterIssues.map((ranked) => {
                  const { issue } = ranked;
                  const saved = isBookmarked(issue.url);
                  const feedbackKey = issueFeedbackKey(ranked);
                  return (
                    <li key={issue.number} className="issue-row">
                      <div className="mini-score" title={`Fit score ${ranked.fit_score}/100`}>
                        {ranked.fit_score}
                      </div>
                      <div className="issue-main">
                        <a className="issue-title" href={issue.url} target="_blank" rel="noreferrer noopener">
                          {issue.title} <span className="issue-number">#{issue.number}</span>
                        </a>
                        <p className="issue-summary">{ranked.summary}</p>
                        <div className="issue-tags">
                          <span className="tag" title="Estimated effort">
                            {ranked.estimated_effort}
                          </span>
                          {ranked.skills_needed.slice(0, 4).map((skill) => (
                            <span key={skill} className="tag">
                              {skill}
                            </span>
                          ))}
                          {ranked.red_flags.length > 0 && (
                            <span className="tag peach" title={ranked.red_flags.join("; ")}>
                              {ranked.red_flags.length} red flag{ranked.red_flags.length === 1 ? "" : "s"}
                            </span>
                          )}
                          {(ranked.preference_delta || 0) !== 0 && (
                            <span
                              className={`pill pref ${(ranked.preference_delta || 0) > 0 ? "up" : "down"}`}
                              title={`Soft preference nudge from your feedback history (${(ranked.preference_delta || 0) > 0 ? "+" : ""}${ranked.preference_delta})`}
                            >
                              {(ranked.preference_delta || 0) > 0 ? "+" : ""}
                              {ranked.preference_delta} pref
                            </span>
                          )}
                          {ranked.exploration && (
                            <span className="pill explore" title="Exploration pick: preference weighting is skipped to keep fresh ideas in the feed">
                              Explore
                            </span>
                          )}
                          {ranked.deterministic && (
                            <span className="pill det" title="Scored deterministically from GitHub signals without the AI model">
                              Deterministic score
                            </span>
                          )}
                          {issue.comments_count > 0 && <span className="issue-comment-count">{issue.comments_count} comments</span>}
                          {issue.updated_at && <span className="issue-comment-count">updated {timeAgo(issue.updated_at)}</span>}
                        </div>
                        <FeedbackActions
                          ranked={ranked}
                          feedback={feedbackByKey.get(feedbackKey)}
                          busy={feedbackBusyKey === feedbackKey}
                          onSetFeedback={onSetFeedback}
                          onRemoveFeedback={onRemoveFeedback}
                        />
                      </div>
                      <div className="issue-actions">
                        <button type="button" className="btn ghost sm" onClick={() => onOpen(ranked)}>
                          {ranked.game_plan ? "Game plan" : "Details"}
                        </button>
                        <BookmarkButton
                          active={saved}
                          busy={bookmarkBusyUrl === issue.url}
                          onClick={() => onToggleBookmark(ranked)}
                        />
                      </div>
                    </li>
                  );
                })}
              </ul>
            </>
          )}

          {remainingStarterIssues > 0 && (
            <div className="repo-more-link">
              <a href={moreIssuesUrl} target="_blank" rel="noreferrer noopener">
                Browse {remainingStarterIssues} more starter issue{remainingStarterIssues === 1 ? "" : "s"} on GitHub ↗
              </a>
            </div>
          )}

          <div className="contributing-box">
            <div className="contributing-head">
              <div>
                <span className="contributing-kicker">CONTRIBUTING CONTEXT</span>
                <h4 className="contributing-title">
                  {repo.has_contributing && repo.contributing_path ? repo.contributing_path : "No CONTRIBUTING file detected"}
                </h4>
              </div>
              <div className="contributing-actions">
                {contributingUrl && (
                  <a className="btn ghost sm" href={contributingUrl} target="_blank" rel="noreferrer noopener">
                    Open guide ↗
                  </a>
                )}
                <button type="button" className="btn ghost sm" onClick={copyPrompt}>
                  {copied ? "Copied ✓" : copyError ? "Copy failed — select manually" : "Copy context prompt"}
                </button>
              </div>
            </div>
            {repo.contributing_excerpt ? (
              <pre className="contributing-excerpt">{repo.contributing_excerpt}</pre>
            ) : (
              <p className="contributing-empty">
                {repo.has_contributing
                  ? "No readable text excerpt was captured from the contributing guide."
                  : "No CONTRIBUTING guide was found — check the README and recent merged PRs for expectations."}
              </p>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
