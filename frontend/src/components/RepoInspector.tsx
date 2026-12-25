import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { ApiError, api } from "../api";
import { issueFeedbackKey } from "../lib/feedback";
import {
  formatCompact,
  friendlinessDescription,
  openPrsDescription,
  speedDescription,
  timeAgo,
} from "../lib/format";
import { renderMarkdown } from "../lib/markdown";
import type {
  CiStatus,
  FeedbackState,
  InspectedIssue,
  InspectorOpportunity,
  InspectorOpportunityCategory,
  IssueFeedback,
  RankedIssue,
  RepoInspectResult,
} from "../types";
import BookmarkButton from "./BookmarkButton";
import FeedbackActions from "./FeedbackActions";
import { IconGithub, IconSparkle } from "./icons";

const FALLBACK_QUICK_PICKS = ["kingrishabdugar/fizzdoc", "d-kavinraja/openbridge"];

const CI_STATUS_LABEL: Record<CiStatus, string> = {
  passing: "CI passing",
  failing: "CI failing",
  running: "CI running",
  configured: "CI configured",
  none: "No CI workflow",
  unknown: "CI unknown",
};

const OPPORTUNITY_CATEGORY_LABEL: Record<InspectorOpportunityCategory, string> = {
  ci: "CI",
  tests: "Tests",
  docs: "Docs",
  code: "Code",
  dx: "DX",
};

interface Props {
  clientId: string;
  feedback: IssueFeedback[];
  feedbackByKey: Map<string, IssueFeedback>;
  feedbackBusyKey: string | null;
  onSetFeedback: (issue: RankedIssue, state: FeedbackState) => void;
  onRemoveFeedback: (feedback: IssueFeedback) => void;
  isBookmarked: (url: string) => boolean;
  onToggleBookmark: (issue: RankedIssue) => void;
  bookmarkBusyUrl: string | null;
}

export default function RepoInspector({
  clientId,
  feedback,
  feedbackByKey,
  feedbackBusyKey,
  onSetFeedback,
  onRemoveFeedback,
  isBookmarked,
  onToggleBookmark,
  bookmarkBusyUrl,
}: Props) {
  const [repoInput, setRepoInput] = useState("");
  const [maxIssues, setMaxIssues] = useState(8);
  const [includeAiIdeas, setIncludeAiIdeas] = useState(true);
  const [result, setResult] = useState<RepoInspectResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<"issues" | "opportunities">("issues");
  const [expandedIssue, setExpandedIssue] = useState<number | null>(null);
  const [expandedOpportunity, setExpandedOpportunity] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      abortRef.current?.abort();
    },
    [],
  );

  const recentDoneRepos = useMemo(() => {
    const names: string[] = [];
    const seen = new Set<string>();
    for (const item of feedback) {
      if (item.state !== "done") continue;
      const name = item.repo_full_name?.trim();
      if (!name) continue;
      const key = name.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      names.push(name);
      if (names.length >= 6) break;
    }
    return names;
  }, [feedback]);

  const quickPicks = recentDoneRepos.length > 0 ? recentDoneRepos : FALLBACK_QUICK_PICKS;

  const inspect = useCallback(
    async (targetRepo?: string) => {
      const target = (targetRepo ?? repoInput).trim();
      if (!target) {
        setError("Enter a GitHub repository as owner/repo or paste its GitHub URL.");
        return;
      }
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setLoading(true);
      setError(null);
      try {
        const data = await api.inspectRepo(
          { repo: target, max_issues: maxIssues, include_ai_ideas: includeAiIdeas },
          clientId,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setResult(data);
        setExpandedIssue(null);
        setExpandedOpportunity(null);
        setTab(data.issues.length > 0 ? "issues" : data.opportunities.length > 0 ? "opportunities" : "issues");
      } catch (err) {
        if (controller.signal.aborted || (err as Error).name === "AbortError") return;
        setError(err instanceof ApiError || err instanceof Error ? err.message : "Could not inspect that repository.");
      } finally {
        if (abortRef.current === controller) {
          abortRef.current = null;
          setLoading(false);
        }
      }
    },
    [clientId, includeAiIdeas, maxIssues, repoInput],
  );

  const onSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void inspect();
  };

  const runQuickPick = (fullName: string) => {
    setRepoInput(fullName);
    void inspect(fullName);
  };

  const renderIssueCard = (item: InspectedIssue) => {
    const { issue } = item;
    const feedbackKey = issueFeedbackKey(item);
    const expanded = expandedIssue === issue.number;
    const saved = isBookmarked(issue.url);
    return (
      <article key={`${issue.repo_full_name}#${issue.number}`} className="item inspector-card">
        <div className="main-col">
          <div className="meta">
            #{issue.number} · {item.estimated_effort} · testability {item.testability} · updated {timeAgo(issue.updated_at)}
          </div>
          <div className="title">
            <a className="inspector-title-link" href={issue.url} target="_blank" rel="noreferrer noopener">
              {issue.title}
            </a>
          </div>
          <div className="desc">{item.summary}</div>
          <div className="tag-row">
            <span
              className={`pill testability-${item.testability}`}
              title={item.testability_reason || `Testability: ${item.testability}`}
            >
              Testability: {item.testability}
            </span>
            {issue.labels.slice(0, 4).map((label) => (
              <span key={label} className="tag peach">
                {label}
              </span>
            ))}
            {item.red_flags.length > 0 && (
              <span className="tag peach" title={item.red_flags.join("; ")}>
                {item.red_flags.length} red flag{item.red_flags.length === 1 ? "" : "s"}
              </span>
            )}
            {item.deterministic && (
              <span className="pill det" title="Scored deterministically from GitHub signals without the AI model">
                Deterministic score
              </span>
            )}
          </div>
          {item.testability_reason && <div className="small mt8">{item.testability_reason}</div>}
          {item.red_flags.length > 0 && (
            <div className="small inspector-flags">
              <b>Watch:</b> {item.red_flags.join(" · ")}
            </div>
          )}
          <div className="row inspector-actions-row">
            <FeedbackActions
              ranked={item}
              feedback={feedbackByKey.get(feedbackKey)}
              busy={feedbackBusyKey === feedbackKey}
              onSetFeedback={onSetFeedback}
              onRemoveFeedback={onRemoveFeedback}
            />
            {item.game_plan && (
              <button
                type="button"
                className="btn ghost sm"
                aria-expanded={expanded}
                onClick={() => setExpandedIssue(expanded ? null : issue.number)}
              >
                {expanded ? "Hide PR game plan ▲" : "PR game plan ▼"}
              </button>
            )}
          </div>
          {expanded && item.game_plan && (
            <div className="inspector-plan">
              <div className="label m0">PR game plan</div>
              {item.game_plan.files_to_read.length > 0 && (
                <div className="files-to-read">
                  <div className="label m0">Read first</div>
                  <div className="file-chips">
                    {item.game_plan.files_to_read.map((file) => (
                      <code key={file} className="file-chip">
                        {file}
                      </code>
                    ))}
                  </div>
                </div>
              )}
              <div
                className="markdown plan-md"
                dangerouslySetInnerHTML={{ __html: renderMarkdown(item.game_plan.steps_markdown) }}
              />
            </div>
          )}
        </div>
        <div className="item-side">
          <div className={`score score-tier-${item.fit_score >= 80 ? "high" : item.fit_score >= 60 ? "mid" : "low"}`} title={`Issue fit score: ${item.fit_score}/100`}>
            {item.fit_score}
            <small>ISSUE FIT</small>
          </div>
          <div className="item-side-actions">
            <BookmarkButton
              active={saved}
              busy={bookmarkBusyUrl === issue.url}
              withLabel
              onClick={() => onToggleBookmark(item)}
            />
          </div>
        </div>
      </article>
    );
  };

  const renderOpportunityCard = (opp: InspectorOpportunity, index: number) => {
    const key = `${opp.title}-${index}`;
    const expanded = expandedOpportunity === key;
    return (
      <article key={key} className="item inspector-card inspector-opportunity">
        <div className="main-col">
          <div className="tag-row inspector-opp-tags">
            <span className={`tag category-${opp.category}`}>{OPPORTUNITY_CATEGORY_LABEL[opp.category]}</span>
            <span className="tag" title="Estimated effort">
              {opp.effort}
            </span>
            {opp.evidence_path && <code className="file-chip">{opp.evidence_path}</code>}
          </div>
          <div className="title">{opp.title}</div>
          <div className="inspector-evidence">
            <b>Evidence:</b> {opp.evidence}
          </div>
          <div className="desc">
            <b>Why mergeable:</b> {opp.why_mergeable}
          </div>
          <div className="row inspector-actions-row">
            <button
              type="button"
              className="btn ghost sm"
              aria-expanded={expanded}
              onClick={() => setExpandedOpportunity(expanded ? null : key)}
            >
              {expanded ? "Hide PR plan ▲" : "View PR plan ▼"}
            </button>
          </div>
          {expanded && (
            <div className="inspector-plan">
              <div className="label m0">Proposed PR steps</div>
              <ol className="inspector-steps">
                {opp.proposed_pr_steps.map((step, stepIndex) => (
                  <li key={stepIndex}>{step}</li>
                ))}
              </ol>
            </div>
          )}
        </div>
        <div className="item-side">
          <span className="pill">Unfiled PR</span>
        </div>
      </article>
    );
  };

  const modeBadge = result ? (
    result.mode === "ai" ? (
      <span className="mode-badge ai" title="Analyzed with the configured AI model">
        <IconSparkle size={13} /> AI mode
      </span>
    ) : (
      <span
        className="mode-badge deterministic"
        title={result.mode_reason || "AI unavailable; deterministic analysis from GitHub signals."}
      >
        Deterministic mode
      </span>
    )
  ) : null;

  const stackLine = result ? result.stack.join(" · ") || result.repo.language || "Unknown" : "";

  return (
    <>
      <div className="eyebrow">04 / REPOSITORY INSPECTOR</div>
      <h1 className="h-page">Inspect any repository</h1>
      <p className="sub">
        Check repo health, ranked open issues with evidence-backed PR game plans, and proactive unfiled PR ideas before you invest time.
      </p>

      <form className="inspector-form mt16" onSubmit={onSubmit}>
        <div className="inspector-input-row">
          <IconGithub size={17} />
          <input
            className="input inspector-input"
            type="text"
            value={repoInput}
            onChange={(event) => setRepoInput(event.target.value)}
            placeholder="owner/repo or https://github.com/owner/repo"
            aria-label="GitHub repository"
            spellCheck={false}
            autoComplete="off"
          />
          <button type="submit" className="btn" disabled={loading}>
            {loading ? "Inspecting…" : "Inspect repo"}
          </button>
        </div>
        <div className="inspector-options">
          <label className="inspector-option">
            <span>Open issues</span>
            <select
              className="input inspector-select"
              value={maxIssues}
              onChange={(event) => setMaxIssues(Number(event.target.value))}
              disabled={loading}
              aria-label="Maximum open issues to analyze"
            >
              <option value={5}>Up to 5</option>
              <option value={8}>Up to 8</option>
              <option value={15}>Up to 15</option>
              <option value={30}>Up to 30</option>
            </select>
          </label>
          <label className="check inspector-check">
            <input
              type="checkbox"
              checked={includeAiIdeas}
              onChange={(event) => setIncludeAiIdeas(event.target.checked)}
              disabled={loading}
            />
            <span>Propose unfiled PR opportunities</span>
          </label>
        </div>
        <div className="inspector-quickpicks">
          <span className="small">{recentDoneRepos.length > 0 ? "Recent done repos:" : "Quick picks:"}</span>
          {quickPicks.map((fullName) => (
            <button
              key={fullName}
              type="button"
              className="chip"
              disabled={loading}
              onClick={() => runQuickPick(fullName)}
            >
              {fullName}
            </button>
          ))}
        </div>
      </form>

      {error && (
        <div className="warnbar mt16" role="alert">
          <b>Inspection failed:</b> {error}
        </div>
      )}

      {loading && !result && <div className="loading-row">Loading repository health, open issues, and PR opportunities…</div>}
      {loading && result && <div className="loading-row">Refreshing inspection…</div>}

      {result && (
        <div className="inspector-result mt16">
          <section className="inspector-health" aria-label="Repository health">
            <div className="inspector-health-head">
              <div className="inspector-repo-title">
                <div className="row">
                  <h2 className="m0">
                    <a href={result.repo.html_url} target="_blank" rel="noreferrer noopener">
                      {result.repo.full_name}
                    </a>
                  </h2>
                  {modeBadge}
                </div>
                {result.repo.description && <p className="sub m0 mt8">{result.repo.description}</p>}
                <div className="small mt8">
                  {formatCompact(result.repo.stars)} stars · {formatCompact(result.repo.forks)} forks ·{" "}
                  {result.license || result.repo.license || "No license"} · inspected {timeAgo(result.inspected_at)}
                  {result.hidden_by_feedback > 0 ? ` · ${result.hidden_by_feedback} hidden by your feedback` : ""}
                </div>
              </div>
              <a
                className="btn ghost sm"
                href={`${result.repo.html_url}/issues`}
                target="_blank"
                rel="noreferrer noopener"
              >
                Open issues on GitHub ↗
              </a>
            </div>

            <div className="inspector-health-grid">
              <div className="inspector-health-cell inspector-health-wide">
                <span className="inspector-health-label">Stack</span>
                <span className="inspector-health-value">{stackLine}</span>
              </div>
              <div className="inspector-health-cell">
                <span className="inspector-health-label">Last updated</span>
                <span className="inspector-health-value" title={result.last_pushed_at || result.repo.pushed_at || undefined}>
                  {timeAgo(result.last_pushed_at || result.repo.pushed_at)}
                </span>
              </div>
              <div className="inspector-health-cell">
                <span className="inspector-health-label">CI status</span>
                <span
                  className={`signal-badge ci-${result.ci_status}`}
                  title={
                    result.ci_workflows.length > 0
                      ? `Workflows: ${result.ci_workflows.join(", ")}`
                      : "No GitHub Actions workflow files detected in the repository tree"
                  }
                >
                  {CI_STATUS_LABEL[result.ci_status]}
                </span>
              </div>
              <div className="inspector-health-cell">
                <span className="inspector-health-label">Open PRs</span>
                <span className="inspector-health-value">{openPrsDescription(result.open_prs)}</span>
              </div>
              <div className="inspector-health-cell inspector-health-wide">
                <span className="inspector-health-label">Merge signals</span>
                <span className="inspector-health-value">
                  {speedDescription(result.maintainer_speed, result.median_merge_hours)} ·{" "}
                  {friendlinessDescription(result.first_time_friendliness)}
                </span>
                <span className="small">
                  {result.outside_merged_prs} of {result.merged_prs_sampled} merged PRs from outside contributors ·{" "}
                  {result.closed_prs_sampled} closed PRs sampled
                </span>
              </div>
              <div className="inspector-health-cell">
                <span className="inspector-health-label">Activity</span>
                <span className="inspector-health-value">
                  {result.commits_last_30d == null ? "Commits unknown" : `${result.commits_last_30d} commits / 30d`}
                </span>
              </div>
              <div className="inspector-health-cell">
                <span className="inspector-health-label">Tests</span>
                <span className={`inspector-health-value ${result.has_tests ? "good" : "warn"}`}>
                  {result.has_tests ? "Test suite detected" : "No tests detected"}
                </span>
              </div>
              <div className="inspector-health-cell">
                <span className="inspector-health-label">Contributing</span>
                <span className={`inspector-health-value ${result.has_contributing ? "good" : "warn"}`}>
                  {result.has_contributing ? result.contributing_path || "CONTRIBUTING present" : "No CONTRIBUTING file"}
                </span>
              </div>
            </div>

            {result.warnings.length > 0 && (
              <div className="warnbar mt14">
                <b>{result.warnings.length} warning{result.warnings.length === 1 ? "" : "s"}:</b>{" "}
                {result.warnings.join(" ")}
              </div>
            )}
          </section>

          <div className="tabs mt16" role="tablist" aria-label="Inspector results">
            <button
              type="button"
              role="tab"
              aria-selected={tab === "issues"}
              className={`tab ${tab === "issues" ? "on" : ""}`}
              onClick={() => setTab("issues")}
            >
              Open issues · {result.issues.length}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === "opportunities"}
              className={`tab ${tab === "opportunities" ? "on" : ""}`}
              onClick={() => setTab("opportunities")}
            >
              AI-found opportunities · {result.opportunities.length}
            </button>
          </div>

          {tab === "issues" && (
            <>
              {result.issues.length > 0 ? (
                <div className="list">{result.issues.map(renderIssueCard)}</div>
              ) : (
                <div className="empty">
                  <h3>No open issues to analyze</h3>
                  <p className="muted empty-text">
                    {result.hidden_by_feedback > 0
                      ? `${result.hidden_by_feedback} issue${result.hidden_by_feedback === 1 ? " was" : "s were"} hidden by your previous feedback. Undo feedback to see them again.`
                      : "This repository returned no open issues (pull requests are excluded). Check the proactive opportunities tab for unfiled PR ideas."}
                  </p>
                </div>
              )}
            </>
          )}

          {tab === "opportunities" && (
            <>
              {result.opportunities.length > 0 ? (
                <div className="list">
                  {result.opportunities.map((opp, index) => renderOpportunityCard(opp, index))}
                </div>
              ) : (
                <div className="empty">
                  <h3>No proactive PR opportunities</h3>
                  <p className="muted empty-text">
                    {includeAiIdeas
                      ? "No unfiled PR ideas were proposed for this repository. Try inspecting another repo or increasing the context available."
                      : "AI-proposed opportunities were turned off. Re-run the inspection with 'Propose unfiled PR opportunities' enabled."}
                  </p>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </>
  );
}
