import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api } from "./api";
import CommandPalette, { type PaletteItem } from "./components/CommandPalette";
import FeedbackView from "./components/FeedbackView";
import HistoryView from "./components/HistoryView";
import HowItWorks from "./components/HowItWorks";
import IssueDetail from "./components/IssueDetail";
import Results, { type ResultTab } from "./components/Results";
import RepoInspector from "./components/RepoInspector";
import SavedView from "./components/SavedView";
import ScanProgress from "./components/ScanProgress";
import SearchForm, { DEFAULT_FORM_DRAFT, type FormDraft } from "./components/SearchForm";
import SettingsView from "./components/SettingsView";
import TopBar, { TopBarActionsContext } from "./components/TopBar";
import {
  IconBookmark,
  IconCheck,
  IconChevrons,
  IconCompass,
  IconHistory,
  IconPanel,
  IconSearch,
  IconSettings,
  IconSparkle,
} from "./components/icons";
import { issueFeedbackKey, repoFeedbackKey } from "./lib/feedback";
import { formatDate, getClientId } from "./lib/format";
import type {
  Bookmark,
  FeedbackState,
  HealthResponse,
  IssueFeedback,
  LLMStatus,
  RankedIssue,
  RepoMeta,
  ScanEvent,
  ScanHistoryItem,
  ScanRequest,
  ScanResult,
} from "./types";

type View = "discover" | "inspect" | "scanning" | "results" | "issue" | "saved" | "history" | "feedback";
type IssueOrigin = "results" | "saved" | "feedback";

interface ActiveScan {
  scanId: string;
  status: "queued" | "running" | "done" | "error";
  events: ScanEvent[];
  error: string | null;
}

export default function App() {
  const clientId = useMemo(() => getClientId(), []);
  const [view, setView] = useState<View>("discover");
  const viewRef = useRef<View>("discover");
  const [draft, setDraft] = useState<FormDraft>(DEFAULT_FORM_DRAFT);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [sideCollapsed, setSideCollapsed] = useState(false);

  const [llm, setLlm] = useState<LLMStatus | null>(null);
  const [llmChecked, setLlmChecked] = useState(false);
  const [llmCheckedAt, setLlmCheckedAt] = useState<number | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);

  const [bookmarks, setBookmarks] = useState<Bookmark[]>([]);
  const [bookmarksLoading, setBookmarksLoading] = useState(true);
  const [history, setHistory] = useState<ScanHistoryItem[]>([]);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [feedbackList, setFeedbackList] = useState<IssueFeedback[]>([]);
  const [feedbackLoading, setFeedbackLoading] = useState(true);
  const [feedbackBusyKey, setFeedbackBusyKey] = useState<string | null>(null);

  const [scan, setScan] = useState<ActiveScan | null>(null);
  const [result, setResult] = useState<ScanResult | null>(null);
  const [starting, setStarting] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [bookmarkBusyUrl, setBookmarkBusyUrl] = useState<string | null>(null);

  const [selected, setSelected] = useState<RankedIssue | null>(null);
  const [issueOrigin, setIssueOrigin] = useState<IssueOrigin>("results");
  const [loadingScanId, setLoadingScanId] = useState<string | null>(null);
  const [resultsTab, setResultsTab] = useState<ResultTab>("repos");
  const [repoFilter, setRepoFilter] = useState<string | null>(null);

  const mainRef = useRef<HTMLElement>(null);
  const esRef = useRef<EventSource | null>(null);
  const pollTimerRef = useRef<number | null>(null);
  const toastTimerRef = useRef<number | null>(null);
  const activeScanIdRef = useRef<string | null>(null);
  const lastRequestRef = useRef<ScanRequest | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);

  const showToast = useCallback((message: string) => {
    setToast(message);
    if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    toastTimerRef.current = window.setTimeout(() => setToast(null), 2800);
  }, []);

  const refreshBookmarks = useCallback(async () => {
    try {
      setBookmarks(await api.listBookmarks(clientId));
    } catch {
      // Connectivity problems are surfaced by the boot check; keep existing state.
    } finally {
      setBookmarksLoading(false);
    }
  }, [clientId]);

  const refreshHistory = useCallback(async () => {
    try {
      setHistory(await api.listScans(clientId));
    } catch {
      // ignore
    } finally {
      setHistoryLoading(false);
    }
  }, [clientId]);

  const refreshFeedback = useCallback(async () => {
    try {
      setFeedbackList(await api.listFeedback(clientId));
    } catch {
      // Connectivity problems are surfaced by the boot check; keep existing state.
    } finally {
      setFeedbackLoading(false);
    }
  }, [clientId]);

  // Re-check the model periodically and whenever the window regains focus, so the
  // sidebar pill reflects an endpoint that went down after page load. Polls use the
  // light check (model listing only) so no tokens are spent.
  const refreshLlm = useCallback(async (): Promise<void> => {
    try {
      setLlm(await api.llmStatus(true));
    } catch {
      setLlm(null);
    }
    setLlmCheckedAt(Date.now());
    setLlmChecked(true);
  }, []);

  const bootstrap = useCallback(async (): Promise<void> => {
    setLlmChecked(false);
    const [healthResult, llmResult] = await Promise.allSettled([api.health(), api.llmStatus()]);
    if (healthResult.status === "fulfilled") {
      setHealth(healthResult.value);
      setBootError(null);
    } else {
      setBootError(healthResult.reason instanceof Error ? healthResult.reason.message : String(healthResult.reason));
    }
    if (llmResult.status === "fulfilled") setLlm(llmResult.value);
    else setLlm(null);
    setLlmCheckedAt(Date.now());
    setLlmChecked(true);
  }, []);

  useEffect(() => {
    const interval = window.setInterval(() => {
      if (document.visibilityState === "visible") void refreshLlm();
    }, 45_000);
    const onFocus = () => void refreshLlm();
    window.addEventListener("focus", onFocus);
    return () => {
      window.clearInterval(interval);
      window.removeEventListener("focus", onFocus);
    };
  }, [refreshLlm]);

  useEffect(() => {
    void refreshBookmarks();
    void refreshHistory();
    void refreshFeedback();
    void bootstrap();
  }, [refreshBookmarks, refreshHistory, refreshFeedback, bootstrap]);

  useEffect(
    () => () => {
      esRef.current?.close();
      if (pollTimerRef.current) window.clearTimeout(pollTimerRef.current);
      if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
    },
    [],
  );

  // Global quick-search shortcut (Ctrl/⌘ K), matching the sidebar hint.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  // Navigation keeps a synchronous ref of the current view so async scan
  // callbacks always know where the contributor is looking right now.
  const go = useCallback(
    (next: View) => {
      viewRef.current = next;
      setView(next);
      if (mainRef.current) mainRef.current.scrollTop = 0;
      if (next === "saved") void refreshBookmarks();
      if (next === "history") void refreshHistory();
      if (next === "feedback") void refreshFeedback();
    },
    [refreshBookmarks, refreshFeedback, refreshHistory],
  );

  const bookmarkByUrl = useMemo(() => new Map(bookmarks.map((bookmark) => [bookmark.issue.issue.url, bookmark])), [bookmarks]);
  const isBookmarked = useCallback((url: string) => bookmarkByUrl.has(url), [bookmarkByUrl]);
  const feedbackByKey = useMemo(() => new Map(feedbackList.map((item) => [item.key, item])), [feedbackList]);

  const upsertFeedback = useCallback((created: IssueFeedback) => {
    setFeedbackList((prev) => [created, ...prev.filter((item) => item.key !== created.key && item.id !== created.id)]);
  }, []);

  const setIssueFeedback = useCallback(
    async (issue: RankedIssue, state: FeedbackState) => {
      const key = issueFeedbackKey(issue);
      setFeedbackBusyKey(key);
      try {
        const created = await api.setFeedback({ state, target_type: "issue", issue }, clientId);
        upsertFeedback(created);
        showToast(state === "done" ? "Marked done — hidden from future scans" : "Marked not interested — hidden from future scans");
      } catch (error) {
        showToast(error instanceof ApiError ? error.message : "Could not save feedback.");
      } finally {
        setFeedbackBusyKey(null);
      }
    },
    [clientId, showToast, upsertFeedback],
  );

  const setRepoFeedback = useCallback(
    async (repo: RepoMeta, state: FeedbackState) => {
      const key = repoFeedbackKey(repo.full_name);
      setFeedbackBusyKey(key);
      try {
        const created = await api.setFeedback({ state, target_type: "repo", repo }, clientId);
        upsertFeedback(created);
        showToast(state === "done" ? "Repo marked done — hidden from future scans" : "Repo marked not interested — hidden from future scans");
      } catch (error) {
        showToast(error instanceof ApiError ? error.message : "Could not save feedback.");
      } finally {
        setFeedbackBusyKey(null);
      }
    },
    [clientId, showToast, upsertFeedback],
  );

  const removeFeedback = useCallback(
    async (feedback: IssueFeedback) => {
      setFeedbackBusyKey(feedback.key);
      try {
        await api.removeFeedback(feedback.id, clientId);
        setFeedbackList((prev) => prev.filter((item) => item.id !== feedback.id));
        showToast("Undone — it can appear in future scans again");
      } catch (error) {
        showToast(error instanceof ApiError ? error.message : "Could not undo feedback.");
      } finally {
        setFeedbackBusyKey(null);
      }
    },
    [clientId, showToast],
  );

  const toggleBookmark = useCallback(
    async (issue: RankedIssue) => {
      const url = issue.issue.url;
      const existing = bookmarkByUrl.get(url);
      setBookmarkBusyUrl(url);
      try {
        if (existing) {
          await api.removeBookmark(existing.id, clientId);
          setBookmarks((prev) => prev.filter((bookmark) => bookmark.id !== existing.id));
          showToast("Removed from saved");
        } else {
          const created = await api.addBookmark(issue, clientId);
          setBookmarks((prev) => (prev.some((bookmark) => bookmark.id === created.id) ? prev : [created, ...prev]));
          showToast("Saved to your list");
        }
      } catch (error) {
        showToast(error instanceof ApiError ? error.message : "Could not update saved issues.");
      } finally {
        setBookmarkBusyUrl(null);
      }
    },
    [bookmarkByUrl, clientId, showToast],
  );

  // Defined as regular functions (not useCallback) so recursive polling always
  // sees the latest state closures.
  const completeScan = (nextResult: ScanResult): void => {
    setScan(null);
    setResult(nextResult);
    if (viewRef.current === "scanning") {
      setResultsTab("repos");
      setRepoFilter(null);
      setSelected(null);
      go("results");
    }
    const repoCount = nextResult.top_repos.length || nextResult.repos.length;
    showToast(`Scan complete: ${repoCount} repo${repoCount === 1 ? "" : "s"} ranked`);
    void refreshHistory();
    void refreshFeedback();
  };

  const finishScan = async (id: string): Promise<void> => {
    if (activeScanIdRef.current !== id) return;
    try {
      const status = await api.getScan(id, clientId);
      if (activeScanIdRef.current !== id) return;
      if (status.status === "done" && status.result) {
        if (pollTimerRef.current) {
          window.clearTimeout(pollTimerRef.current);
          pollTimerRef.current = null;
        }
        esRef.current?.close();
        esRef.current = null;
        activeScanIdRef.current = null;
        completeScan(status.result);
      } else if (status.status === "error") {
        activeScanIdRef.current = null;
        esRef.current?.close();
        esRef.current = null;
        setScan((prev) =>
          prev && prev.scanId === id
            ? {
                ...prev,
                status: "error",
                events: status.events.length ? status.events : prev.events,
                error: status.error || "Scan failed.",
              }
            : prev,
        );
      } else {
        if (pollTimerRef.current) window.clearTimeout(pollTimerRef.current);
        setScan((prev) =>
          prev && prev.scanId === id && status.events.length > prev.events.length ? { ...prev, events: status.events } : prev,
        );
        pollTimerRef.current = window.setTimeout(() => {
          void finishScan(id);
        }, 1200);
      }
    } catch (error) {
      if (activeScanIdRef.current !== id) return;
      activeScanIdRef.current = null;
      setScan((prev) =>
        prev && prev.scanId === id ? { ...prev, status: "error", error: error instanceof Error ? error.message : String(error) } : prev,
      );
    }
  };

  const subscribeToScan = (id: string): void => {
    esRef.current?.close();
    const source = new EventSource(api.scanEventsUrl(id, clientId));
    esRef.current = source;
    source.onmessage = (messageEvent) => {
      let event: ScanEvent;
      try {
        event = JSON.parse(messageEvent.data) as ScanEvent;
      } catch {
        return;
      }
      if (activeScanIdRef.current !== id) {
        source.close();
        return;
      }
      setScan((prev) => (prev && prev.scanId === id ? { ...prev, events: [...prev.events, event] } : prev));
      if (event.type === "done") {
        source.close();
        if (esRef.current === source) esRef.current = null;
        void finishScan(id);
      } else if (event.type === "error") {
        source.close();
        if (esRef.current === source) esRef.current = null;
        activeScanIdRef.current = null;
        setScan((prev) => (prev && prev.scanId === id ? { ...prev, status: "error", error: event.message || "Scan failed." } : prev));
      }
    };
    // Fires on network drops and when the server closes the stream. If the scan
    // is still running, finishScan() falls back to polling.
    source.onerror = () => {
      if (esRef.current !== source) return;
      source.close();
      esRef.current = null;
      void finishScan(id);
    };
  };

  const startScan = async (request: ScanRequest): Promise<void> => {
    setSubmitError(null);
    setStarting(true);
    const previousId = activeScanIdRef.current;
    if (previousId) {
      activeScanIdRef.current = null;
      void api.cancelScan(previousId, clientId).catch(() => {});
    }
    esRef.current?.close();
    esRef.current = null;
    if (pollTimerRef.current) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    lastRequestRef.current = request;
    try {
      const created = await api.startScan(request, clientId);
      activeScanIdRef.current = created.scan_id;
      setResult(null);
      setSelected(null);
      setResultsTab("repos");
      setRepoFilter(null);
      setScan({ scanId: created.scan_id, status: "running", events: [], error: null });
      go("scanning");
      subscribeToScan(created.scan_id);
    } catch (error) {
      setSubmitError(error instanceof Error ? error.message : String(error));
    } finally {
      setStarting(false);
    }
  };

  const retryScan = (): void => {
    const request = lastRequestRef.current;
    if (request) void startScan(request);
    else go("discover");
  };

  const cancelScan = (): void => {
    const current = scan;
    if (!current) return;
    esRef.current?.close();
    esRef.current = null;
    if (pollTimerRef.current) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (activeScanIdRef.current === current.scanId) activeScanIdRef.current = null;
    setScan(null);
    go("discover");
    showToast("Scan cancelled");
    // Best-effort: stop the backend job so it does not keep spending LLM calls.
    void api.cancelScan(current.scanId, clientId).catch(() => {});
  };

  const openHistoricalScan = async (scanId: string): Promise<void> => {
    setLoadingScanId(scanId);
    try {
      const loaded = await api.getScanResult(scanId, clientId);
      const runningId = activeScanIdRef.current;
      if (runningId) void api.cancelScan(runningId, clientId).catch(() => {});
      esRef.current?.close();
      esRef.current = null;
      activeScanIdRef.current = null;
      if (pollTimerRef.current) {
        window.clearTimeout(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      setScan(null);
      setSelected(null);
      setResult(loaded);
      setSubmitError(null);
      setResultsTab("repos");
      setRepoFilter(null);
      go("results");
    } catch (error) {
      showToast(error instanceof ApiError ? error.message : "Could not load that scan.");
    } finally {
      setLoadingScanId(null);
    }
  };

  const openIssue = (issue: RankedIssue, origin: IssueOrigin): void => {
    setSelected(issue);
    setIssueOrigin(origin);
    go("issue");
  };

  const openSettings = (): void => {
    setSettingsOpen(true);
  };

  const closeSettings = (): void => {
    setSettingsOpen(false);
  };

  const handleSettingsSaved = useCallback(() => {
    showToast("Settings saved");
    void bootstrap();
  }, [bootstrap, showToast]);

  const llmReady = Boolean(llm?.reachable);
  const discoverActive = view === "discover" || view === "scanning" || view === "results" || view === "issue";
  const statusText = !llmChecked ? "Checking model…" : llmReady ? "Model connected" : "Model not connected";
  const checkedNote = llmCheckedAt ? ` · checked ${new Date(llmCheckedAt).toLocaleTimeString()}` : "";
  const statusTitle = !llmChecked
    ? "Checking the configured model…"
    : llmReady
      ? `${llm?.base_url ?? ""} · ${llm?.latency_ms ?? "?"} ms round-trip${checkedNote}`
      : `${llm?.error || "Could not reach the configured model. Open Settings to fix it."}${checkedNote}`;

  const paletteItems: PaletteItem[] = [
    {
      id: "nav-discover",
      group: "Pages",
      label: "New scan",
      hint: "Discover",
      keywords: "discover home search repos",
      icon: <IconCompass size={15} />,
      run: () => go("discover"),
    },
    {
      id: "nav-inspect",
      group: "Pages",
      label: "Inspect repo",
      hint: "Health, issues & PR ideas",
      keywords: "inspect repository repo analyzer audit health unfiled pr ideas",
      icon: <IconSparkle size={15} />,
      run: () => go("inspect"),
    },
    {
      id: "nav-saved",
      group: "Pages",
      label: "Saved issues",
      hint: `${bookmarks.length} saved`,
      keywords: "bookmarks library shortlist",
      icon: <IconBookmark size={15} />,
      run: () => go("saved"),
    },
    {
      id: "nav-feedback",
      group: "Pages",
      label: "Done & not interested",
      hint: `${feedbackList.length} decision${feedbackList.length === 1 ? "" : "s"}`,
      keywords: "feedback done not interested history undo exclude",
      icon: <IconCheck size={15} />,
      run: () => go("feedback"),
    },
    {
      id: "nav-history",
      group: "Pages",
      label: "Scan history",
      hint: `${history.length} scan${history.length === 1 ? "" : "s"}`,
      keywords: "past runs history",
      icon: <IconHistory size={15} />,
      run: () => go("history"),
    },
    {
      id: "nav-settings",
      group: "Pages",
      label: "Connection settings",
      hint: "GitHub, LLM, storage",
      keywords: "settings model llm api key token",
      icon: <IconSettings size={15} />,
      run: openSettings,
    },
  ];
  for (const item of history) {
    const titleParts = [item.handle ? `@${item.handle}` : null, item.skills.length ? item.skills.join(", ") : null].filter(Boolean);
    paletteItems.push({
      id: `history-${item.scan_id}`,
      group: "Past scans",
      label: titleParts.length ? titleParts.join(" · ") : "Quick scan",
      hint: `${formatDate(item.created_at)} · ${item.issue_count} issue${item.issue_count === 1 ? "" : "s"}`,
      keywords: "history scan results past",
      icon: <IconHistory size={15} />,
      run: () => void openHistoricalScan(item.scan_id),
    });
  }

  return (
    <div className={`app${sideCollapsed ? " side-collapsed" : ""}`}>
      <aside className="side">
        <div className="side-head">
          <button type="button" className="brand" onClick={() => go("discover")} aria-label="ScopeOS home" title="ScopeOS">
            <span className="logo" aria-hidden="true">
              S
            </span>
            <span className="brand-name">ScopeOS</span>
            <IconChevrons size={14} className="brand-caret" />
          </button>
        </div>
        <div className="side-body">
          <button
            type="button"
            className="quick-search"
            onClick={() => setPaletteOpen(true)}
            aria-label="Quick search"
            aria-haspopup="dialog"
            title="Quick search (Ctrl K)"
          >
            <IconSearch size={15} />
            <span className="quick-label">Quick search...</span>
            <span className="quick-kbd" aria-hidden="true">
              <kbd>Ctrl</kbd>
              <kbd>K</kbd>
            </span>
          </button>

          <div className="ws">Workspace</div>
          <nav className="nav" aria-label="Primary">
            <button
              type="button"
              className={discoverActive ? "on" : ""}
              aria-current={discoverActive ? "page" : undefined}
              onClick={() => go("discover")}
              title="Discover"
            >
              <IconCompass size={16} />
              <span className="nav-label">Discover</span>
            </button>
            <button
              type="button"
              className={view === "inspect" ? "on" : ""}
              aria-current={view === "inspect" ? "page" : undefined}
              onClick={() => go("inspect")}
              title="Inspect any GitHub repository"
            >
              <IconSparkle size={16} />
              <span className="nav-label">Inspect repo</span>
            </button>
            <button
              type="button"
              className={view === "saved" ? "on" : ""}
              aria-current={view === "saved" ? "page" : undefined}
              onClick={() => go("saved")}
              title="Saved issues"
            >
              <IconBookmark size={16} />
              <span className="nav-label">Saved issues</span>
              <span className="cnt">{bookmarks.length}</span>
            </button>
            <button
              type="button"
              className={view === "feedback" ? "on" : ""}
              aria-current={view === "feedback" ? "page" : undefined}
              onClick={() => go("feedback")}
              title="Done & not interested"
            >
              <IconCheck size={16} />
              <span className="nav-label">Feedback</span>
              <span className="cnt">{feedbackList.length}</span>
            </button>
            <button
              type="button"
              className={view === "history" ? "on" : ""}
              aria-current={view === "history" ? "page" : undefined}
              onClick={() => go("history")}
              title="Scan history"
            >
              <IconHistory size={16} />
              <span className="nav-label">Scan history</span>
              <span className="cnt">{history.length}</span>
            </button>
          </nav>

          <div className="ws">Configure</div>
          <nav className="nav" aria-label="Configuration">
            <button
              type="button"
              className={settingsOpen ? "on" : ""}
              aria-current={settingsOpen ? "page" : undefined}
              onClick={openSettings}
              title="Connection settings"
            >
              <IconSettings size={16} />
              <span className="nav-label">Settings</span>
            </button>
          </nav>
        </div>
        <div className="side-foot">
          <div className="status" title={statusTitle}>
            <span className={`dot${llmChecked && !llmReady ? " bad" : !llmChecked ? " idle" : ""}`} aria-hidden="true" />
            <span className="status-copy">
              <span className="status-text">{statusText}</span>
              <code>{llm?.model || "No model configured"}</code>
            </span>
          </div>
          <button
            type="button"
            className="collapse-btn"
            onClick={() => setSideCollapsed((value) => !value)}
            aria-label={sideCollapsed ? "Expand sidebar" : "Collapse sidebar"}
            aria-expanded={!sideCollapsed}
            title={sideCollapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            <IconPanel size={16} />
          </button>
        </div>
      </aside>

      <main className="main" ref={mainRef}>
        <TopBarActionsContext.Provider value={{ openSettings: settingsOpen ? undefined : openSettings }}>
          {view === "discover" && (
            <>
              <TopBar crumb="New scan" />
              <div className="discover">
                <div className="eyebrow">01 / REPOSITORY DISCOVERY</div>
                <h1>Find your next open-source PR.</h1>
                <p className="sub">
                  Find active GitHub repos that fit your stack, then pick a starter issue with a clear path to a pull request.
                </p>

                {bootError && (
                  <div className="error mt18" role="alert">
                    <b>Backend unreachable:</b> {bootError}
                    <div className="row mt8">
                      <button type="button" className="btn ghost sm" onClick={() => void bootstrap()}>
                        Retry connection
                      </button>
                    </div>
                  </div>
                )}
                {health && !health.github_configured && (
                  <div className="warnbar mt16">
                    <b>Heads-up:</b> no <code>GITHUB_TOKEN</code> is configured. Unauthenticated GitHub search is limited to ~10 requests/min —{" "}
                    <button type="button" className="link-btn" onClick={openSettings}>
                      add one in Settings
                    </button>{" "}
                    for reliable scans.
                  </div>
                )}
                {scan && scan.status !== "done" && (
                  <div className="warnbar mt16">
                    {scan.status === "error" ? "Your last scan stopped before finishing." : "A scan is running in the background."}{" "}
                    <button type="button" className="link-btn" onClick={() => go("scanning")}>
                      {scan.status === "error" ? "View scan" : "View progress"}
                    </button>
                  </div>
                )}

                <SearchForm
                  draft={draft}
                  onChange={setDraft}
                  onScan={startScan}
                  busy={starting}
                  error={submitError}
                  onClearError={() => setSubmitError(null)}
                  modelName={llm?.reachable ? llm.model : undefined}
                />
                <HowItWorks />
              </div>
            </>
          )}

          {view === "inspect" && (
            <RepoInspector
              clientId={clientId}
              feedback={feedbackList}
              feedbackByKey={feedbackByKey}
              feedbackBusyKey={feedbackBusyKey}
              onSetFeedback={setIssueFeedback}
              onRemoveFeedback={removeFeedback}
              isBookmarked={isBookmarked}
              onToggleBookmark={toggleBookmark}
              bookmarkBusyUrl={bookmarkBusyUrl}
            />
          )}

          {view === "scanning" && scan && scan.status !== "done" && (
            <ScanProgress
              key={scan.scanId}
              events={scan.events}
              status={scan.status}
              error={scan.error}
              onRetry={retryScan}
              onOpenSettings={openSettings}
              onCancel={cancelScan}
            />
          )}
          {view === "scanning" && (!scan || scan.status === "done") && (
            <>
              <TopBar crumb="Scan in progress" />
              <div className="empty mt20">
                <h3>No scan is running</h3>
                <p className="muted empty-text">Start a new scan to see live progress here.</p>
                <button type="button" className="btn mt12" onClick={() => go("discover")}>
                  Set up a scan
                </button>
              </div>
            </>
          )}

          {view === "results" && result && (
            <Results
              result={result}
              tab={resultsTab}
              onTabChange={setResultsTab}
              repoFilter={repoFilter}
              onRepoFilterChange={setRepoFilter}
              onOpen={(issue) => openIssue(issue, "results")}
              onEditSearch={() => go("discover")}
              isBookmarked={isBookmarked}
              onToggleBookmark={toggleBookmark}
              bookmarkBusyUrl={bookmarkBusyUrl}
              feedbackByKey={feedbackByKey}
              feedbackBusyKey={feedbackBusyKey}
              onSetFeedback={setIssueFeedback}
              onRemoveFeedback={removeFeedback}
              onSetRepoFeedback={setRepoFeedback}
            />
          )}
          {view === "results" && !result && (
            <>
              <TopBar crumb="Scan results" />
              <div className="empty mt20">
                <h3>No scan results loaded</h3>
                <p className="muted empty-text">Run a new scan or reopen a past one from your scan history.</p>
                <div className="row center mt12">
                  <button type="button" className="btn" onClick={() => go("discover")}>
                    Start a scan
                  </button>
                  <button type="button" className="btn ghost" onClick={() => go("history")}>
                    Scan history
                  </button>
                </div>
              </div>
            </>
          )}

          {view === "issue" && selected && (
            <IssueDetail
              ranked={selected}
              bookmarked={isBookmarked(selected.issue.url)}
              bookmarkBusy={bookmarkBusyUrl === selected.issue.url}
              onToggleBookmark={toggleBookmark}
              feedback={feedbackByKey.get(issueFeedbackKey(selected))}
              feedbackBusy={feedbackBusyKey === issueFeedbackKey(selected)}
              onSetFeedback={setIssueFeedback}
              onRemoveFeedback={removeFeedback}
              backLabel={issueOrigin === "saved" ? "Back to saved issues" : issueOrigin === "feedback" ? "Back to feedback" : "Back to results"}
              onBack={() => go(issueOrigin)}
            />
          )}
          {view === "issue" && !selected && (
            <>
              <TopBar crumb="Issue detail" back={{ label: "Back to results", onClick: () => go("results") }} />
              <div className="empty mt20">
                <h3>No issue selected</h3>
                <p className="muted empty-text">Pick an issue from your scan results or saved list to see its game plan here.</p>
                <div className="row center mt12">
                  <button type="button" className="btn" onClick={() => go("results")}>
                    Back to results
                  </button>
                  <button type="button" className="btn ghost" onClick={() => go("saved")}>
                    Saved issues
                  </button>
                </div>
              </div>
            </>
          )}

          {view === "saved" && (
            <SavedView
              bookmarks={bookmarks}
              loading={bookmarksLoading}
              onOpen={(issue) => openIssue(issue, "saved")}
              onRemove={toggleBookmark}
              onBrowse={() => go("discover")}
              bookmarkBusyUrl={bookmarkBusyUrl}
              feedbackByKey={feedbackByKey}
              feedbackBusyKey={feedbackBusyKey}
              onSetFeedback={setIssueFeedback}
              onRemoveFeedback={removeFeedback}
            />
          )}

          {view === "feedback" && (
            <FeedbackView
              feedback={feedbackList}
              loading={feedbackLoading}
              busyKey={feedbackBusyKey}
              onOpenIssue={(issue) => openIssue(issue, "feedback")}
              onUndo={(feedback) => void removeFeedback(feedback)}
              onBrowse={() => go("discover")}
            />
          )}

          {view === "history" && (
            <HistoryView
              items={history}
              loading={historyLoading}
              loadingScanId={loadingScanId}
              onOpenScan={(scanId) => void openHistoricalScan(scanId)}
              onNewScan={() => go("discover")}
            />
          )}

          {settingsOpen && <SettingsView onClose={closeSettings} onSaved={handleSettingsSaved} />}
        </TopBarActionsContext.Provider>

        <footer className="page-foot">
          <button type="button" className="foot-link" onClick={() => go("discover")}>
            Discover
          </button>
          <button type="button" className="foot-link" onClick={() => go("inspect")}>
            Inspect repo
          </button>
          <button type="button" className="foot-link" onClick={() => go("saved")}>
            Saved issues
          </button>
          <button type="button" className="foot-link" onClick={() => go("feedback")}>
            Feedback
          </button>
          <button type="button" className="foot-link" onClick={() => go("history")}>
            Scan history
          </button>
          <button type="button" className="foot-link" onClick={openSettings}>
            Settings
          </button>
          <a className="foot-link" href="https://github.com" target="_blank" rel="noreferrer noopener">
            GitHub ↗
          </a>
          <span className="foot-copy">© 2026 ScopeOS</span>
        </footer>
      </main>

      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} items={paletteItems} />

      <div className={`toast ${toast ? "show" : ""}`} role="status" aria-live="polite">
        {toast ?? ""}
      </div>
    </div>
  );
}
