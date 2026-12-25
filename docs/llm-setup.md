# LLM setup — one client, three connection modes

ScopeOS never imports a provider SDK or model-specific code. Every AI call goes
through `backend/llm_client.py`, an `AsyncOpenAI` client configured by exactly
three environment variables:

| Variable | Purpose |
| --- | --- |
| `LLM_BASE_URL` | Base URL of any OpenAI-compatible `/chat/completions` endpoint |
| `LLM_API_KEY` | Bearer token (use `ollama`, `unused`, … for unauthenticated local servers) |
| `LLM_MODEL` | Model or deployment name the server expects |

The easiest way to switch modes is the **Settings** button in the app header:
pick a preset (Groq, Gemini, Local Ollama, or Custom / Tunneled URL), fill in
the key and model, press **Test LLM Connection**, then **Save**. ScopeOS writes
the three variables to the project-root `.env` and applies them immediately —
no restart is needed.

You can still edit `.env` by hand and restart the backend instead. Verify any
configuration from the command line with:

```powershell
.venv\Scripts\python.exe scripts\check_llm.py            # table output + JSON-mode probe
.venv\Scripts\python.exe scripts\check_llm.py --json     # machine-readable
```

The same probe powers `GET /llm/status`, `POST /llm/test` (used by the Settings
dialog to test unsaved draft values), and the status pill in the frontend.

---

## Mode 1 — Direct cloud API

Any provider exposing an OpenAI-compatible chat completions endpoint works.

| Provider | `LLM_BASE_URL` | Example `LLM_MODEL` |
| --- | --- | --- |
| Groq | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | `gemini-2.0-flash` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |
| OpenRouter | `https://openrouter.ai/api/v1` | `meta-llama/llama-3.3-70b-instruct` |
| Together / Fireworks / DeepInfra | provider's `/v1` URL | provider's model slug |
| Azure OpenAI | `https://<resource>.openai.azure.com/openai/deployments/<deployment>` | deployment name |

For Azure also set `LLM_API_VERSION=2024-10-21` (the client appends
`?api-version=...` automatically).

```dotenv
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_API_KEY=gsk_...
LLM_MODEL=llama-3.3-70b-versatile
```

Once deployed publicly, this is the mode to use on Render/Railway/Fly: the
hosted backend reaches the provider over HTTPS and your browser never sees the
key.

---

## Mode 2 — Local LLM

Run any OpenAI-compatible runtime on the same machine as the backend.

### Ollama

```powershell
ollama pull qwen2.5:7b
ollama serve            # listens on http://localhost:11434
```

```dotenv
LLM_BASE_URL=http://localhost:11434/v1
LLM_API_KEY=ollama
LLM_MODEL=qwen2.5:7b
```

### llama.cpp server

```powershell
llama-server -m .\models\qwen2.5-7b-instruct-q4_k_m.gguf --port 8080 --jinja
```

```dotenv
LLM_BASE_URL=http://localhost:8080/v1
LLM_API_KEY=unused
LLM_MODEL=qwen2.5-7b-instruct
```

### vLLM

```bash
vllm serve Qwen/Qwen2.5-7B-Instruct --port 8000
```

```dotenv
LLM_BASE_URL=http://localhost:8000/v1
LLM_API_KEY=unused
LLM_MODEL=Qwen/Qwen2.5-7B-Instruct
```

Small-model tips that are already built in:

- **One issue per call.** Triage never batches issues, so 7B-class models keep
  their accuracy. Lower `LLM_MAX_CONCURRENCY` to `1`–`2` on a single GPU.
- **JSON mode with graceful fallback.** ScopeOS requests
  `response_format={"type":"json_object"}` when `LLM_JSON_MODE=true`. If the
  server rejects that parameter, the client retries without it and relies on
  the "reply with a single JSON object" prompt plus `extract_json_object`.
- **Strict validation + one repair retry.** Responses are parsed with Pydantic;
  the single retry includes the validation error so the model can fix itself.
- **Long timeouts.** `LLM_TIMEOUT_SECONDS=120` (or higher for slow hardware).

---

## Mode 3 — Cloud-hosted model tunneled to your terminal

When the model runs on a remote GPU box (RunPod, Vast, a university cluster, a
Colab-style VM), you can expose it to your local backend either through
**Cloudflare Tunnel** (public HTTPS URL, works anywhere) or **SSH port
forwarding** (private, no public URL). Both end up looking like a local
OpenAI-compatible endpoint to ScopeOS.

See **[docs/tunneling.md](tunneling.md)** for step-by-step instructions,
security hardening, and the named-tunnel variant.

---

## Tuning reference

| Variable | Default | Notes |
| --- | --- | --- |
| `LLM_TIMEOUT_SECONDS` | `120` | Per-request timeout |
| `LLM_MAX_CONCURRENCY` | `4` | Parallel issue-scoring calls (game plans run sequentially) |
| `LLM_JSON_MODE` | `true` | Set `false` to skip the JSON-mode attempt entirely |
| `LLM_TEMPERATURE` | `0.1` | Low temperature keeps JSON stable |
| `LLM_API_VERSION` | empty | Azure OpenAI only |
| `RETRY_MAX_ATTEMPTS` | `3` | Retries for transient LLM/GitHub failures (exponential backoff) |

## How failures are handled

| Situation | Behaviour |
| --- | --- |
| Query generation fails | Logged warning; built-in query templates are used instead |
| One issue fails scoring (after retries + repair retry) | Issue is skipped; scan continues; warning lists the count |
| **Every** issue fails scoring | Scan ends with a clear error (`LLM scoring failed for all N …`) |
| Game plan fails for a top pick | Non-fatal; the pick is returned without a plan and a warning is added |
| LLM unreachable when opening the UI | Status pill shows **LLM unreachable** with the error on hover; `/llm/status` returns details |
