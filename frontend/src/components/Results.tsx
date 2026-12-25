import { useMemo, type KeyboardEvent } from "react";
import { issueFeedbackKey } from "../lib/feedback";
import { reasonLabel } from "../lib/format";
import type { FeedbackState, IssueFeedback, RankedIssue, RepoMeta, ScanResult } from "../types";
import AITraceViewer from "./AITraceViewer";
import BookmarkButton from "./BookmarkButton";
import FeedbackActions from "./FeedbackActions";
import RepoCard from "./RepoCard";
import TopBar from "./TopBar";

export type ResultTab = "repos" | "issues";

interface Props {
  result: ScanResult;
  tab: ResultTab;
  onTabChange: (tab: ResultTab) => void;
  repoFilter: string | null;
  onRepoFilterChange: (repo: string | null) => void;
  onOpen: (issue: RankedIssue) => void;
  onEditSearch: () => void;
  isBookmarked: (url: string) => boolean;
  onToggleBookmark: (issue: RankedIssue) => void;
  bookmarkBusyUrl: string | null;
  feedbackByKey: Map<string, IssueFeedback>;
  feedbackBusyKey: string | null;
  onSetFeedback: (issue: RankedIssue, state: FeedbackState) => void;
  onRemoveFeedback: (feedback: IssueFeedback) => void;
  onSetRepoFeedback: (repo: RepoMeta, state: FeedbackState) => void;
}

export default function Results({
  result,
  tab,
  onTabChange,
  repoFilter,
  onRepoFilterChange,
  onOpen,
  onEditSearch,
  isBookmarked,
  onToggleBookmark,
  bookmarkBusyUrl,
  feedbackByKey,
  feedbackBusyKey,
  onSetFeedback,
  onRemoveFeedback,
  onSetRepoFeedback,
}: Props) {
  const { stats, profile } = result;

  const allIssues = useMemo(
    () =>
      result.repos
        .flatMap((repoEntry) => repoEntry.issues)
        .sort((a, b) => b.fit_score - a.fit_score),
    [result.repos],
  );
  const totalIssues = allIssues.length;
  const hasTopRepos = result.top_repos.length > 0;
  // Older scans have no repo-level rankings; fall back to the flat issue list.
  const legacyFallback = !hasTopRepos && totalIssues > 0;
  const activeTab: ResultTab = legacyFallback ? "issues" : tab;
  const repoCount = result.top_repos.length || result.repos.length;
  const fallbacks = stats.repo_scoring_fallbacks || 0;

  const warnings = useMemo(() => {
    const list = [...result.warnings];
    if (fallbacks > 0) {
      list.unshift(`${fallbacks} repo score${fallbacks === 1 ? "" : "s"} used a deterministic fallback heuristic.`);
    }
    return list;
  }, [result.warnings, fallbacks]);

  const rejections = Object.entries(stats.rejection_counts).sort((a, b) => b[1] - a[1]);
  const insights: string[] = [];
  if ((stats.hidden_by_feedback || 0) > 0) insights.push(`${stats.hidden_by_feedback} hidden by prior feedback`);
  if ((stats.deduped_issues || 0) > 0) insights.push(`${stats.deduped_issues} duplicate issue${stats.deduped_issues === 1 ? "" : "s"} deduped`);
  if ((stats.deterministic_issues || 0) > 0) insights.push(`${stats.deterministic_issues} deterministic fallback score${stats.deterministic_issues === 1 ? "" : "s"}`);
  if ((stats.preference_adjusted || 0) > 0) insights.push(`${stats.preference_adjusted} soft preference adjustment${stats.preference_adjusted === 1 ? "" : "s"}`);
  if ((stats.exploration_picks || 0) > 0) insights.push(`${stats.exploration_picks} exploration pick${stats.exploration_picks === 1 ? "" : "s"}`);
  const visibleRepos = repoFilter ? result.top_repos.filter((repo) => repo.full_name === repoFilter) : result.top_repos;
  const visibleIssues = repoFilter ? allIssues.filter((ranked) => ranked.repo.full_name === repoFilter) : allIssues;

  const nicheTerms = new Set(
    (profile.niche || "")
      .split(",")
      .map((term) => term.trim().toLowerCase())
      .filter(Boolean),
  );
  const domainChips = (profile.domains || []).filter((domain) => {
    const lower = domain.toLowerCase();
    return lower !== (profile.niche || "").toLowerCase() && !nicheTerms.has(lower);
  });
  const languagesLine = Object.entries(profile.languages)
    .slice(0, 4)
    .map(([language, share]) => `${language} ${Math.round(share * 100)}%`)
    .join(" · ");

  const heading = repoCount > 0 ? `${repoCount} repo${repoCount === 1 ? "" : "s"} worth your time` : "No repos matched this round";
  const subtitle =
    totalIssues > 0
      ? `${totalIssues} starter issue${totalIssues === 1 ? "" : "s"} across the repositories that best fit your stack.`
      : "No starter issues survived the deterministic health filters. Try a wider star range or a different stack.";

  const viewIssuesFor = (fullName: string) => {
    onRepoFilterChange(fullName);
    onTabChange("issues");
  };

  const onIssueKeyDown = (event: KeyboardEvent<HTMLElement>, ranked: RankedIssue) => {
    if (event.target !== event.currentTarget) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onOpen(ranked);
    }
  };

  const emptyState = (
    <div className="empty">
      <h3>Nothing survived the health filters</h3>
      <p className="muted empty-text">
        Try a different mix of skills (rubrics differ per stack), widen the star range, or check the spelling of the GitHub handle. Repos with 100+ open
        PRs, no recent pushes, or missing setup docs are dropped automatically.
      </p>
    </div>
  );

  return (
    <>
      <TopBar crumb="Scan results" />
      <div className="results">
        <div className="eyebrow">02 / SCAN RESULTS</div>
        <div className="page-head">
          <div>
            <h1 className="h-page">{heading}</h1>
            <p className="sub">{subtitle}</p>
          </div>
          <button type="button" className="btn ghost" onClick={onEditSearch}>
            ← Edit search
          </button>
        </div>

      {result.mode === "deterministic" && (
        <div className="mode-row">
          <span className="mode-badge deterministic" title={result.mode_reason || "The AI model was unavailable; results come from the deterministic GitHub-API-only pipeline."}>
            Deterministic mode — AI offline
          </span>
        </div>
      )}
      {result.mode === "hybrid" && (
        <div className="mode-row">
          <span className="mode-badge hybrid" title={result.mode_reason || "Some AI calls failed and fell back to deterministic scoring."}>
            Hybrid mode — AI fallback
          </span>
        </div>
      )}

      <div className="row tag-row profile-tags">
        {profile.handle && (
          <span className="tag ok" title="GitHub handle">
            @{profile.handle}
          </span>
        )}
        {profile.niche && (
          <span className="tag" title="Niche / focus">
            {profile.niche}
          </span>
        )}
        {domainChips.slice(0, 6).map((domain) => (
          <span key={domain} className="tag" title="Domain focus used for queries and scoring">
            {domain}
          </span>
        ))}
        {profile.skills.map((skill) => (
          <span key={skill} className="tag">
            {skill}
          </span>
        ))}
      </div>
      {languagesLine && (
        <div className="small mt8" title="Share of recent public repository activity">
          Public repo languages: {languagesLine}
        </div>
      )}
      {profile.note && <div className="small mt8">{profile.note}</div>}

      <section className="stats" aria-label="Scan statistics">
        <div className="stat" title={fallbacks > 0 ? `${fallbacks} score${fallbacks === 1 ? "" : "s"} used a deterministic fallback` : undefined}>
          <b>{stats.repos_scored}</b>
          <span>Repos scored</span>
        </div>
        <div className="stat">
          <b>{stats.issues_scored}</b>
          <span>Issues scored</span>
        </div>
        <div className="stat">
          <b>{stats.issues_checked}</b>
          <span>Issues checked</span>
        </div>
        <div className="stat">
          <b>{stats.duration_seconds.toFixed(1)}s</b>
          <span>Scan time</span>
        </div>
        <div className="stat">
          <b>{warnings.length}</b>
          <span>Scan warnings</span>
        </div>
      </section>
      {insights.length > 0 && <div className="small scan-insights">{insights.join(" · ")}</div>}

      {warnings.length > 0 && (
        <div className="warnbar">
          <b>
            {warnings.length} scan warning{warnings.length === 1 ? "" : "s"}.
          </b>{" "}
          {warnings.join(" ")}
        </div>
      )}

      {(rejections.length > 0 || result.github_queries.length > 0 || result.web_queries.length > 0 || (result.trace && result.trace.length > 0)) && (
        <div className="result-tools">
          {rejections.length > 0 && (
            <details className="fold">
              <summary>
                Filtered out before scoring ({rejections.reduce((sum, [, count]) => sum + count, 0)})
              </summary>
              <div className="fold-body rejection-row">
                <span className="rejection-label">Dropped by deterministic filters:</span>
                {rejections.map(([code, count]) => (
                  <span key={code} className="rejection-chip" title={code}>
                    {reasonLabel(code)} <strong>{count}</strong>
                  </span>
                ))}
              </div>
            </details>
          )}

          {(result.github_queries.length > 0 || result.web_queries.length > 0) && (
            <details className="fold">
              <summary>
                Search strategy used ({result.github_queries.length} GitHub quer{result.github_queries.length === 1 ? "y" : "ies"}
                {result.web_queries.length ? `, ${result.web_queries.length} web quer${result.web_queries.length === 1 ? "y" : "ies"}` : ""})
              </summary>
              <div className="fold-body queries-body">
                {result.github_queries.length > 0 && (
                  <div>
                    <span className="queries-title">GitHub repository search</span>
                    <ul>
                      {result.github_queries.map((query) => (
                        <li key={query}>
                          <code>{query}</code>
                          <a
                            href={`https://github.com/search?q=${encodeURIComponent(query)}&type=repositories`}
                            target="_blank"
                            rel="noreferrer noopener"
                          >
                            open ↗
                          </a>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {result.web_queries.length > 0 && (
                  <div>
                    <span className="queries-title">Web discovery</span>
                    <ul>
                      {result.web_queries.map((query) => (
                        <li key={query}>
                          <code>{query}</code>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            </details>
          )}

          {result.trace && result.trace.length > 0 && <AITraceViewer traces={result.trace} />}
        </div>
      )}

      {(hasTopRepos || totalIssues > 0) && (
        <div className="tabs" role="tablist" aria-label="Result view">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "repos"}
            className={`tab ${activeTab === "repos" ? "on" : ""}`}
            disabled={!hasTopRepos}
            title={hasTopRepos ? "Repo-first recommendations" : "This scan has no repo-level rankings"}
            onClick={() => onTabChange("repos")}
          >
            Best repos · {result.top_repos.length}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "issues"}
            className={`tab ${activeTab === "issues" ? "on" : ""}`}
            onClick={() => onTabChange("issues")}
          >
            All issues · {totalIssues}
          </button>
          {repoFilter && (
            <button type="button" className="tab tab-clear" onClick={() => onRepoFilterChange(null)} title="Clear repository filter">
              Clear filter ×
            </button>
          )}
        </div>
      )}

      {activeTab === "issues" && legacyFallback && (
        <div className="legacy-notice">
          This scan has no repo-level rankings (it was probably created before Best Repos existed). Showing all issues instead.
        </div>
      )}

      {activeTab === "repos" &&
        (hasTopRepos ? (
          visibleRepos.length > 0 ? (
            <div className="list">
              {visibleRepos.map((repo) => (
                <RepoCard
                  key={repo.full_name}
                  repo={repo}
                  onViewIssues={viewIssuesFor}
                  onOpen={onOpen}
                  isBookmarked={isBookmarked}
                  onToggleBookmark={onToggleBookmark}
                  bookmarkBusyUrl={bookmarkBusyUrl}
                  feedbackByKey={feedbackByKey}
                  feedbackBusyKey={feedbackBusyKey}
                  onSetFeedback={onSetFeedback}
                  onRemoveFeedback={onRemoveFeedback}
                  onSetRepoFeedback={onSetRepoFeedback}
                />
              ))}
            </div>
          ) : (
            <div className="empty">
              <h3>No repo matches this filter</h3>
              <p className="muted empty-text">Clear the repository filter to see every recommended repo again.</p>
              <button type="button" className="btn mt12" onClick={() => onRepoFilterChange(null)}>
                Clear filter
              </button>
            </div>
          )
        ) : (
          totalIssues === 0 && emptyState
        ))}

      {activeTab === "issues" &&
        (visibleIssues.length > 0 ? (
          <div className="list">
            {visibleIssues.map((ranked) => {
              const { issue, repo } = ranked;
              const saved = isBookmarked(issue.url);
              const feedbackKey = issueFeedbackKey(ranked);
              return (
                <article
                  key={`${repo.full_name}#${issue.number}`}
                  className="item issue-item"
                  role="button"
                  tabIndex={0}
                  aria-label={`Open issue: ${issue.title}`}
                  onClick={() => onOpen(ranked)}
                  onKeyDown={(event) => onIssueKeyDown(event, ranked)}
                >
                  <div className="main-col">
                    <div className="meta">
                      {repo.full_name} · #{issue.number} · {ranked.estimated_effort}
                    </div>
                    <div className="title">{issue.title}</div>
                    <div className="row tag-row">
                      {ranked.skills_needed.slice(0, 4).map((skill) => (
                        <span key={skill} className="tag">
                          {skill}
                        </span>
                      ))}
                      {issue.labels.slice(0, 3).map((label) => (
                        <span key={label} className="tag peach">
                          {label}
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
                    </div>
                    <FeedbackActions
                      ranked={ranked}
                      feedback={feedbackByKey.get(feedbackKey)}
                      busy={feedbackBusyKey === feedbackKey}
                      onSetFeedback={onSetFeedback}
                      onRemoveFeedback={onRemoveFeedback}
                    />
                  </div>
                  <div className="item-side">
                    <div className="score" title={`Issue fit score: ${ranked.fit_score}/100`}>
                      {ranked.fit_score}
                      <small>ISSUE FIT</small>
                    </div>
                    <div className="item-side-actions">
                      {ranked.game_plan && <span className="pill">Game plan</span>}
                      <BookmarkButton
                        active={saved}
                        busy={bookmarkBusyUrl === issue.url}
                        onClick={() => onToggleBookmark(ranked)}
                      />
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        ) : repoFilter ? (
          <div className="empty">
            <h3>No scored issues for {repoFilter}</h3>
            <p className="muted empty-text">That repository passed health checks, but none of its starter issues survived issue-level scoring.</p>
            <button type="button" className="btn mt12" onClick={() => onRepoFilterChange(null)}>
              Clear filter
            </button>
          </div>
        ) : (
          emptyState
        ))}
      </div>
    </>
  );
}
