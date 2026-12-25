import type { KeyboardEvent } from "react";
import type { Bookmark, RankedIssue } from "../types";
import TopBar from "./TopBar";

interface Props {
  bookmarks: Bookmark[];
  loading: boolean;
  onOpen: (issue: RankedIssue) => void;
  onRemove: (issue: RankedIssue) => void;
  onBrowse: () => void;
  bookmarkBusyUrl: string | null;
}

export default function SavedView({ bookmarks, loading, onOpen, onRemove, onBrowse, bookmarkBusyUrl }: Props) {
  const onRowKeyDown = (event: KeyboardEvent<HTMLElement>, ranked: RankedIssue) => {
    if (event.target !== event.currentTarget) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onOpen(ranked);
    }
  };

  return (
    <>
      <TopBar crumb="Saved issues" />
      <div className="eyebrow">03 / PERSONAL LIBRARY</div>
      <h1 className="h-page">Saved issues</h1>
      <p className="sub">Keep a shortlist of contributions you want to come back to.</p>
      <div className="small mt14">
        {bookmarks.length} bookmarked issue{bookmarks.length === 1 ? "" : "s"}
      </div>

      {loading && bookmarks.length === 0 && <div className="loading-row">Loading saved issues…</div>}

      {!loading && bookmarks.length === 0 && (
        <div className="empty mt20">
          <h3>No saved issues yet</h3>
          <p className="muted empty-text">Save issues from your results to keep a shortlist.</p>
          <button type="button" className="btn mt12" onClick={onBrowse}>
            Start a scan
          </button>
        </div>
      )}

      {bookmarks.length > 0 && (
        <div className="list mt20">
          {bookmarks.map((bookmark) => {
            const ranked = bookmark.issue;
            const { issue, repo } = ranked;
            const busy = bookmarkBusyUrl === issue.url;
            const metaLine = [repo.full_name, ranked.skills_needed[0] || repo.language, ranked.estimated_effort].filter(Boolean).join(" · ");
            const description = ranked.summary || issue.body.trim().slice(0, 180);
            return (
              <article
                key={bookmark.id}
                className="item"
                role="button"
                tabIndex={0}
                aria-label={`Open saved issue: ${issue.title}`}
                onClick={() => onOpen(ranked)}
                onKeyDown={(event) => onRowKeyDown(event, ranked)}
              >
                <div className="main-col">
                  <div className="title">
                    {issue.title} <span className="muted issue-num">#{issue.number}</span>
                  </div>
                  <div className="meta">{metaLine}</div>
                  {description && <div className="desc">{description}</div>}
                </div>
                <div className="item-side">
                  <div className="score" title={`Issue fit score: ${ranked.fit_score}/100`}>
                    {ranked.fit_score}
                    <small>ISSUE FIT</small>
                  </div>
                  <div className="item-side-actions">
                    {ranked.game_plan && <span className="pill">Game plan</span>}
                    <button
                      type="button"
                      className="btn ghost sm"
                      disabled={busy}
                      onClick={(event) => {
                        event.stopPropagation();
                        onRemove(ranked);
                      }}
                    >
                      {busy ? "Removing…" : "Remove"}
                    </button>
                  </div>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </>
  );
}
