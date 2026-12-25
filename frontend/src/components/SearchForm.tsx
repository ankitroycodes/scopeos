import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { QUICK_NICHE_TAGS } from "../lib/format";
import type { ScanRequest } from "../types";
import { IconSearch } from "./icons";

export interface FormDraft {
  handle: string;
  skills: string[];
  niche: string;
  includeBusywork: boolean;
  maxStars: string;
  includeMega: boolean;
}

// Defaults mirror the design: sweet-spot max of 5,000 stars, mega-repos gated off.
export const DEFAULT_FORM_DRAFT: FormDraft = {
  handle: "",
  skills: [],
  niche: "",
  includeBusywork: false,
  maxStars: "5000",
  includeMega: false,
};

const SUGGESTED_SKILLS = [
  "Python",
  "TypeScript",
  "Rust",
  "React",
  "Go",
  "JavaScript",
  "Node.js",
  "Django",
  "FastAPI",
  "Godot",
  "C#",
  "Java",
  "Docker",
  "Machine Learning",
];

interface Props {
  draft: FormDraft;
  onChange: (next: FormDraft) => void;
  onScan: (request: ScanRequest) => void | Promise<void>;
  busy: boolean;
  /** Server-side error from the last submit attempt (for example a 400 from validation). */
  error?: string | null;
  onClearError?: () => void;
  modelName?: string;
}

export default function SearchForm({ draft, onChange, onScan, busy, error, onClearError, modelName }: Props) {
  const [localError, setLocalError] = useState<string | null>(null);
  const [addingSkill, setAddingSkill] = useState(false);
  const [customSkill, setCustomSkill] = useState("");
  const customInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (addingSkill) customInputRef.current?.focus();
  }, [addingSkill]);

  const allChips = Array.from(new Set([...SUGGESTED_SKILLS, ...draft.skills]));
  const nicheTerms = draft.niche
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  const nicheActive = (tag: string) => nicheTerms.some((item) => item.toLowerCase() === tag.toLowerCase());

  const update = (patch: Partial<FormDraft>) => {
    setLocalError(null);
    onClearError?.();
    onChange({ ...draft, ...patch });
  };

  const toggleSkill = (skill: string) => {
    const exists = draft.skills.some((item) => item.toLowerCase() === skill.toLowerCase());
    update({
      skills: exists ? draft.skills.filter((item) => item.toLowerCase() !== skill.toLowerCase()) : [...draft.skills, skill],
    });
  };

  // Quick niche tags are merged into the free-text niche as comma-separated
  // terms so a contributor can combine tags with their own wording.
  const toggleNicheTag = (tag: string) => {
    const exists = nicheTerms.some((item) => item.toLowerCase() === tag.toLowerCase());
    const nextTerms = exists ? nicheTerms.filter((item) => item.toLowerCase() !== tag.toLowerCase()) : [...nicheTerms, tag];
    update({ niche: nextTerms.join(", ") });
  };

  const addCustomSkills = () => {
    const additions = customSkill
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
    if (!additions.length) return;
    const seen = new Set(draft.skills.map((item) => item.toLowerCase()));
    const next = [...draft.skills];
    for (const addition of additions) {
      const key = addition.toLowerCase();
      if (!seen.has(key)) {
        seen.add(key);
        next.push(addition);
      }
    }
    update({ skills: next });
    setCustomSkill("");
  };

  const onCustomKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter" || event.key === ",") {
      event.preventDefault();
      addCustomSkills();
    } else if (event.key === "Escape") {
      setAddingSkill(false);
      setCustomSkill("");
    }
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const cleanHandle = draft.handle.trim().replace(/^@+/, "").trim();
    const cleanNiche = draft.niche.trim().replace(/\s+/g, " ");
    if (!cleanHandle && draft.skills.length === 0 && !cleanNiche) {
      setLocalError("Add a GitHub handle, pick at least one skill, or enter a niche/focus to start a scan.");
      return;
    }
    if (cleanNiche.length > 300) {
      setLocalError("Niche / focus must be 300 characters or less.");
      return;
    }
    let parsedMaxStars: number | null = null;
    const maxStarsText = draft.maxStars.trim();
    if (maxStarsText) {
      if (!/^\d+$/.test(maxStarsText)) {
        setLocalError("Max stars must be a whole number (for example 2000).");
        return;
      }
      parsedMaxStars = Number(maxStarsText);
      if (parsedMaxStars < 50) {
        setLocalError("Max stars must be at least 50 — repos under 50 stars are always skipped.");
        return;
      }
      if (parsedMaxStars > 1_000_000) {
        setLocalError("Max stars must be 1,000,000 or less.");
        return;
      }
      if (parsedMaxStars >= 20000 && !draft.includeMega) {
        setLocalError("Repos with 20,000+ stars are excluded by default. Enable “Include mega-repos” or set a lower max.");
        return;
      }
    }
    setLocalError(null);
    void onScan({
      handle: cleanHandle || null,
      skills: draft.skills,
      niche: cleanNiche || null,
      include_busywork: draft.includeBusywork,
      max_stars: parsedMaxStars,
      include_mega_repos: draft.includeMega,
    });
  };

  const onMegaChange = (checked: boolean) => {
    // The default 5,000-star upper bound is lifted when mega-repos are enabled
    // (unless the contributor has typed their own explicit max).
    let nextMax = draft.maxStars;
    if (checked && nextMax.trim() === "5000") nextMax = "";
    else if (!checked && nextMax.trim() === "") nextMax = "5000";
    update({ includeMega: checked, maxStars: nextMax });
  };

  const shownError = localError || error || null;

  return (
    <form className="search-form" onSubmit={submit} noValidate>
      <div className="hero-search">
        <div className="hero-field">
          <span className="hero-icon" aria-hidden="true">
            <IconSearch size={17} />
          </span>
          <input
            id="gh-handle"
            className="hero-input"
            type="text"
            inputMode="text"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            placeholder="Search a GitHub handle, e.g. octocat"
            value={draft.handle}
            onChange={(event) => update({ handle: event.target.value })}
            disabled={busy}
            aria-label="GitHub handle"
            title="Optional — leave blank and pick skills or a niche below."
          />
          <button type="submit" className="btn hero-submit" disabled={busy}>
            {busy ? "Starting scan…" : "Find my repos →"}
          </button>
        </div>
      </div>

      <div className="setup-head">
        <div>
          <h2 className="setup-title">Configure your scan</h2>
          <p className="setup-sub">A handle, a few skills, or a niche on its own is enough to start.</p>
        </div>
        <span className="tag ok">
          {draft.skills.length} SKILL{draft.skills.length === 1 ? "" : "S"} SELECTED
        </span>
      </div>

      <div className="grid setup-grid">
        <section className="setup-col" aria-label="Skills and tools">
          <div className="col-head">
            <span className="col-title">Skills &amp; tools</span>
            <span className="col-meta">{draft.skills.length ? `${draft.skills.length} selected` : "Pick your stack"}</span>
          </div>
          <div className="chips" role="group" aria-label="Skill suggestions">
            {allChips.map((skill) => {
              const active = draft.skills.some((item) => item.toLowerCase() === skill.toLowerCase());
              return (
                <button
                  key={skill}
                  type="button"
                  className={`chip ${active ? "on" : ""}`}
                  aria-pressed={active}
                  onClick={() => toggleSkill(skill)}
                  disabled={busy}
                >
                  {skill}
                </button>
              );
            })}
            <button
              type="button"
              className={`chip chip-add ${addingSkill ? "on" : ""}`}
              onClick={() => setAddingSkill((value) => !value)}
              aria-expanded={addingSkill}
              disabled={busy}
            >
              + Add skill
            </button>
          </div>
          {addingSkill && (
            <div className="custom-skill-row">
              <input
                ref={customInputRef}
                className="input custom-skill-input"
                type="text"
                placeholder="e.g. Svelte, Kubernetes — press Enter to add"
                value={customSkill}
                onChange={(event) => setCustomSkill(event.target.value)}
                onKeyDown={onCustomKeyDown}
                disabled={busy}
                aria-label="Add a custom skill"
              />
              <button type="button" className="btn ghost sm" onClick={addCustomSkills} disabled={busy || !customSkill.trim()}>
                Add
              </button>
              <button
                type="button"
                className="btn ghost sm"
                onClick={() => {
                  setAddingSkill(false);
                  setCustomSkill("");
                }}
                disabled={busy}
              >
                Done
              </button>
            </div>
          )}
        </section>

        <section className="setup-col" aria-label="Niche or focus">
          <div className="col-head">
            <span className="col-title">Niche or focus</span>
            <span className="col-meta">Optional · tags or free text</span>
          </div>
          <div className="chips" role="group" aria-label="Quick niche tags">
            {QUICK_NICHE_TAGS.map((tag) => {
              const active = nicheActive(tag);
              return (
                <button
                  key={tag}
                  type="button"
                  className={`chip ${active ? "on" : ""}`}
                  aria-pressed={active}
                  onClick={() => toggleNicheTag(tag)}
                  disabled={busy}
                >
                  {tag}
                </button>
              );
            })}
          </div>
          <input
            id="niche-focus"
            className="input niche-input"
            type="text"
            maxLength={300}
            autoComplete="off"
            placeholder="e.g. self-hosted observability, CLI tools for Rust, Godot plugins"
            value={draft.niche}
            onChange={(event) => update({ niche: event.target.value })}
            disabled={busy}
            aria-label="Niche or focus (comma-separated)"
          />
        </section>

        <section className="setup-col" aria-label="Star range and filters">
          <div className="col-head">
            <span className="col-title">Star range</span>
            <span className="col-meta">Sweet spot 50–5,000</span>
          </div>
          <div className="row star-range">
            <input
              className="input star-num"
              type="number"
              value={50}
              readOnly
              aria-label="Minimum stars (fixed at 50)"
              title="Repositories under 50 stars are always skipped."
            />
            <span className="muted" aria-hidden="true">
              —
            </span>
            <input
              id="max-stars"
              className="input star-num"
              type="number"
              inputMode="numeric"
              min={50}
              max={1000000}
              step={50}
              placeholder={draft.includeMega ? "No upper limit" : "5000"}
              value={draft.maxStars}
              onChange={(event) => update({ maxStars: event.target.value })}
              disabled={busy}
              aria-label="Maximum stars"
            />
          </div>
          <label className="check" title="Lifts the default 5,000-star upper bound; enter a max above to cap it.">
            <input type="checkbox" checked={draft.includeMega} onChange={(event) => onMegaChange(event.target.checked)} disabled={busy} />
            Include mega-repos (20k+ stars)
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={draft.includeBusywork}
              onChange={(event) => update({ includeBusywork: event.target.checked })}
              disabled={busy}
            />
            Include docs / translation / meta tasks
          </label>
        </section>
      </div>

      {shownError && (
        <div className="error" role="alert">
          {shownError}
        </div>
      )}

      <div className="row between form-actions">
        <span className="small form-note" title={modelName ? `Ranking model: ${modelName}` : undefined}>
          We check repo health before ranking issues{modelName ? ` with ${modelName}` : ""}.
        </span>
        <span className="hint form-hint">Repositories under 50 stars or with 100+ open PRs are always skipped.</span>
      </div>
    </form>
  );
}
