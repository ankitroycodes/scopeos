import { useMemo, useState } from "react";
import { formatDate } from "../lib/format";
import { feedbackStateLabel } from "../lib/feedback";
import type { FeedbackState, IssueFeedback, RankedIssue } from "../types";
import TopBar from "./TopBar";

type Filter = "all" | FeedbackState;

interface Props {
  feedback: IssueFeedback[];
  loading: boolean;
  busyKey: string | null;
  onOpenIssue: (issue: RankedIssue) => void;
  onUndo: (feedback: IssueFeedback) => void;
  onBrowse: () => void;
}

export default function FeedbackView({ feedback, loading, busyKey, onOpenIssue, onUndo, onBrowse }: Props) {
  const [filter, setFilter] = useState<Filter>("all");
  const doneCount = useMemo(() => feedback.filter((item) => item.state === "done").length, [feedback]);
  const skipCount = useMemo(() => feedback.filter((item) => item.state === "not_interested").length, [feedback]);
  const visible = useMemo(
    () => (filter === "all" ? feedback : feedback.filter((item) => item.state === filter)),
    [feedback, filter],
  );

  return (
    <>
      <TopBar crumb="Feedback" />
      <div className="eyebrow">04 / FEEDBACK HISTORY</div>
      <h1 className="h-page">Done &amp; not interested</h1>
      <p className="sub">
        Decisions are permanent across scans: issues and repos marked here are excluded from future results. Undo any decision to bring it back.
      </p>
      <div className="small mt14">
        {feedback.length} decision{feedback.length === 1 ? "" : "s"} · {doneCount} done · {skipCount} not interested
      </div>

      {loading && feedback.length === 0 && <div className="loading-row">Loading feedback history…</div>}

      {!loading && feedback.length === 0 && (
        <div className="empty mt20">
          <h3>No feedback recorded yet</h3>
          <p className="muted empty-text">Mark issues as Done or Not interested from scan results to tune future rankings and hide them from later scans.</p>
          <button type="button" className="btn mt12" onClick={onBrowse}>
            Start a scan
          </button>
        </div>
      )}

      {feedback.length > 0 && (
        <div className="tabs mt14" role="tablist" aria-label="Feedback filter">
          <button type="button" role="tab" aria-selected={filter === "all"} className={`tab ${filter === "all" ? "on" : ""}`} onClick={() => setFilter("all")}>
            All · {feedback.length}
          </button>
          <button type="button" role="tab" aria-selected={filter === "done"} className={`tab ${filter === "done" ? "on" : ""}`} onClick={() => setFilter("done")}>
            Done · {doneCount}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={filter === "not_interested"}
            className={`tab ${filter === "not_interested" ? "on" : ""}`}
            onClick={() => setFilter("not_interested")}
          >
            Not interested · {skipCount}
          </button>
        </div>
      )}

      {visible.length > 0 && (
        <div className="list mt20">
          {visible.map((item) => {
            const ranked = item.issue;
            const busy = busyKey === item.key;
            const stateLabel = feedbackStateLabel(item.state);
            const isRepo = item.target_type === "repo";
            const metaLine = [isRepo ? "Repository decision" : `${item.repo_full_name} · #${item.issue_number ?? "?"}`, `updated ${formatDate(item.updated_at)}`].join(" · ");
            return (
              <article
                key={item.id}
                className={`item feedback-item ${ranked ? "clickable" : ""}`}
                role={ranked ? "button" : undefined}
                tabIndex={ranked ? 0 : undefined}
                aria-label={ranked ? `Open issue: ${item.title}` : undefined}
                onClick={ranked ? () => onOpenIssue(ranked) : undefined}
                onKeyDown={
                  ranked
                    ? (event) => {
                        if (event.target !== event.currentTarget) return;
                        if (event.key === "Enter" || event.key === " ") {
                          event.preventDefault();
                          onOpenIssue(ranked);
                        }
                      }
                    : undefined
                }
              >
                <div className="main-col">
                  <div className="meta">{metaLine}</div>
                  <div className="title">
                    {item.title || item.repo_full_name} {!isRepo && <span className="muted issue-num">#{item.issue_number}</span>}
                  </div>
                  <div className="row tag-row">
                    <span className={`tag ${item.state === "done" ? "ok" : "peach"}`}>{stateLabel}</span>
                    <span className="tag">{isRepo ? "Repo excluded" : "Issue excluded"}</span>
                  </div>
                </div>
                <div className="item-side">
                  <button
                    type="button"
                    className="btn ghost sm"
                    disabled={busy}
                    onClick={(event) => {
                      event.stopPropagation();
                      onUndo(item);
                    }}
                  >
                    {busy ? "Undoing…" : "Undo"}
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}

      {feedback.length > 0 && visible.length === 0 && (
        <div className="empty mt20">
          <h3>No decisions in this filter</h3>
          <p className="muted empty-text">Switch to “All” to see every recorded decision.</p>
        </div>
      )}
    </>
  );
}
