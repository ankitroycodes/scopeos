# ScopeOS — LLM-agnostic open-source contribution finder

Finding a genuinely good first contribution on GitHub is harder than writing
the code. **ScopeOS** searches repositories first (plus the web), applies a
star sweet spot, drops stale, congested or blocked repositories with
**deterministic Python health checks**, measures real **PR acceptance odds**,
then uses **any OpenAI-compatible LLM** to score each repository and surviving
issue and write a focused PR game plan for the top matches.

```
GitHub handle + skills + niche/focus
        │
        ▼
① Profile ingestion ── public repos (+ READMEs) → languages / tools /
        │               niche domains + domain topics
        ▼
② Repo-first discovery ─ LLM query plan (topic: + niche keywords) → repository
        │                 search (star range, freshness, non-archived) +
        │                 issue search + Tavily
        ▼
③ Health filters & ─── pure Python: repo fresh ≤30d, archived?, star policy,
   busywork screen      unassigned, no linked open PR, active maintainers,
        │               setup docs, <100 open PRs, low-value busywork
        │               (translations, typos, version bumps, meta tickets)
        ▼
④ Repo + issue AI ───── calibrated 0–100 rubric: repo fit + why_contribute
   scoring              (LLM + ±20 deterministic adjustment); then one issue
        │               per call → strict JSON (fit_score, summary, ...)
        ▼
   Game plans + trace ── top 3 issues → markdown steps + files to read first
                         every raw LLM call captured live and on the scan
```

---

## Features

- **Any model, three connection modes** — direct cloud API (Groq, Gemini,
  OpenAI, Azure, OpenRouter, …), local runtime (Ollama, llama.cpp, vLLM), or a
  cloud GPU model tunneled to your terminal via Cloudflare Tunnel / SSH. Only
  `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` change. See
  [`docs/llm-setup.md`](docs/llm-setup.md) and [`docs/tunneling.md`](docs/tunneling.md).
- **Niche / domain focus** — an optional free-text **Niche / Focus** field
  plus quick tags (`CLI tools`, `DevTools`, `Self-hosted`, `AI/ML tooling`,
  `Game dev`, `Web performance`, `Audio/Media`, `Security`). ScopeOS infers
  domains from GitHub repo descriptions, topics, and READMEs, then feeds
  `topic:` search qualifiers and domain keywords into query generation and
  scoring.
- **Deterministic busywork filtering** — translation/i18n-only tasks, typo,
  grammar, broken-link and README wording tweaks, label/version bumps, and
  "good first issue" meta-tickets are skipped before any LLM call (with
  `busywork_*` rejection reasons) unless `include_busywork=true` or your niche
  explicitly asks for that kind of work. Real code work (including i18n
  frameworks, parsers, and docs tooling) is never filtered.
- **Calibrated 0–100 rubric** — both repo and issue prompts use the same bands:
  `0–39` generic/off-niche/trivial busywork, `40–64` decent tech match but
  generic domain or low impact, `65–79` strong tech + niche match with
  meaningful code work, `80–89` rare high-leverage PR in a very healthy repo,
  `90–100` unicorn match. Impact + niche alignment are rewarded over easy or
  minimal changes.
- **Live AI Trace / Raw I/O viewer** — every OpenAI-compatible scan call is
  captured with its `step` (`query_gen`, `repo_scoring`, `issue_scoring`,
  `game_plan`), target, model, exact messages sent, exact unparsed raw
  response (think blocks preserved), latency, token usage, and status/error.
  Traces stream live as `llm_trace` SSE events, are stored on the scan, and
  show up in the UI under **Show AI I/O (N calls)** with copyable Prompt Sent
  and Raw Response Received blocks. The terminal also prints a concise
  `[LLM] step=… latency=…ms tokens=…` line per call.
- **Repo-first discovery with a star sweet spot** — default range is
  **50–5,000 stars**. Repos under 50★ are always skipped; **mega-repos (20,000★+)**
  are excluded unless `include_mega_repos=true`; an optional `max_stars` caps
  the range. 5k–20k★ repos are allowed but ranked lower than smaller, active
  projects. LLM-written repo queries cannot override these enforced qualifiers.
- **PR acceptance odds & repo health** — the last 10 closed PRs per repo give
  median merge/close speed (`fast` ≤48h, `moderate` ≤7d, `slow` >7d) and
  `first_time_friendliness` (share of merged PRs from outside contributors,
  bots/maintainers excluded). Also tracks commits in the last 30 days,
  `CONTRIBUTING` presence + excerpt, and open beginner-issue count. Repos with
  **100+ open PRs** are rejected as `pr_backlog_congested`.
- **Repo + issue scoring** — each surviving repo gets an LLM `repo_fit_score`
  (0–100) with a `why_contribute` blurb, then a deterministic `[-20, +20]`
  adjustment from its signals (clamped 0–100; heuristic fallback on LLM
  failure). The UI opens on **Best Repos** with expandable starter issues and a
  CONTRIBUTING context prompt; an **All Issues** tab keeps the flat issue list.
- **Deterministic filters before the LLM** — stale repos, archived repos,
  star-policy violations, congested PR queues, assigned issues, issues with a
  linked open PR, repositories with inactive maintainers, and repositories
  without setup docs never reach an issue prompt. No tokens are spent on
  garbage, and small models stay accurate.
- **Strict, validated scoring** — one LLM call per repo and one per issue, JSON
  mode with automatic prompt-only fallback, Pydantic validation, one repair
  retry with the validation error. Partial failures are skipped/reported;
  total failure ends the scan with a clear error.
- **PR game plans** — the top 3 issues get markdown steps grounded in the
  repository tree, `CONTRIBUTING.md` snippet, README setup section, and the
  issue body.
- **Live progress** — the backend streams scan events over Server-Sent Events
  (`/scan/{id}/events`), with polling fallback in the UI.
- **No-login bookmarks & scan history** — a browser-generated device UUID is
  sent as `X-Client-Id`; bookmarks and past scans are isolated per device.
- **Optional Supabase** — repo-metadata TTL cache, bookmarks, and scan history
  in Postgres via PostgREST using the server-side service-role key. Without
  Supabase the same API works with an in-memory store.
- **Optional web discovery** — Tavily search surfaces newer/underrated repos
  that GitHub search alone misses; the stage is skipped when no key is set.
- **Also a CLI** — `python -m backend.cli --skills Python` runs the same
  pipeline in the terminal and prints a readable report or raw JSON.

### Stretch features included

- **Copy AI context prompt** — every issue detail modal has a one-click
  "Copy AI context prompt" button (game plan + files to read first), and each
  Best Repos card can copy a repo-level CONTRIBUTING context prompt including
  the excerpt, PR odds, and starter issues.

Not included (deliberately deferred): weekly digest cron emails, user
accounts/social features.

---

## Quick start

Prerequisites: **Python 3.12+**, **Node.js 20+** (npm), and a running
OpenAI-compatible LLM endpoint (or an API key for a cloud provider).

### One command: start everything

Clone the repository and enter the project folder:

```bash
git clone https://github.com/ankitroycodes/scopeos.git
cd scopeos
```

No editor or IDE is needed:

- **Windows:** double-click `start.bat` (or run it from any terminal). On first run it installs the backend packages automatically.
- **macOS / Linux:** run `./start.sh` from a terminal.

Both run `run.py`, which checks the Python packages and ports first, and keeps
the window open if something fails so the error stays readable.


After installing the backend and frontend dependencies once (steps 1-2 below),
run this from the project root:

```powershell
.venv\Scripts\python.exe run.py    # or simply: python run.py
```

`run.py` is a standard-library-only launcher that:

- uses `.venv\Scripts\python.exe` when present (falling back to the Python
  running the script) to start `uvicorn backend.main:app --reload --port 8000`;
- runs `npm install` in `frontend/` automatically if `node_modules` is missing,
  then starts `npm run dev`;
- polls `http://127.0.0.1:8000/health` and `http://localhost:5173` until both
  respond, then opens `http://localhost:5173` in your default browser;
- on `Ctrl+C`, stops both process trees cleanly (via `taskkill /F /T /PID` on
  Windows or process groups on macOS/Linux) so no orphaned `node`/`uvicorn`
  processes keep ports 5173 or 8000 open.

### 1. Backend

```powershell
# from the repository root
uv venv                       # or: python -m venv .venv
.venv\Scripts\activate        # PowerShell: .venv\Scripts\Activate.ps1
uv pip install -r backend\requirements-dev.txt   # or: pip install -r backend\requirements-dev.txt

Copy-Item .env.example .env   # then edit .env
```

Edit `.env`:

```dotenv
GITHUB_TOKEN=ghp_...          # strongly recommended (60 req/h → 5000 req/h)
LLM_BASE_URL=http://localhost:11434/v1
LLM_API_KEY=ollama
LLM_MODEL=qwen2.5:7b
```

Check the model connection, then start the API:

```powershell
.venv\Scripts\python.exe scripts\check_llm.py
.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --port 8000
```

- API: <http://localhost:8000> · interactive docs: <http://localhost:8000/docs>
- Health: <http://localhost:8000/health> · LLM status: <http://localhost:8000/llm/status>

> `GITHUB_TOKEN` is optional for a first try. Without it GitHub allows only
> 60 requests/hour (search: ~10/min), which is usually not enough for a full
> scan. A fine-grained or classic PAT with public read access is sufficient.

### 2. Frontend

```powershell
cd frontend
npm install
Copy-Item .env.example .env    # VITE_API_BASE_URL=http://localhost:8000
npm run dev
```

Open <http://localhost:5173>. The header pill turns green with your model name
when the backend can reach the LLM. Enter a GitHub handle, pick skills, and/or
add a **Niche / focus** (free text and/or quick tags), optionally toggle
**Include low-value docs / translation / meta tasks**, set a **Max stars**
ceiling and/or toggle **Include mega-repos**, and press **Find my repos**. While
the scan runs, expand **Show AI I/O (N calls)** in the progress panel to watch
each LLM prompt and raw response stream in (completed scans keep the same
viewer under Results).

You don't actually have to edit `.env` by hand: click **Settings** in the header
(next to the LLM pill) to configure `GITHUB_TOKEN`, the LLM endpoint via presets
(Groq, Gemini, Local Ollama, or Custom / Tunneled URL), and the optional
`TAVILY_API_KEY` / Supabase values. Use **Test LLM Connection** to probe the
form values before saving; **Save settings** writes them to the project-root
`.env` and applies them to the running backend immediately, so the status pill
and config hints refresh without a restart. Secrets are never sent back to the
browser — only whether they're set and their last 4 characters.

### 3. Or use the CLI

```powershell
.venv\Scripts\python.exe -m backend.cli --skills Python,React
.venv\Scripts\python.exe -m backend.cli --handle octocat --skills Godot --json
.venv\Scripts\python.exe -m backend.cli --niche "CLI tools, self-hosted" --include-busywork
```

Progress events go to stderr; the final ranked report (or JSON) goes to stdout.

---

## Configuration (`.env`)

All settings are read from the project-root `.env` or environment variables
(environment wins). Full commented template: [`.env.example`](.env.example).
The core values can also be managed from the in-app **Settings** dialog, which
updates the same `.env` file (preserving comments and unrelated keys) and
hot-reloads the GitHub, LLM, Tavily, and Supabase clients.

| Variable | Default | Description |
| --- | --- | --- |
| `GITHUB_TOKEN` | empty | GitHub PAT. Enables search (30 req/min) and a 5,000 req/h core limit |
| `GITHUB_API_URL` | `https://api.github.com` | Override for GitHub Enterprise |
| `LLM_BASE_URL` | `http://localhost:11434/v1` | OpenAI-compatible endpoint |
| `LLM_API_KEY` | `unused` | Bearer token for the LLM endpoint |
| `LLM_MODEL` | `qwen2.5:7b` | Model/deployment name |
| `LLM_API_VERSION` | empty | Only for Azure OpenAI (`?api-version=…`) |
| `LLM_TIMEOUT_SECONDS` | `120` | LLM request timeout |
| `LLM_MAX_CONCURRENCY` | `4` | Parallel triage calls |
| `LLM_JSON_MODE` | `true` | Try `response_format=json_object`, fall back to prompt JSON |
| `LLM_TEMPERATURE` | `0.1` | Sampling temperature |
| `TAVILY_API_KEY` | empty | Enables web discovery stage when set |
| `SUPABASE_URL` | empty | Supabase project URL (optional) |
| `SUPABASE_SERVICE_ROLE_KEY` | empty | Supabase service-role key — server-side only (legacy alias `SUPABASE_SERVICE_KEY` also accepted) |
| `CACHE_TTL_HOURS` | `24` | Repo metadata/docs/maintainer-comment cache TTL |
| `HEALTH_WINDOW_DAYS` | `30` | Max days since last push |
| `MAINTAINER_REPLY_DAYS` | `14` | Recency window for maintainer comments |
| `MAINTAINER_SAMPLE_SIZE` | `5` | How many recently updated open issues are inspected |
| `MAINTAINER_MIN_REPLIES` | `2` | Maintainer comments needed within the window to count as active |
| `MAX_REPOS_PER_SCAN` | `15` | Cap on repos checked (after star ordering / web slots) |
| `MAX_ISSUES_PER_SCAN` | `40` | Cap on candidate issues checked |
| `MAX_ISSUES_PER_REPO` | `5` | Cap on issues checked per repository |
| `MAX_QUERIES` | `5` | Cap on GitHub issue queries executed |
| `MAX_REPO_QUERIES` | `3` | Cap on GitHub repository-search queries executed |
| `PR_SAMPLE_SIZE` | `10` | Closed PRs sampled per repo for merge speed + friendliness |
| `MAX_OPEN_PRS_PER_REPO` | `100` | Open-PR count at/above which a repo is rejected as congested |
| `MAX_GAME_PLANS` | `3` | Top picks that receive PR game plans |
| `RETRY_MAX_ATTEMPTS` | `3` | Retries for transient LLM/GitHub errors |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated browser origins |

Frontend: `VITE_API_BASE_URL` (default `http://localhost:8000`) in
`frontend/.env`.

---

## How the pipeline works

Implementation: [`backend/pipeline.py`](backend/pipeline.py).

### 1. Profile ingestion (`profile.py`)

- Handle → `GET /users/{handle}/repos` (up to 3 pages, forks/archived skipped,
  repos active in the last year weighted higher). Languages become
  `Profile.languages` shares; topics and languages the user actually uses
  become `inferred_skills`. READMEs for up to 6 recent owned repos are fetched
  (best-effort) to help infer domains.
- **Niche/domain focus (`domains.py`):** 16 domains (the 8 quick tags plus
  Observability, DevOps & Infra, Backend & APIs, Frontend & UI, Data &
  Analytics, Databases, Testing & QA, Mobile). `Profile.niche` holds the
  cleaned free text; `Profile.domains` lists explicit-niche canonical domains
  first, then domains inferred from descriptions/topics/READMEs (raw niche text
  is kept when unmatched); `Profile.domain_topics` blends canonical spec
  topics, raw GitHub topics, and inferred-domain topics.
- Manual skills are merged, deduplicated case-insensitively, manual first.
- Invalid handle → clear error. Unknown handle with manual skills (or niche) →
  profile is still built with a note; unknown handle alone → error. A scan can
  be started with a niche/focus alone.

### 2. Repo-first discovery

- One LLM call turns the profile into `repo_queries` (up to
  `MAX_REPO_QUERIES`), 2–3 GitHub issue-search queries (`is:issue`, `is:open`,
  label/qualifier constraints), and up to 3 web queries. When a niche/domain is
  present, the prompt asks for `topic:<tag>` repo queries and domain keywords,
  and the fallback templates lead with those too. Repo queries are not
  allowed to pin stars/freshness/archived/fork/repo qualifiers; the client
  strips any the model adds (issue queries also strip `repo:`/`user:`/`org:`),
  and the pipeline injects enforced `archived:false pushed:>… stars:…`
  qualifiers (`repo_policy.enrich_repo_query`) matching the request's star
  settings.
- If the LLM call fails — or omits `repo_queries` — built-in templates fill
  them (warned in the result).
- **Star policy** (`repo_policy.py`): default sweet spot is **50–5,000★**.
  `<50★` is always excluded. Mega-repos (`≥20,000★`) are excluded unless
  `include_mega_repos=true`. An optional `max_stars` caps the range (must be
  ≥50; values ≥20,000 require the mega toggle). 5k–20k★ repos remain eligible
  but receive a lower discovery priority and a negative score adjustment.
- Repository search (REST `/search/repositories`) runs the enriched repo
  queries. The best eligible hits are expanded via core REST
  `/repos/{owner}/{repo}/issues` for `good first issue` / `help wanted` issues;
  those become starter issues even if issue search missed them.
- GitHub issue search (REST `/search/issues`) runs concurrently and
  deduplicates by `repo#number`; fetched repo metadata is then checked locally
  against the same star policy. Rejection reasons (`below_star_minimum`,
  `above_max_stars`, `mega_repo_excluded`) are counted before issue scoring.
- Candidate repos are ordered by `discovery_priority` (sweet-spot star band,
  pushed within 30 days, open beginner issues, small open-issue count, source
  diversity) and capped at `MAX_REPOS_PER_SCAN`.
- **Web discovery (optional):** Tavily results are scanned for `github.com`
  URLs, deduplicated against GitHub-found repos, capped at
  `max(1, max_repos_per_scan // 2)`, and their open `good first issue` /
  `help wanted` issues are fetched directly (or the repo's recent unassigned
  issues when none carry those labels).

### 3. Deterministic health filters & PR odds (`filters.py`, `repo_policy.py`)

Every rule returns `{rule, passed, reason_code, detail}` and candidates are
checked as:

| Rule | Passes when | Rejection code |
| --- | --- | --- |
| `repo_fresh` | Repo not archived and `pushed_at` within `HEALTH_WINDOW_DAYS` | `archived_repo`, `stale_repo`, `stale_unknown` |
| `unassigned` | `assignees` is empty | `already_assigned` |
| `no_linked_open_pr` | Issue timeline has no `cross-referenced` **open pull request** | `linked_open_pr` (timeline unavailable → `timeline_unavailable`) |
| `maintainer_active` | At least `MAINTAINER_MIN_REPLIES` of the last `MAINTAINER_SAMPLE_SIZE` updated open issues have a non-bot `OWNER`/`MEMBER`/`COLLABORATOR` comment within `MAINTAINER_REPLY_DAYS` | `maintainer_inactive` |
| `docs_present` | `CONTRIBUTING.md` (any case or in `.github/`/`docs/`) **or** README has a setup/install/development section with concrete commands | `docs_missing` |
| `pr_backlog_manageable` | Fewer than `MAX_OPEN_PRS_PER_REPO` (default 100) open pull requests | `pr_backlog_congested` |

**Busywork pre-screen (`filters.py::classify_busywork`):** before an issue is
queued for scoring, a deterministic classifier flags low-value work and skips
it with a reason code:

| Category | Reason code | Examples |
| --- | --- | --- |
| `translation` | `busywork_translation` | "Add Portuguese translation", "i18n: add French locale", "Translate README" |
| `docs_typo` | `busywork_docs_typo` | "Fix typo in README", "Fix broken link in docs", "Update README wording" |
| `version_bump` | `busywork_version_bump` | "Bump version to 2.0.0", "chore(deps): bump …", "Update dependencies" |
| `meta_ticket` | `busywork_meta_ticket` | "Good first issue" with no task, "Meta: label new contributors", tracking issues |

Title signals dominate; the body is only inspected when the title lacks
code-work signals. Strong code-work exceptions (i18n framework/parser bugs,
markdown parser/renderer work, docs tooling) are never filtered. Busywork is
kept when the request sets `include_busywork=true` or the niche text explicitly
asks for it (e.g. "documentation", "translations", "fix typos", "release
notes"). Surviving code-work candidates get a priority boost and busywork gets
a penalty in the candidate ordering and prompt notes.

Repo-level PR acceptance odds and health signals (stored in `RepoSignals` and
exposed on each `TopRepo`):

- **Speed:** the last `PR_SAMPLE_SIZE` (10) closed PRs come from core REST
  `/pulls?state=closed&sort=updated`. Median hours from created → merged (or
  closed if unmerged) maps to `maintainer_speed`: `fast` ≤48h, `moderate` ≤7d,
  `slow` >7d, `unknown` with no usable timestamps.
- **First-time friendliness:** of sampled merged PRs, the share merged from
  outside contributors (bots excluded; `OWNER`/`MEMBER`/`COLLABORATOR` count as
  maintainers). `null` when no PRs merged.
- **Activity & queue:** commits in the last 30 days (capped at 100; empty-repo
  409 → 0) and open PR count (paginated, capped at 100).
- **Contributing:** `CONTRIBUTING` presence, path, and a ≤900-character text
  excerpt; plus count of open beginner issues (`good first issue` /
  `help wanted`).

Repo metadata, docs, trimmed maintainer comments, signals, and the CONTRIBUTING
excerpt are cached together in `Storage` (cache version 2) for `CACHE_TTL_HOURS`;
issue timelines and file trees are always fetched fresh. Rejected candidates
are counted in `stats.rejection_counts` and never sent to the LLM.

### 4. Repo + issue AI ranking & game plans (`llm_client.py`, `prompts.py`)

- **Calibrated rubric:** both repo and issue scoring prompts share explicit
  bands — `0–39` generic/off-niche/trivial busywork, `40–64` decent tech match
  but generic domain or low impact, `65–79` strong tech + niche match with
  meaningful code work, `80–89` rare high-leverage PR in a very healthy repo,
  `90–100` unicorn match. Prompts reward impact + niche alignment over easy or
  minimal changes, and issue prompts carry the deterministic busywork
  pre-screen note (real code work vs. low-value busywork). Repo prompts tag
  each starter issue as `(code work)` or `(low-value busywork: <category>)`.
- Each surviving repo gets one `score_repo` call with the profile (including
  niche/domains/domain topics), repo metadata, `RepoSignals`, up to 3 starter
  issues, README excerpt, and CONTRIBUTING excerpt. Output must be JSON:
  `repo_fit_score` (0–100) and `why_contribute`.
- A deterministic `repo_signal_adjustment` in `[-20, +20]` (rewards sweet-spot
  stars, fast reviews, friendly merges, recent commits, manageable PR queue,
  CONTRIBUTING; penalizes mega/slow/inactive/congested) is added and clamped to
  0–100. On LLM failure the base is 55 + adjustment, `why_contribute` is built
  from the signals, and the fallback is reported (`stats.repo_scoring_fallbacks`).
- Each surviving issue gets its own chat call with the profile, repo metadata,
  labels, and a truncated issue body. Output must be JSON:
  `fit_score` (0–100), `summary`, `skills_needed`, `estimated_effort`
  (`<1h` / `1-3h` / `3-8h` / `>1 day`), `red_flags`.
- Tolerated sloppiness: effort aliases (`medium` → `3-8h`), `"84/100"` → `84`,
  JSON wrapped in code fences or prose, and reasoning/think blocks prepended to
  the JSON. The parser strips think blocks before JSON extraction, while the
  trace keeps the unmodified raw response. Anything still invalid triggers one
  repair call with the validation error; then the issue is skipped.
- `ScanResult.top_repos` is the flat repo-first list (scored repos with top 3
  starter issues, sorted by repo fit). Issues are ranked by
  `(-fit_score, -repo_fit_score, -stars, repo name, issue number)`. The top
  `MAX_GAME_PLANS` picks get a second call with the repo tree (≤120 entries), a
  truncated `CONTRIBUTING.md` snippet, README setup excerpt, and the issue body,
  returning markdown steps and `files_to_read`.
- **AI Trace:** every OpenAI-compatible scan call (`query_gen`, `repo_scoring`,
  `issue_scoring`, `game_plan`) is wrapped with a trace capturing the step,
  target (`repo` or `repo#issue`, `null` for query generation), model, exact
  `messages` sent, exact unparsed `raw_response` (think blocks and all),
  `latency_ms`, prompt/completion/total tokens when the provider returns usage,
  and `status` (`ok`/`error`) + error. Failed transport attempts, JSON-mode
  fallback calls, and repair retries are each recorded separately; status
  probes (`/llm/status`) stay untraced. The wrapper prints a one-line
  `[LLM] step=… latency=…ms tokens=… target=…` summary. Traces are emitted live
  as `llm_trace` events during the scan and stored in `ScanResult.trace`.
- Progress events: `stage_started`, `stage_progress`, `repo_scored` (score,
  fallback flag, signals), `issue_scored` (score/title/url), `llm_trace` (one
  raw LLM call), `warning`, then `done` or `error`. In the UI, trace events are
  excluded from the plain log and shown in the collapsible **Show AI I/O (N
  calls)** viewer (chronological call list with step/target/latency/token/status
  badges, click to expand copyable **Prompt Sent** and **Raw Response
  Received** blocks, auto-scrolling to the newest call while running). Completed
  scans show the same viewer under Results.

---

## API reference

Base URL locally: `http://localhost:8000`. CORS is enabled for
`CORS_ORIGINS`. Errors are `{"detail": "..."}`; request validation errors are
FastAPI's standard 422, pipeline/validation failures are 400.

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | `{status, github_configured, supabase_configured, web_search_configured}` |
| `GET` | `/llm/status?probe_json=false` | Reachability, latency, model, JSON-mode probe result |
| `POST` | `/llm/test` | Probe draft `{llm_base_url?, llm_api_key?, llm_model?}` values without saving |
| `GET` | `/api/settings` | Current non-secret values + masked secret status (`is_set`, `last4`) |
| `POST` | `/api/settings` | Validate, persist to `.env`, and hot-reload runtime clients (partial update) |
| `POST` | `/profile` | Build a profile without scanning: `{handle?, skills[], niche?}` |
| `POST` | `/scan` | Start a scan (202): `{handle?, skills[], niche?, include_busywork?, max_stars?, include_mega_repos?}` → `{scan_id}` |
| `GET` | `/scan/{id}` | Poll status: `{status, events[], result, error, trace[]}` (live + stored traces) |
| `GET` | `/scan/{id}/events` | SSE stream of `data: <ScanEvent JSON>` lines (includes live `llm_trace` events), ends after `done`/`error` |
| `GET` | `/bookmarks` | List the device's bookmarks |
| `POST` | `/bookmark` | Save a ranked issue: `{issue: RankedIssue}` (idempotent per issue URL) |
| `DELETE` | `/bookmark/{id}` | Remove one of the device's bookmarks |
| `GET` | `/scans?limit=20` | Completed scan history (summary rows) |
| `GET` | `/scans/{id}` | Full stored `ScanResult` (includes `trace[]`) |
| `GET` | `/scans/{id}/trace` | Just the stored/live `LLMTrace[]` for a scan (404 for unknown or other-client scans) |

**Client identity:** send `X-Client-Id: <uuid>` (the frontend generates and
keeps one in `localStorage`). A `client_id` query parameter is accepted on GET
endpoints — useful for `EventSource`, which cannot send custom headers. Missing
header falls back to `anonymous`. Scan jobs, bookmarks, and history are scoped
to the client id.

```powershell
# Start a scan (default star sweet spot: 50..5000, mega-repos excluded)
$r = Invoke-RestMethod -Method Post http://localhost:8000/scan `
  -Headers @{ "X-Client-Id" = "demo-device" } `
  -ContentType "application/json" `
  -Body '{"handle":"octocat","skills":["Python"],"max_stars":2000}'
$r.scan_id

# Poll it
Invoke-RestMethod "http://localhost:8000/scan/$($r.scan_id)" -Headers @{ "X-Client-Id" = "demo-device" }
```

`ScanResult` includes `top_repos` (repo-first recommendations with signals and
starter issues), `top_picks`, `repos`, and `trace` (the captured LLM calls).
Older stored scans without `top_repos` or `trace` still load — both default to
`[]`, the UI falls back to the All Issues list, and the trace viewer simply
stays hidden. `max_stars` must be ≥50; values ≥20,000 require
`include_mega_repos: true`. `niche` is optional free text (≤300 chars);
`include_busywork` defaults to `false`.

```powershell
# Niche-focused scan + read the captured LLM trace
$body = '{"handle":"octocat","skills":["Python"],"niche":"CLI tools, self-hosted"}'
$r = Invoke-RestMethod -Method Post http://localhost:8000/scan -Headers @{ "X-Client-Id" = "demo-device" } -ContentType "application/json" -Body $body
Invoke-RestMethod "http://localhost:8000/scans/$($r.scan_id)/trace" -Headers @{ "X-Client-Id" = "demo-device" }
```

---

## Project structure

```
scopeos/
├── backend/
│   ├── main.py            # FastAPI app factory, routes, SSE, in-memory job manager
│   ├── pipeline.py        # repo-first orchestration + profile building
│   ├── repo_policy.py     # star policy, PR-odds summary, score adjustment, fallbacks
│   ├── schemas.py         # Pydantic contracts (Profile, TopRepo, ScanResult, LLMTrace, …)
│   ├── domains.py         # niche/domain specs, detection, topic/keyword search plan
│   ├── filters.py         # deterministic health/PR-backlog rules + busywork classifier
│   ├── github_client.py   # Async GitHub REST client (retries, rate limits, docs/tree)
│   ├── llm_client.py      # OpenAI-compatible wrapper: queries, triage, game plans, trace capture
│   ├── prompts.py         # prompt templates, calibrated rubric, fallback queries, think-safe JSON
│   ├── web_search.py      # Tavily provider + GitHub URL extraction
│   ├── db.py              # Storage: Supabase PostgREST + in-memory mirror
│   ├── profile.py         # handle validation, skill inference, merging
│   ├── config.py          # env-driven Settings
│   ├── settings_store.py  # masking, validation, atomic .env persistence
│   ├── cli.py             # `python -m backend.cli`
│   ├── requirements.txt / requirements-dev.txt / Dockerfile
│   └── tests/             # pytest suite (repo policy, filters, profile, github, llm, web, pipeline, api, db)
├── frontend/
│   ├── src/App.tsx        # tabs (Scan / Saved / History), settings modal, scan lifecycle, SSE + polling
│   ├── src/api.ts         # typed fetch client, X-Client-Id
│   ├── src/types.ts       # mirrors backend schemas
│   ├── src/components/    # SearchForm, ScanProgress, AITraceViewer, Results, RepoCard,
│   │                      # IssueModal, SavedView, HistoryView, SettingsModal, HowItWorks,
│   │                      # ScoreBadge, BookmarkButton
│   ├── src/lib/           # formatting, trace/prompt rendering, context prompt, safe markdown renderer
│   └── vercel.json / .env.example
├── supabase/schema.sql    # tables, indexes, RLS lockdown
├── scripts/check_llm.py   # LLM preflight CLI
├── run.py                 # one-command launcher: backend + frontend + browser
├── docs/llm-setup.md      # 3 connection modes, tuning, failure behaviour
├── docs/tunneling.md      # Cloudflare Tunnel (quick + named) and SSH forwarding
├── render.yaml            # Render blueprint for the backend
├── .github/workflows/ci.yml
└── .env.example
```

---

## Supabase setup (optional)

1. Create a project at <https://supabase.com>.
2. Open **SQL Editor** and run [`supabase/schema.sql`](supabase/schema.sql).
   It creates `cached_repos`, `saved_issues`, `scan_history`, indexes, and
   enables Row Level Security **with no public policies** — the tables are
   reachable only with the service-role key.
3. Put the project URL and **service-role** key in `.env` (or enter them in
   **Settings** in the app):

   ```dotenv
   SUPABASE_URL=https://<project>.supabase.co
   SUPABASE_SERVICE_ROLE_KEY=eyJ...
   ```

   The older name `SUPABASE_SERVICE_KEY` still works.

4. Restart the backend (or just save in **Settings**). `/health` reports
   `supabase_configured: true`, and the footer shows `Storage: Supabase`.

The service-role key stays server-side and must never be placed in the
frontend or committed. If Supabase is unreachable during a request, the
backend logs a warning and transparently falls back to its in-memory store.
Note that the in-memory store is per-process and resets on restart, and that
scan **jobs** (in-progress events) are always in memory — scan **history** is
persisted after completion.

---

## Testing

```powershell
.venv\Scripts\python.exe -m pytest backend/tests -q
```

207 tests cover the star policy, PR-odds math, and score adjustment
(`test_repo_policy.py`), niche/domain specs, detection, README/profile domain
inference, and `topic:`/keyword fallback queries (`test_domains.py`),
deterministic filters (including PR backlog and busywork classification for
translations, typos/docs-only, version bumps, meta-tickets, and code-work
exceptions), profile building, the GitHub client (pagination, retries,
linked-PR extraction, docs discovery, repository search, closed pulls, commit
counts, open-PR caps, beginner issues), the LLM client (JSON repair/fallback,
retries, sanitization, repo-query top-up, repo scoring, calibrated rubric
bands, think-block-tolerant JSON extraction, exact AI trace capture including
raw responses, tokens, failed attempts, fallback calls, repair retries, and
live listener callbacks), web search, the full pipeline with fakes (repo-first
discovery, star/mega filtering, repo grouping/top_repos, PR odds, backlog
rejection, busywork skip/opt-in, niche query steering, README fetch, repo
scoring boost + heuristic fallback, starter-issue caps, cache reuse including
signals, legacy query path, partial/total failures, game plans, live
`llm_trace` events + stored trace round-trip), the HTTP API (scan polling +
SSE, star-filter validation, `top_repos`/`trace` round-trip + legacy payloads,
`/scans/{id}/trace` + client isolation, history, bookmarks, CORS, settings
masking/validation/persistence/runtime reload), and Supabase PostgREST
round-trips with a mock transport. No network or API keys are needed for the
test suite.

Frontend type-check and production build:

```powershell
cd frontend
npm run build
```

---

## Deployment

### Frontend → Vercel

1. Import the repo in Vercel; set **Root Directory** to `frontend`
   (`vercel.json` already sets the framework, build command, output dir, and
   SPA rewrite).
2. Add environment variable `VITE_API_BASE_URL=https://<your-backend>.onrender.com`.
3. Deploy, then add the Vercel URL to the backend's `CORS_ORIGINS`.

### Backend → Render (or any Docker host)

[`render.yaml`](render.yaml) defines a Docker web service using
[`backend/Dockerfile`](backend/Dockerfile) with health check `/health`.

1. Push the repo to GitHub, then in Render: **New → Blueprint** and pick it.
2. Fill the `sync: false` variables: `GITHUB_TOKEN`, `LLM_API_KEY` (or your
   local/tunnel URL and key), `TAVILY_API_KEY`, `SUPABASE_URL`,
   `SUPABASE_SERVICE_ROLE_KEY`, and `CORS_ORIGINS`
   (e.g. `https://scopeos.vercel.app`).
3. A cloud deployment needs an LLM reachable from the public internet — either
   a direct cloud API (Mode 1) or a tunneled model with an API key. A
   `localhost` LLM only works when the backend runs locally.
4. The in-app **Settings** screen works on Render for the current process, but
   Render's filesystem and dashboard env vars are managed by the platform:
   changes written to `.env` disappear on redeploy/restart, and existing
   dashboard env vars take precedence at boot. For permanent changes on hosted
   deployments, update the env vars in the Render dashboard.

### Docker locally

```powershell
docker build -f backend/Dockerfile -t scopeos-api .
docker run --rm -p 8000:8000 --env-file .env scopeos-api
```

(On Windows, Docker Desktop resolves `localhost` in `.env` to the container
itself; use `host.docker.internal` for a local Ollama.)

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `run.py` shows "Port 8000 is already in use" | An earlier ScopeOS run is still open. Close that terminal (or stop the process on port 8000 / 5173) and start again. |
| `run.py` window closes instantly | Errors now stay on screen until you press Enter. Read the `ERROR:` line; it names the failed step. |
| Frontend shows **Backend unreachable** | Start uvicorn on port 8000, or fix `VITE_API_BASE_URL` |
| Header says **LLM unreachable** | Run `scripts/check_llm.py`; check `LLM_BASE_URL` ends with `/v1` for Ollama/vLLM/llama.cpp; check the tunnel is still up |
| `LLM scoring failed for all N` | Endpoint returned errors/unparseable output for every issue — check the model name, `LLM_TIMEOUT_SECONDS`, or try `LLM_JSON_MODE=false` |
| Scan is slow / empty without `GITHUB_TOKEN` | Unauthenticated search is limited (~10 searches/min) and may return 403 rate-limit errors; add a PAT |
| `No issues passed the health filters` | Try different skills; the default thresholds (30-day push window, 2 maintainer replies in 14 days) are strict on purpose — see `.env.example` to tune them |
| Too many "good first issue" docs/typo tasks | They are skipped by default now — check `busywork_*` in the rejection chips, or enable **Include low-value docs / translation / meta tasks** / `include_busywork: true` if you actually want them |
| Want to see exactly what was sent to the model | Expand **Show AI I/O (N calls)** during or after a scan, call `GET /scans/{id}/trace`, or read the `[LLM] step=…` lines in the backend terminal |
| Bookmarks/history vanish after backend restart | You are on the in-memory store — configure Supabase |
| Model ignores JSON instructions | Most OpenAI-compatible servers work with `LLM_JSON_MODE=true`; if a provider rejects `response_format`, the client retries without it automatically |

---

## License / attribution

Built as a semester project from the ScopeOS plan. Uses GitHub's public REST
API, an OpenAI-compatible inference endpoint of your choice, optionally Tavily
web search and Supabase storage.
