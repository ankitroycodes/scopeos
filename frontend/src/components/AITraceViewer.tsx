import { useEffect, useRef, useState } from "react";
import { copyToClipboard, formatPromptMessages, formatTraceLatency, traceStepLabel, traceTokenSummary } from "../lib/format";
import type { LLMTrace } from "../types";

interface Props {
  traces: LLMTrace[];
  /** True while the scan is still running (shows a live indicator and can auto-scroll). */
  live?: boolean;
  /** Auto-scroll the call list to the newest call as traces arrive. */
  autoScroll?: boolean;
  defaultOpen?: boolean;
}

export default function AITraceViewer({ traces, live = false, autoScroll = false, defaultOpen = false }: Props) {
  const [open, setOpen] = useState(defaultOpen);
  const [expanded, setExpanded] = useState<Set<number>>(() => new Set());
  const [copied, setCopied] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
    },
    [],
  );

  // Keep the newest call visible while the pipeline is still emitting traces.
  useEffect(() => {
    if (!open || !autoScroll) return;
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [open, autoScroll, traces.length]);

  const errorCount = traces.filter((trace) => trace.status === "error").length;
  const countLabel = `${traces.length} call${traces.length === 1 ? "" : "s"}`;

  const toggleExpanded = (index: number) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  };

  const handleCopy = async (text: string, key: string) => {
    const ok = await copyToClipboard(text);
    if (!ok) return;
    setCopied(key);
    if (copyTimerRef.current) window.clearTimeout(copyTimerRef.current);
    copyTimerRef.current = window.setTimeout(() => setCopied(null), 1800);
  };

  return (
    <div className={`trace-viewer ${live ? "live" : ""}`}>
      <button type="button" className="trace-toggle" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
        <span className="trace-toggle-caret" aria-hidden="true">
          {open ? "▾" : "▸"}
        </span>
        <span>
          {open ? "Hide" : "Show"} AI I/O ({countLabel})
        </span>
        {errorCount > 0 && (
          <span className="trace-toggle-errors">
            {errorCount} error{errorCount === 1 ? "" : "s"}
          </span>
        )}
        {live && <span className="trace-live-dot" title="Updating live" aria-label="Updating live" />}
      </button>

      {open && (
        <div className="trace-panel">
          {traces.length === 0 ? (
            <div className="trace-empty">{live ? "Waiting for the first LLM call…" : "No LLM calls were captured for this scan."}</div>
          ) : (
            <div className="trace-list" ref={listRef}>
              {traces.map((trace, index) => {
                const isError = trace.status === "error";
                const isExpanded = expanded.has(index);
                const key = `${index}-${trace.step}-${trace.target ?? ""}`;
                const promptKey = `${index}:prompt`;
                const responseKey = `${index}:response`;
                return (
                  <div key={key} className={`trace-item ${isError ? "trace-error" : ""} ${isExpanded ? "expanded" : ""}`}>
                    <button type="button" className="trace-row" aria-expanded={isExpanded} onClick={() => toggleExpanded(index)}>
                      <span className="trace-index">#{index + 1}</span>
                      <span className={`trace-badge trace-step ${isError ? "error" : ""}`} title={`step=${trace.step}`}>
                        {traceStepLabel(trace.step)}
                      </span>
                      <span className="trace-target" title={trace.target || "scan-wide call"}>
                        {trace.target || "scan-wide"}
                      </span>
                      <span className="trace-metric" title="Latency">
                        {formatTraceLatency(trace.latency_ms)}
                      </span>
                      <span className="trace-metric" title="Prompt + completion = total tokens">
                        {traceTokenSummary(trace)}
                      </span>
                      <span className={`trace-status ${isError ? "error" : "ok"}`}>{isError ? "error" : "ok"}</span>
                      <span className="trace-caret" aria-hidden="true">
                        {isExpanded ? "▾" : "▸"}
                      </span>
                    </button>

                    {isExpanded && (
                      <div className="trace-detail">
                        <div className="trace-detail-meta">
                          <span>
                            step <code>{trace.step}</code>
                          </span>
                          <span>
                            model <code>{trace.model}</code>
                          </span>
                          <span>
                            target <code>{trace.target || "scan-wide"}</code>
                          </span>
                        </div>

                        {trace.error && <div className="trace-error-text">Error: {trace.error}</div>}

                        <div className="trace-block">
                          <div className="trace-block-head">
                            <span>Prompt Sent</span>
                            <button
                              type="button"
                              className="trace-copy"
                              onClick={() => void handleCopy(formatPromptMessages(trace.messages), promptKey)}
                            >
                              {copied === promptKey ? "Copied ✓" : "Copy"}
                            </button>
                          </div>
                          <pre className="trace-pre">{formatPromptMessages(trace.messages)}</pre>
                        </div>

                        <div className="trace-block">
                          <div className="trace-block-head">
                            <span>Raw Response Received</span>
                            <button
                              type="button"
                              className="trace-copy"
                              onClick={() => void handleCopy(trace.raw_response || "", responseKey)}
                              disabled={!trace.raw_response}
                            >
                              {copied === responseKey ? "Copied ✓" : "Copy"}
                            </button>
                          </div>
                          <pre className="trace-pre trace-pre-raw">
                            {trace.raw_response || "(empty response — the call failed before any content was returned)"}
                          </pre>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
