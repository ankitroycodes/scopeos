import { useEffect, useRef, useState } from "react";
import { RULE_LABELS, buildContextPrompt, copyToClipboard, formatCompact, formatDate } from "../lib/format";
import { renderMarkdown } from "../lib/markdown";
import type { RankedIssue } from "../types";
import TopBar from "./TopBar";

interface Props {
  ranked: RankedIssue;
  bookmarked: boolean;
  bookmarkBusy?: boolean;
  onToggleBookmark: (issue: RankedIssue) => void;
  backLabel: string;
  onBack: () => void;
}

export default function IssueDetail({ ranked, bookmarked, bookmarkBusy = false, onToggleBookmark, backLabel, onBack }: Props) {
  const { issue, repo, game_plan: plan } = ranked;
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState(false);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    setCopied(false);
    setCopyError(false);
  }, [issue.url]);

  useEffect(
    () => () => {
      if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
    },
    [],
  );

  const copyPrompt = async () => {
    const ok = await copyToClipboard(buildContextPrompt(ranked));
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

  const facts: string[] = [];
  if (issue.author) facts.push(`Opened by @${issue.author}`);
  facts.push(`${issue.comments_count} comment${issue.comments_count === 1 ? "" : "s"}`);
  if (issue.updated_at) facts.push(`Updated ${formatDate(issue.updated_at)}`);
  facts.push(`${formatCompact(repo.stars)} stars`);

  const body = issue.body.trim();

  return (
    <>
      <TopBar crumb="Issue detail" back={{ label: backLabel, onClick: onBack }} />
      <div className="eyebrow">
        {repo.full_name.toUpperCase()} · #{issue.number}
      </div>
      <div className="detail-top">
        <div className="detail-main">
          <h1 className="h-issue">
            <a className="issue-title-link" href={issue.url} target="_blank" rel="noreferrer noopener">
              {issue.title}
            </a>
          </h1>
          <div className="row tag-row detail-tags">
            <span className="tag" title="Estimated effort">
              {ranked.estimated_effort}
            </span>
            {ranked.skills_needed.map((skill) => (
              <span key={skill} className="tag">
                {skill}
              </span>
            ))}
            {issue.labels.slice(0, 5).map((label) => (
              <span key={label} className="tag peach">
                {label}
              </span>
            ))}
          </div>
          <div className="small mt12">{facts.join(" · ")}</div>
          {ranked.red_flags.length > 0 && (
            <div className="warnbar mt14">
              <b>Things to watch:</b> {ranked.red_flags.join("; ")}
            </div>
          )}
        </div>

        <aside className="card score-card" aria-label="Issue fit score and actions">
          <div className="small score-card-label">ISSUE FIT</div>
          <div className="score-big">{ranked.fit_score}</div>
          <div className="small">OUT OF 100</div>
          <div className="score-actions">
            <a className="btn" href={issue.url} target="_blank" rel="noreferrer noopener">
              Open on GitHub ↗
            </a>
            <button type="button" className="btn ghost" onClick={() => void copyPrompt()}>
              {copied ? "Copied ✓" : copyError ? "Copy failed — select manually" : "Copy AI context"}
            </button>
            <button
              type="button"
              className="btn ghost"
              onClick={() => onToggleBookmark(ranked)}
              disabled={bookmarkBusy}
              aria-pressed={bookmarked}
            >
              {bookmarkBusy ? "Saving…" : bookmarked ? "✓ Saved · Remove" : "+ Save issue"}
            </button>
          </div>
        </aside>
      </div>

      <div className="grid single">
        <div>
          <section className="card">
            <h3>Original issue description</h3>
            {ranked.summary && (
              <p className="issue-why">
                <b>Why it fits:</b> {ranked.summary}
              </p>
            )}
            {body ? (
              <div className="markdown issue-md" dangerouslySetInnerHTML={{ __html: renderMarkdown(body) }} />
            ) : (
              <p className="muted issue-body-empty">No description was provided on GitHub.</p>
            )}
          </section>

          {plan ? (
            <section className="card mt20">
              <div className="row between">
                <h3 className="m0">Your PR game plan</h3>
                <span className="tag ok">Generated</span>
              </div>
              <p className="sub plan-sub">Keep the change small, reviewable, and easy to verify.</p>
              {plan.files_to_read.length > 0 && (
                <div className="files-to-read">
                  <div className="label m0">Read first</div>
                  <div className="file-chips">
                    {plan.files_to_read.map((file) => (
                      <code key={file} className="file-chip">
                        {file}
                      </code>
                    ))}
                  </div>
                </div>
              )}
              <div className="markdown plan-md" dangerouslySetInnerHTML={{ __html: renderMarkdown(plan.steps_markdown) }} />
            </section>
          ) : (
            <div className="empty mt20">
              <h3>No game plan for this issue</h3>
              <p className="muted empty-text">
                Game plans are generated for the top 3 matches in each scan. Save this issue to revisit it, or copy its context to explore it further.
              </p>
            </div>
          )}

          {ranked.health && ranked.health.rules.length > 0 && (
            <section className="card mt20">
              <h3>Deterministic health checks</h3>
              <div className="health-grid">
                {ranked.health.rules.map((rule) => (
                  <div key={rule.rule} className={`health-item ${rule.passed ? "ok" : "fail"}`} title={rule.detail}>
                    <span className="health-icon" aria-hidden="true">
                      {rule.passed ? "✓" : "✕"}
                    </span>
                    <span>
                      <strong>{RULE_LABELS[rule.rule] || rule.rule}</strong>
                      <small>{rule.detail}</small>
                    </span>
                  </div>
                ))}
              </div>
            </section>
          )}
        </div>
      </div>
    </>
  );
}
