import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from "react";
import { api } from "../api";
import type { LLMStatus, LLMTestRequest, SecretState, SettingsUpdate, SettingsView } from "../types";
import { IconClose, IconGithub, IconSearch, IconSettings } from "./icons";

type PresetId = "groq" | "gemini" | "ollama" | "custom";

interface Preset {
  id: PresetId;
  label: string;
  baseUrl: string;
  model: string;
  hint: string;
}

const PRESETS: Preset[] = [
  {
    id: "groq",
    label: "Groq",
    baseUrl: "https://api.groq.com/openai/v1",
    model: "llama-3.3-70b-versatile",
    hint: "Cloud API. Create a key at console.groq.com.",
  },
  {
    id: "gemini",
    label: "Gemini",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai/",
    model: "gemini-2.0-flash",
    hint: "Google's OpenAI-compatible endpoint. Get a key from Google AI Studio.",
  },
  {
    id: "ollama",
    label: "Local Ollama",
    baseUrl: "http://localhost:11434/v1",
    model: "qwen2.5:7b",
    hint: "Runs on this machine. Start it with `ollama serve`; any key value works.",
  },
  {
    id: "custom",
    label: "Custom endpoint",
    baseUrl: "",
    model: "",
    hint: "Any OpenAI-compatible URL, including a tunnel ending in /v1.",
  },
];

type PageId = "model" | "github" | "integrations" | "credentials";

const NAV: { group: string; sub: string; items: { id: PageId; label: string; icon: ReactNode }[] }[] = [
  {
    group: "Connections",
    sub: "Endpoints and keys",
    items: [
      { id: "model", label: "Model", icon: <IconSettings size={16} /> },
      { id: "github", label: "GitHub", icon: <IconGithub size={16} /> },
      { id: "integrations", label: "Integrations", icon: <IconSettings size={16} /> },
    ],
  },
  {
    group: "Maintenance",
    sub: "Saved data",
    items: [{ id: "credentials", label: "Saved credentials", icon: <IconClose size={16} /> }],
  },
];

const PAGE_TITLES: Record<PageId, { title: string; sub: string }> = {
  model: { title: "Model", sub: "The language model that scores repos and writes game plans." },
  github: { title: "GitHub", sub: "Used for repository search, health checks, and contributor docs." },
  integrations: { title: "Integrations", sub: "Optional services. Leave these empty to skip them." },
  credentials: { title: "Saved credentials", sub: "Keys stored on this server. Clearing them cannot be undone." },
};

function normalizeUrl(url: string): string {
  return url.trim().replace(/\/+$/, "").toLowerCase();
}

function detectPreset(baseUrl: string): PresetId | null {
  const normalized = normalizeUrl(baseUrl);
  if (!normalized) return null;
  const match = PRESETS.find((preset) => preset.id !== "custom" && normalizeUrl(preset.baseUrl) === normalized);
  return match ? match.id : "custom";
}

interface ClearFlags {
  github: boolean;
  llmKey: boolean;
  tavily: boolean;
  supabaseKey: boolean;
}

const EMPTY_CLEARED: ClearFlags = { github: false, llmKey: false, tavily: false, supabaseKey: false };

type TestState =
  | { status: "idle" }
  | { status: "testing" }
  | { status: "ok"; result: LLMStatus }
  | { status: "fail"; message: string };

function IconChevronUpDown({ size = 14 }: { size?: number }) {
  return (
    <svg viewBox="0 0 16 16" width={size} height={size} fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <path d="m5 6 3-3 3 3M5 10l3 3 3-3" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function IconTrash({ size = 14 }: { size?: number }) {
  return (
    <svg viewBox="0 0 16 16" width={size} height={size} fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
      <path d="M2.5 4h11M6 4V2.8h4V4M4 4l.7 9h6.6L12 4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function Row({ label, meta, control, wide = false }: { label: string; meta?: ReactNode; control: ReactNode; wide?: boolean }) {
  return (
    <div className={`cs-row${wide ? " cs-row-wide" : ""}`}>
      <div className="cs-row-label">
        <span>{label}</span>
        {meta && <div className="cs-row-meta">{meta}</div>}
      </div>
      <div className="cs-row-control">{control}</div>
    </div>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="cs-section">
      <h3>{title}</h3>
      <div className="cs-card">{children}</div>
    </section>
  );
}

interface SecretFieldProps {
  id: string;
  state: SecretState | null;
  cleared: boolean;
  value: string;
  onChange: (value: string) => void;
  onToggleClear: () => void;
  placeholder: string;
  disabled: boolean;
}

function SecretField({ id, state, cleared, value, onChange, onToggleClear, placeholder, disabled }: SecretFieldProps) {
  const [visible, setVisible] = useState(false);
  const isSet = Boolean(state?.is_set);
  return (
    <div className="cs-secret">
      <div className="cs-input-wrap">
        <input
          id={id}
          className="cs-input"
          type={visible ? "text" : "password"}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          placeholder={cleared ? "Will be cleared on save" : isSet ? `Saved ••••${state?.last4 ?? ""}` : placeholder}
          disabled={disabled}
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
        />
        <button type="button" className="cs-input-action" onClick={() => setVisible((v) => !v)} disabled={disabled} aria-pressed={visible}>
          {visible ? "Hide" : "Show"}
        </button>
      </div>
      <div className="cs-row-meta">
        {cleared ? (
          <span className="cs-badge warn">Will be cleared</span>
        ) : isSet ? (
          <span className="cs-badge ok">Saved ••••{state?.last4 ?? ""}</span>
        ) : (
          <span className="cs-badge">Not set</span>
        )}
        {(isSet || cleared) && (
          <button type="button" className="cs-link" onClick={onToggleClear} disabled={disabled}>
            {cleared ? "Undo" : "Clear"}
          </button>
        )}
      </div>
    </div>
  );
}

interface Props {
  onClose: () => void;
  onSaved: (view: SettingsView) => void;
}

export default function SettingsView({ onClose, onSaved }: Props) {
  const [view, setView] = useState<SettingsView | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [page, setPage] = useState<PageId>("model");
  const [query, setQuery] = useState("");
  const [confirmClear, setConfirmClear] = useState(false);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const dialogRef = useRef<HTMLDivElement>(null);

  const [githubToken, setGithubToken] = useState("");
  const [llmBaseUrl, setLlmBaseUrl] = useState("");
  const [llmModel, setLlmModel] = useState("");
  const [llmApiKey, setLlmApiKey] = useState("");
  const [tavilyApiKey, setTavilyApiKey] = useState("");
  const [supabaseUrl, setSupabaseUrl] = useState("");
  const [supabaseKey, setSupabaseKey] = useState("");
  const [cleared, setCleared] = useState<ClearFlags>(EMPTY_CLEARED);
  const [preset, setPreset] = useState<PresetId | null>(null);
  const [testState, setTestState] = useState<TestState>({ status: "idle" });

  const baseUrlRef = useRef<HTMLInputElement>(null);
  const testing = testState.status === "testing";
  const busy = saving || testing;

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setLoadError(null);
    api
      .getSettings()
      .then((data) => {
        if (cancelled) return;
        setView(data);
        setLlmBaseUrl(data.llm_base_url);
        setLlmModel(data.llm_model);
        setSupabaseUrl(data.supabase_url);
        setGithubToken("");
        setLlmApiKey("");
        setTavilyApiKey("");
        setSupabaseKey("");
        setCleared(EMPTY_CLEARED);
        setPreset(detectPreset(data.llm_base_url));
        setTestState({ status: "idle" });
        setFormError(null);
        setConfirmClear(false);
      })
      .catch((error: unknown) => {
        if (!cancelled) setLoadError(error instanceof Error ? error.message : "Could not load settings.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [reloadKey]);

  const dirty = useMemo(() => {
    if (!view) return false;
    return (
      githubToken.trim() !== "" ||
      llmApiKey.trim() !== "" ||
      tavilyApiKey.trim() !== "" ||
      supabaseKey.trim() !== "" ||
      Object.values(cleared).some(Boolean) ||
      llmBaseUrl.trim() !== view.llm_base_url ||
      llmModel.trim() !== view.llm_model ||
      supabaseUrl.trim() !== view.supabase_url
    );
  }, [view, githubToken, llmApiKey, tavilyApiKey, supabaseKey, cleared, llmBaseUrl, llmModel, supabaseUrl]);

  const requestClose = useCallback(() => {
    if (busy) return;
    if (dirty) {
      setConfirmDiscard(true);
      return;
    }
    onClose();
  }, [busy, dirty, onClose]);

  // Focus the dialog on open, lock page scroll behind it, and restore focus on close.
  useEffect(() => {
    const previouslyFocused = document.activeElement as HTMLElement | null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    dialogRef.current?.focus();
    return () => {
      document.body.style.overflow = previousOverflow;
      previouslyFocused?.focus?.();
    };
  }, []);

  // Escape cancels the discard prompt first, then closes. Tab stays inside the dialog.
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        if (confirmDiscard) setConfirmDiscard(false);
        else requestClose();
        return;
      }
      if (event.key !== "Tab" || !dialogRef.current) return;
      const focusable = Array.from(
        dialogRef.current.querySelectorAll<HTMLElement>(
          'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        ),
      );
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && (active === first || !dialogRef.current.contains(active))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && active === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [confirmDiscard, requestClose]);

  const resetTest = () => {
    if (testState.status !== "idle") setTestState({ status: "idle" });
  };

  const changeBaseUrl = (value: string) => {
    setLlmBaseUrl(value);
    setPreset(detectPreset(value));
    setFormError(null);
    resetTest();
  };

  const changeModel = (value: string) => {
    setLlmModel(value);
    setFormError(null);
    resetTest();
  };

  const changeSecret = (setter: (value: string) => void, clearKey: keyof ClearFlags, value: string) => {
    setter(value);
    if (cleared[clearKey]) setCleared((prev) => ({ ...prev, [clearKey]: false }));
    setFormError(null);
    resetTest();
  };

  const toggleClear = (key: keyof ClearFlags) => {
    const willClear = !cleared[key];
    setCleared((prev) => ({ ...prev, [key]: willClear }));
    if (willClear) {
      if (key === "github") setGithubToken("");
      else if (key === "llmKey") {
        setLlmApiKey("");
        resetTest();
      } else if (key === "tavily") setTavilyApiKey("");
      else setSupabaseKey("");
    }
    setFormError(null);
  };

  const applyPreset = (presetId: PresetId) => {
    const definition = PRESETS.find((item) => item.id === presetId);
    if (!definition) return;
    setPreset(presetId);
    setLlmBaseUrl(definition.baseUrl);
    setLlmModel(definition.model);
    setFormError(null);
    resetTest();
    if (presetId === "custom") window.setTimeout(() => baseUrlRef.current?.focus(), 0);
  };

  const runTest = async () => {
    if (busy) return;
    setFormError(null);
    setTestState({ status: "testing" });
    const payload: LLMTestRequest = { llm_base_url: llmBaseUrl.trim(), llm_model: llmModel.trim() };
    const typedKey = llmApiKey.trim();
    if (typedKey) payload.llm_api_key = typedKey;
    else if (cleared.llmKey) payload.llm_api_key = "";
    try {
      const result = await api.testLLM(payload);
      if (result.reachable) setTestState({ status: "ok", result });
      else setTestState({ status: "fail", message: result.error || "The endpoint did not respond." });
    } catch (error) {
      setTestState({ status: "fail", message: error instanceof Error ? error.message : "Connection test failed." });
    }
  };

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setFormError(null);
    const base = llmBaseUrl.trim();
    const model = llmModel.trim();
    if (!base) {
      setPage("model");
      setFormError("LLM base URL is required. Pick a provider or enter your endpoint URL.");
      return;
    }
    if (!model) {
      setPage("model");
      setFormError("LLM model is required. Pick a provider or enter the model name.");
      return;
    }

    const payload: SettingsUpdate = { llm_base_url: base, llm_model: model, supabase_url: supabaseUrl.trim() };
    const token = githubToken.trim();
    if (token) payload.github_token = token;
    else if (cleared.github) payload.github_token = "";
    const apiKey = llmApiKey.trim();
    if (apiKey) payload.llm_api_key = apiKey;
    else if (cleared.llmKey) payload.llm_api_key = "";
    const tavily = tavilyApiKey.trim();
    if (tavily) payload.tavily_api_key = tavily;
    else if (cleared.tavily) payload.tavily_api_key = "";
    const supabaseSecret = supabaseKey.trim();
    if (supabaseSecret) payload.supabase_service_role_key = supabaseSecret;
    else if (cleared.supabaseKey) payload.supabase_service_role_key = "";

    setSaving(true);
    try {
      const updated = await api.updateSettings(payload);
      setView(updated);
      setLlmBaseUrl(updated.llm_base_url);
      setLlmModel(updated.llm_model);
      setSupabaseUrl(updated.supabase_url);
      setGithubToken("");
      setLlmApiKey("");
      setTavilyApiKey("");
      setSupabaseKey("");
      setCleared(EMPTY_CLEARED);
      setPreset(detectPreset(updated.llm_base_url));
      setTestState({ status: "idle" });
      onSaved(updated);
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "Could not save settings.");
    } finally {
      setSaving(false);
    }
  };

  const clearAllCredentials = async () => {
    if (busy) return;
    setSaving(true);
    setFormError(null);
    try {
      const updated = await api.updateSettings({
        github_token: "",
        llm_api_key: "",
        tavily_api_key: "",
        supabase_service_role_key: "",
      });
      setView(updated);
      setGithubToken("");
      setLlmApiKey("");
      setTavilyApiKey("");
      setSupabaseKey("");
      setCleared(EMPTY_CLEARED);
      setConfirmClear(false);
      setTestState({ status: "idle" });
      onSaved(updated);
    } catch (error) {
      setFormError(error instanceof Error ? error.message : "Could not clear credentials.");
    } finally {
      setSaving(false);
    }
  };

  const discard = () => {
    setConfirmDiscard(false);
    setReloadKey((key) => key + 1);
  };

  const discardAndClose = () => {
    setConfirmDiscard(false);
    onClose();
  };

  const activePreset = PRESETS.find((item) => item.id === preset) || null;
  const q = query.trim().toLowerCase();
  const navVisible = (label: string) => !q || label.toLowerCase().includes(q);
  const pageInfo = PAGE_TITLES[page];

  return (
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) requestClose();
      }}
    >
      <div className="modal-dialog" role="dialog" aria-modal="true" aria-label="Settings" ref={dialogRef} tabIndex={-1}>
        <form className="cs-shell" onSubmit={handleSubmit} noValidate>
          <button type="button" className="cs-close" onClick={requestClose} aria-label="Close settings" disabled={saving}>
            <IconClose size={16} />
          </button>

          <aside className="cs-nav" aria-label="Settings sections">
            <div className="cs-search">
              <IconSearch size={15} />
              <input
                type="search"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search settings"
                aria-label="Search settings"
              />
            </div>

            <div className="cs-nav-head">
              <span className="cs-nav-title">Settings</span>
              <span className="cs-nav-sub">Stored on this server</span>
            </div>

            {NAV.map((group) => {
              const items = group.items.filter((item) => navVisible(item.label));
              if (!items.length) return null;
              return (
                <div key={group.group} className="cs-nav-group">
                  <div className="cs-nav-head">
                    <span className="cs-nav-title">{group.group}</span>
                    <span className="cs-nav-sub">{group.sub}</span>
                  </div>
                  {items.map((item) => (
                    <button
                      key={item.id}
                      type="button"
                      className={`cs-nav-item${page === item.id ? " on" : ""}`}
                      onClick={() => {
                        setPage(item.id);
                        setConfirmClear(false);
                      }}
                      aria-current={page === item.id ? "page" : undefined}
                    >
                      <span className="cs-nav-icon">{item.icon}</span>
                      {item.label}
                    </button>
                  ))}
                </div>
              );
            })}
          </aside>

          <div className="cs-content">
            {loading && !view && <div className="loading-row">Loading settings…</div>}
            {loadError && (
              <div className="error" role="alert">
                <b>Could not load settings:</b> {loadError}{" "}
                <button type="button" className="link-btn" onClick={() => setReloadKey((key) => key + 1)} disabled={loading}>
                  Retry
                </button>
              </div>
            )}

            {view && (
              <>
                <header className="cs-page-head">
                  <h2>{pageInfo.title}</h2>
                  <p>{pageInfo.sub}</p>
                </header>

                {page === "model" && (
                  <>
                    <Section title="Provider">
                      <Row
                        label="Provider"
                        control={
                          <div className="cs-select">
                            <select
                              value={preset ?? "custom"}
                              onChange={(event) => applyPreset(event.target.value as PresetId)}
                              disabled={busy}
                              aria-label="Provider preset"
                            >
                              {PRESETS.map((item) => (
                                <option key={item.id} value={item.id}>
                                  {item.label}
                                </option>
                              ))}
                            </select>
                            <IconChevronUpDown />
                          </div>
                        }
                        wide
                        meta={<span>{activePreset ? activePreset.hint : "Enter any OpenAI-compatible URL."}</span>}
                      />
                      <Row
                        label="Base URL"
                        control={
                          <input
                            id="settings-llm-base-url"
                            ref={baseUrlRef}
                            className="cs-input"
                            type="text"
                            inputMode="url"
                            value={llmBaseUrl}
                            onChange={(event) => changeBaseUrl(event.target.value)}
                            placeholder="http://localhost:11434/v1"
                            disabled={busy}
                            autoComplete="off"
                            autoCapitalize="none"
                            spellCheck={false}
                          />
                        }
                      />
                      <Row
                        label="Model"
                        control={
                          <input
                            id="settings-llm-model"
                            className="cs-input"
                            type="text"
                            value={llmModel}
                            onChange={(event) => changeModel(event.target.value)}
                            placeholder="qwen2.5:7b"
                            disabled={busy}
                            autoComplete="off"
                            autoCapitalize="none"
                            spellCheck={false}
                          />
                        }
                      />
                    </Section>

                    <Section title="Credentials">
                      <Row
                        label="API key"
                        wide
                        control={
                          <SecretField
                            id="settings-llm-api-key"
                            state={view.llm_api_key}
                            cleared={cleared.llmKey}
                            value={llmApiKey}
                            onChange={(value) => changeSecret(setLlmApiKey, "llmKey", value)}
                            onToggleClear={() => toggleClear("llmKey")}
                            placeholder="Paste your key"
                            disabled={busy}
                          />
                        }
                      />
                    </Section>

                    <Section title="Connection">
                      <Row
                        label="Connection status"
                        meta={
                          <span>
                            {testState.status === "ok"
                              ? `Model ${testState.result.model} responded${testState.result.latency_ms != null ? ` in ${testState.result.latency_ms} ms` : ""}. Testing does not save anything.`
                              : testState.status === "fail"
                                ? `${testState.message} Testing does not save anything.`
                                : "Checks that the endpoint answers and whether JSON mode works. Testing does not save anything."}
                          </span>
                        }
                        control={
                          <div className="cs-test">
                            {testState.status === "ok" && <span className="cs-pill ok">Verified</span>}
                            {testState.status === "fail" && <span className="cs-pill bad">Failed</span>}
                            <button type="button" className="cs-button" onClick={() => void runTest()} disabled={busy}>
                              {testing ? "Testing…" : "Test connection"}
                            </button>
                          </div>
                        }
                      />
                    </Section>
                  </>
                )}

                {page === "github" && (
                  <Section title="Access">
                    <Row
                      label="Personal access token"
                      wide
                      meta={<span>Read-only with public repository access is enough. Without one, GitHub limits search to about 10 requests a minute.</span>}
                      control={
                        <SecretField
                          id="settings-github-token"
                          state={view.github_token}
                          cleared={cleared.github}
                          value={githubToken}
                          onChange={(value) => changeSecret(setGithubToken, "github", value)}
                          onToggleClear={() => toggleClear("github")}
                          placeholder="ghp_… or github_pat_…"
                          disabled={busy}
                        />
                      }
                    />
                  </Section>
                )}

                {page === "integrations" && (
                  <>
                    <Section title="Web discovery">
                      <Row
                        label="Tavily API key"
                        wide
                        meta={<span>Finds newer repositories that GitHub search misses.</span>}
                        control={
                          <SecretField
                            id="settings-tavily-key"
                            state={view.tavily_api_key}
                            cleared={cleared.tavily}
                            value={tavilyApiKey}
                            onChange={(value) => changeSecret(setTavilyApiKey, "tavily", value)}
                            onToggleClear={() => toggleClear("tavily")}
                            placeholder="tvly-…"
                            disabled={busy}
                          />
                        }
                      />
                    </Section>

                    <Section title="Storage">
                      <Row
                        label="Supabase URL"
                        meta={<span>Enables a shared cache, bookmarks, and scan history.</span>}
                        control={
                          <input
                            id="settings-supabase-url"
                            className="cs-input"
                            type="text"
                            inputMode="url"
                            value={supabaseUrl}
                            onChange={(event) => {
                              setSupabaseUrl(event.target.value);
                              setFormError(null);
                            }}
                            placeholder="https://your-project.supabase.co"
                            disabled={busy}
                            autoComplete="off"
                            autoCapitalize="none"
                            spellCheck={false}
                          />
                        }
                      />
                      <Row
                        label="Service role key"
                        wide
                        meta={<span>Stays on the server. Run supabase/schema.sql in your project first.</span>}
                        control={
                          <SecretField
                            id="settings-supabase-key"
                            state={view.supabase_service_role_key}
                            cleared={cleared.supabaseKey}
                            value={supabaseKey}
                            onChange={(value) => changeSecret(setSupabaseKey, "supabaseKey", value)}
                            onToggleClear={() => toggleClear("supabaseKey")}
                            placeholder="sb_secret_… or JWT"
                            disabled={busy}
                          />
                        }
                      />
                    </Section>
                  </>
                )}

                {page === "credentials" && (
                  <Section title="Danger zone">
                    <Row
                      label="Clear all saved credentials"
                      meta={<span>Removes the GitHub token, LLM key, Tavily key, and Supabase key from this server.</span>}
                      control={
                        confirmClear ? (
                          <div className="cs-test">
                            <button type="button" className="cs-button" onClick={() => setConfirmClear(false)} disabled={saving}>
                              Cancel
                            </button>
                            <button type="button" className="cs-button danger" onClick={() => void clearAllCredentials()} disabled={saving}>
                              {saving ? "Clearing…" : "Confirm"}
                            </button>
                          </div>
                        ) : (
                          <button type="button" className="cs-button danger" onClick={() => setConfirmClear(true)} disabled={saving}>
                            <IconTrash />
                            Clear credentials
                          </button>
                        )
                      }
                    />
                  </Section>
                )}

                {formError && (
                  <div className="error" role="alert">
                    <b>Could not save:</b> {formError}
                  </div>
                )}
              </>
            )}
          </div>

          {view && dirty && confirmDiscard && (
            <div className="cs-savebar" role="region" aria-label="Discard unsaved changes?">
              <span>Discard your unsaved changes and close?</span>
              <div className="cs-savebar-actions">
                <button type="button" className="cs-button" onClick={() => setConfirmDiscard(false)}>
                  Keep editing
                </button>
                <button type="button" className="cs-button danger" onClick={discardAndClose}>
                  Discard and close
                </button>
              </div>
            </div>
          )}
          {view && dirty && !confirmDiscard && (
            <div className="cs-savebar" role="region" aria-label="Unsaved changes">
              <span>You have unsaved changes.</span>
              <div className="cs-savebar-actions">
                <button type="button" className="cs-button" onClick={discard} disabled={saving}>
                  Discard
                </button>
                <button type="submit" className="cs-button primary" disabled={busy}>
                  {saving ? "Saving…" : "Save changes"}
                </button>
              </div>
            </div>
          )}
        </form>
      </div>
    </div>
  );
}
