import type {
  Bookmark,
  FeedbackRequest,
  HealthResponse,
  IssueFeedback,
  LLMStatus,
  LLMTestRequest,
  LLMTrace,
  RankedIssue,
  RepoInspectRequest,
  RepoInspectResult,
  ScanHistoryItem,
  ScanRequest,
  ScanResult,
  ScanStatus,
  SettingsUpdate,
  SettingsView,
} from "./types";

export const API_BASE = (import.meta.env.VITE_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  clientId?: string;
  signal?: AbortSignal;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (options.clientId) headers["X-Client-Id"] = options.clientId;

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      method: options.method || "GET",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: options.signal,
    });
  } catch (error) {
    if ((error as Error).name === "AbortError") throw error;
    throw new ApiError(`Cannot reach the ScopeOS backend at ${API_BASE}. Is it running?`, 0);
  }

  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const payload = (await response.json()) as { detail?: unknown };
      if (typeof payload.detail === "string") detail = payload.detail;
      else if (Array.isArray(payload.detail)) {
        detail = payload.detail
          .map((item) => {
            if (item && typeof item === "object" && "msg" in item) {
              const record = item as { msg?: unknown; loc?: unknown };
              const location = Array.isArray(record.loc) ? record.loc.filter((part) => part !== "body").join(".") : "";
              return location ? `${location}: ${String(record.msg)}` : String(record.msg);
            }
            return String(item);
          })
          .join("; ");
      } else if (payload.detail) detail = JSON.stringify(payload.detail);
    } catch {
      // keep the status text
    }
    throw new ApiError(detail, response.status);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const api = {
  health: () => request<HealthResponse>("/health"),
  llmStatus: (light = false) => request<LLMStatus>(light ? "/llm/status?light=true" : "/llm/status"),

  getSettings: () => request<SettingsView>("/api/settings"),
  updateSettings: (body: SettingsUpdate) => request<SettingsView>("/api/settings", { method: "POST", body }),
  testLLM: (body: LLMTestRequest) => request<LLMStatus>("/llm/test", { method: "POST", body }),

  startScan: (body: ScanRequest, clientId: string) =>
    request<{ scan_id: string }>("/scan", { method: "POST", body, clientId }),

  getScan: (scanId: string, clientId: string) =>
    request<ScanStatus>(`/scan/${encodeURIComponent(scanId)}?client_id=${encodeURIComponent(clientId)}`),

  scanEventsUrl: (scanId: string, clientId: string) =>
    `${API_BASE}/scan/${encodeURIComponent(scanId)}/events?client_id=${encodeURIComponent(clientId)}`,

  cancelScan: (scanId: string, clientId: string) =>
    request<{ cancelled: boolean }>(`/scan/${encodeURIComponent(scanId)}/cancel`, { method: "POST", clientId }),

  listBookmarks: (clientId: string) => request<Bookmark[]>("/bookmarks", { clientId }),
  addBookmark: (issue: RankedIssue, clientId: string) =>
    request<Bookmark>("/bookmark", { method: "POST", body: { issue }, clientId }),
  removeBookmark: (bookmarkId: string, clientId: string) =>
    request<{ removed: boolean }>(`/bookmark/${encodeURIComponent(bookmarkId)}`, { method: "DELETE", clientId }),

  listFeedback: (clientId: string) => request<IssueFeedback[]>("/feedback", { clientId }),
  setFeedback: (body: FeedbackRequest, clientId: string) =>
    request<IssueFeedback>("/feedback", { method: "POST", body, clientId }),
  removeFeedback: (feedbackId: string, clientId: string) =>
    request<{ removed: boolean }>(`/feedback/${encodeURIComponent(feedbackId)}`, { method: "DELETE", clientId }),

  listScans: (clientId: string) => request<ScanHistoryItem[]>("/scans", { clientId }),
  getScanResult: (scanId: string, clientId: string) =>
    request<ScanResult>(`/scans/${encodeURIComponent(scanId)}`, { clientId }),
  getScanTrace: (scanId: string, clientId: string) =>
    request<LLMTrace[]>(`/scans/${encodeURIComponent(scanId)}/trace`, { clientId }),

  inspectRepo: (body: RepoInspectRequest, clientId: string, signal?: AbortSignal) =>
    request<RepoInspectResult>("/repos/inspect", { method: "POST", body, clientId, signal }),
};
