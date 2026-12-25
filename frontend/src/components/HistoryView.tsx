import { formatDate } from "../lib/format";
import type { ScanHistoryItem } from "../types";
import TopBar from "./TopBar";

const COMPLETE_STATUSES = new Set(["done", "complete", "completed", "ok", "success"]);

function isComplete(item: ScanHistoryItem): boolean {
  return COMPLETE_STATUSES.has((item.status || "").toLowerCase());
}

interface Props {
  items: ScanHistoryItem[];
  loading: boolean;
  loadingScanId: string | null;
  onOpenScan: (scanId: string) => void;
  onNewScan: () => void;
}

export default function HistoryView({ items, loading, loadingScanId, onOpenScan, onNewScan }: Props) {
  return (
    <>
      <TopBar crumb="Scan history" />
      <div className="eyebrow">04 / PREVIOUS RUNS</div>
      <h1 className="h-page">Scan history</h1>
      <p className="sub">Reopen a past scan to review its ranked repositories and issues.</p>

      {loading && items.length === 0 && <div className="loading-row">Loading scan history…</div>}

      {!loading && items.length === 0 && (
        <div className="empty mt20">
          <h3>No scans yet</h3>
          <p className="muted empty-text">Your scan history will appear here after your first run.</p>
          <button type="button" className="btn mt12" onClick={onNewScan}>
            Run your first scan
          </button>
        </div>
      )}

      {items.length > 0 && (
        <div className="list mt22">
          {items.map((item) => {
            const complete = isComplete(item);
            const titleParts = [item.handle ? `@${item.handle}` : null, item.skills.length ? item.skills.join(", ") : null].filter(Boolean);
            const title = titleParts.length ? titleParts.join(" · ") : "Quick scan";
            const meta = `${formatDate(item.created_at)} · ${item.duration_seconds.toFixed(1)}s`;
            return (
              <article key={item.scan_id} className="item history-item">
                <div className="main-col">
                  <div className="title">{title}</div>
                  <div className="meta">{meta}</div>
                  {!complete && <div className="error">This scan did not finish, so there are no ranked results to reopen.</div>}
                </div>
                <div className="item-side history-side">
                  <div className="small">
                    {item.issue_count} issues · {item.repo_count} repos
                  </div>
                  <div className="row history-status-row">
                    <span className={`tag ${complete ? "ok" : "peach"}`}>{complete ? "Complete" : "Failed"}</span>
                    {item.top_score > 0 && <b>Top {item.top_score}</b>}
                  </div>
                  {complete && (
                    <button
                      type="button"
                      className="btn ghost sm"
                      onClick={() => onOpenScan(item.scan_id)}
                      disabled={loadingScanId === item.scan_id}
                    >
                      {loadingScanId === item.scan_id ? "Loading…" : "Open results"}
                    </button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </>
  );
}
