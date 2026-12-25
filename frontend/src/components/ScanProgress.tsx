import { useEffect, useMemo, useRef } from "react";
import type { LLMTrace, ScanEvent } from "../types";
import AITraceViewer from "./AITraceViewer";
import TopBar from "./TopBar";

const STAGES = [
  { id: "profile", label: "Profile" },
  { id: "discovery", label: "Discovery" },
  { id: "filtering", label: "Health checks" },
  { id: "repo_scoring", label: "Repo scoring" },
  { id: "scoring", label: "Issue ranking" },
  { id: "game_plans", label: "PR plans" },
] as const;

interface Props {
  events: ScanEvent[];
  status: "queued" | "running" | "done" | "error";
  error?: string | null;
  onRetry: () => void;
  onOpenSettings: () => void;
  onCancel: () => void;
}

export default function ScanProgress({ events, status, error, onRetry, onOpenSettings, onCancel }: Props) {
  const activeIndex = useMemo(() => {
    for (let i = events.length - 1; i >= 0; i -= 1) {
      const index = STAGES.findIndex((stage) => stage.id === events[i].stage);
      if (index !== -1) return index;
    }
    return -1;
  }, [events]);

  // Trace events carry structured LLM I/O and are shown in the trace viewer
  // rather than as plain log lines.
  const messages = useMemo(() => events.filter((event) => event.type !== "llm_trace" && Boolean(event.message)), [events]);
  const traces = useMemo(
    () =>
      events
        .filter((event) => event.type === "llm_trace" && event.data && typeof event.data.step === "string")
        .map((event) => event.data as unknown as LLMTrace),
    [events],
  );
  const logRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [messages.length]);

  const scoredCount = events.filter((event) => event.type === "issue_scored").length;
  const reposScoredCount = events.filter((event) => event.type === "repo_scored").length;
  const totalIssuesToScore = events.reduce((max, event) => {
    if (event.type !== "issue_scored") return max;
    const total = event.data?.total;
    return typeof total === "number" && Number.isFinite(total) ? Math.max(max, total) : max;
  }, 0);

  const failed = status === "error";
  const current = failed ? Math.max(activeIndex, 0) : status === "done" ? STAGES.length - 1 : activeIndex;
  const progressPercent =
    status === "done" ? 100 : status === "queued" || current < 0 ? 4 : Math.min(failed ? 100 : 96, Math.round(((current + 0.5) / STAGES.length) * 100));

  const stepClass = (index: number): "done" | "now" | "fail" | "" => {
    if (status === "done") return "done";
    if (failed) return index < current ? "done" : index === current ? "fail" : "";
    if (status === "queued") return index === 0 ? "now" : "";
    if (index < current) return "done";
    if (index === current) return "now";
    return "";
  };
  const markFor = (cls: "done" | "now" | "fail" | "") => (cls === "done" ? "✓" : cls === "fail" ? "!" : "");

  const stoppedAt = STAGES[current]?.label.toLowerCase() || "profile";
  const subtitle = failed
    ? error || "Something went wrong while running the scan."
    : status === "queued"
      ? "Queued — starting the pipeline."
      : `${reposScoredCount} repositor${reposScoredCount === 1 ? "y" : "ies"} scored. ${scoredCount}${totalIssuesToScore ? ` of ${totalIssuesToScore}` : ""} starter issue${
          scoredCount === 1 && !totalIssuesToScore ? "" : "s"
        } scored so far.`;

  return (
    <>
      <TopBar crumb="Scan in progress" />
      <div className="eyebrow">01 / REPOSITORY DISCOVERY</div>
      <h1 className="h-scan">{failed ? "Scan stopped" : "Scanning open source…"}</h1>
      <p className="sub">{subtitle}</p>

      <div className="grid">
        <section className="card" aria-live="polite">
          <div className="row between">
            <h3 className="m0">{failed ? `Stopped at ${stoppedAt}` : "Ranking issues"}</h3>
            <b>{progressPercent}%</b>
          </div>
          <div
            className="progress"
            role="progressbar"
            aria-valuenow={progressPercent}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-label="Scan progress"
          >
            <div style={{ width: `${progressPercent}%` }} />
          </div>
          <div className="steps">
            {STAGES.map((stage, index) => {
              const cls = stepClass(index);
              return (
                <div key={stage.id} className={`st ${cls}`}>
                  <i aria-hidden="true">{markFor(cls)}</i>
                  <span>
                    {String(index + 1).padStart(2, "0")}&nbsp; {stage.label}
                  </span>
                </div>
              );
            })}
          </div>

          {failed ? (
            <>
              <div className="error mt18" role="alert">
                <b>Scan failed</b>
                <br />
                {error || "Something went wrong. Check your model connection or retry the scan."}
              </div>
              <div className="row mt16">
                <button type="button" className="btn" onClick={onRetry}>
                  Retry scan
                </button>
                <button type="button" className="btn ghost" onClick={onOpenSettings}>
                  Open settings
                </button>
              </div>
            </>
          ) : (
            <div className="row mt18">
              <button type="button" className="btn ghost sm" onClick={onCancel}>
                Cancel scan
              </button>
            </div>
          )}
        </section>

        <section className="card">
          <div className="row between">
            <h3 className="m0">Scan activity</h3>
            <span className={`tag ${failed ? "peach" : "ok"}`}>{failed ? "STOPPED" : "LIVE"}</span>
          </div>
          <div className="log" ref={logRef}>
            {messages.length === 0 && <div>Connecting to the pipeline…</div>}
            {messages.slice(-60).map((event, index) => (
              <div key={`${event.timestamp}-${index}`}>{event.message}</div>
            ))}
          </div>
        </section>
      </div>

      <div className="mt20">
        <AITraceViewer traces={traces} live={status === "running" || status === "queued"} autoScroll />
      </div>
    </>
  );
}
