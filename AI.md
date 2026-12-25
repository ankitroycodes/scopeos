# ScopeOS — AI & LLM Setup Guide (`AI.md`)

ScopeOS is completely **LLM-agnostic**. Every AI call (`query_gen`, `repo_scoring`, `issue_scoring`, `game_plan`) goes through `backend/llm_client.py` using an `AsyncOpenAI` client configured by **three variables**:

| Variable | Purpose |
| :--- | :--- |
| `LLM_BASE_URL` | Base URL of any OpenAI-compatible `/chat/completions` endpoint (always ends with `/v1` or provider equivalent) |
| `LLM_API_KEY` | Bearer token (`ollama`, `unused`, etc. for unauthenticated local servers) |
| `LLM_MODEL` | Exact model or deployment name expected by the server |

You can configure these either in the project-root `.env` file **or** directly inside the app via **Settings → Test LLM Connection → Save settings** (which writes to `.env` and hot-reloads the running backend without a restart).

## Mode 1 — Cloud API Keys (Fastest, Zero GPU Needed)

Use this mode for instant scans or when deploying the backend to Render/Railway/Fly.

| Provider | `LLM_BASE_URL` | Example `LLM_MODEL` |
| :--- | :--- | :--- |
| **Groq** | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| **Google Gemini** | `https://generativelanguage.googleapis.com/v1beta/openai/` | `gemini-2.0-flash` |
| **OpenAI** | `https://api.openai.com/v1` | `gpt-4o-mini` |
| **OpenRouter** | `https://openrouter.ai/api/v1` | `meta-llama/llama-3.3-70b-instruct` |
| **Together / Fireworks / DeepInfra** | Provider's `/v1` URL | Provider's model slug |
| **Azure OpenAI** | `https://<resource>.openai.azure.com/openai/deployments/<deployment>` | Your deployment name |

### Example `.env` (Groq)

```dotenv
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_API_KEY=gsk_your_key_here
LLM_MODEL=llama-3.3-70b-versatile
LLM_MAX_CONCURRENCY=4
LLM_JSON_MODE=true
LLM_TEMPERATURE=0.1
```

> **Azure OpenAI note:** Also set `LLM_API_VERSION=2024-10-21` so ScopeOS appends `?api-version=...` automatically.

## Mode 2 — Local LLM (Same Machine as Backend)

### Option A: Ollama

```bash
ollama pull qwen2.5:7b
ollama serve            # listens on http://localhost:11434
```

```dotenv
LLM_BASE_URL=http://localhost:11434/v1
LLM_API_KEY=ollama
LLM_MODEL=qwen2.5:7b
LLM_MAX_CONCURRENCY=2
```

### Option B: llama.cpp Server

```bash
llama-server -m ./models/qwen2.5-7b-instruct-q4_k_m.gguf --port 8080 --jinja
```

```dotenv
LLM_BASE_URL=http://localhost:8080/v1
LLM_API_KEY=unused
LLM_MODEL=qwen2.5-7b-instruct
LLM_MAX_CONCURRENCY=1
```

### Option C: Local vLLM

```bash
vllm serve Qwen/Qwen2.5-7B-Instruct --port 8000
```

```dotenv
LLM_BASE_URL=http://localhost:8000/v1
LLM_API_KEY=unused
LLM_MODEL=Qwen/Qwen2.5-7B-Instruct
LLM_MAX_CONCURRENCY=2
```

> **Docker note:** On Windows, Docker Desktop resolves `localhost` to the container itself. Use `http://host.docker.internal:11434/v1` when running the backend inside Docker against a host Ollama server.

## Mode 3 — Tunneled Remote GPU (5 Cells — Works on Both Google Colab & Kaggle)

These 5 cells auto-detect **Google Colab** or **Kaggle**, use `/tmp` for logs (safe on both platforms), print live progress with elapsed time in every cell, and keep both `vLLM` and the Cloudflare tunnel alive in **Cell 5**.

> **Before running:** Turn on a GPU accelerator (Colab: *Runtime → Change runtime type → T4 GPU*; Kaggle: *Settings → Accelerator → GPU T4 x2* or *P100*, and turn **Internet: On**).

### Cell 1 — Environment Check & Config (with Elapsed Time)

```python
import os, secrets, shutil, subprocess, time

t0 = time.time()
print("[1/5] Detecting environment and checking GPU...")

if os.path.exists("/kaggle"):
    PLATFORM = "Kaggle"
    LOG_DIR = "/tmp"
elif os.path.exists("/content"):
    PLATFORM = "Colab"
    LOG_DIR = "/tmp"
else:
    PLATFORM = "Generic Linux"
    LOG_DIR = "/tmp"

print(f"      Platform : {PLATFORM}")
print(f"      Log dir  : {LOG_DIR}")

gpu = subprocess.run(
    ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
    capture_output=True, text=True
)
if gpu.returncode == 0 and gpu.stdout.strip():
    print(f"      GPU      : {gpu.stdout.strip().splitlines()[0]}")
else:
    print("      GPU      : NOT FOUND — enable a GPU accelerator first!")

# Pick a model that fits comfortably on a 15–16 GB T4/P100:
MODEL = "Qwen/Qwen3-8B-AWQ"          # fast, 4-bit AWQ quantized
# MODEL = "Qwen/Qwen2.5-7B-Instruct" # alternative without <think> blocks

PORT = 8000
API_KEY = "sk-scopeos-" + secrets.token_hex(16)

print(f"      MODEL    : {MODEL}")
print(f"      API_KEY  : {API_KEY}")
print(f"[1/5] Done in {time.time() - t0:.1f}s")
```

### Cell 2 — Install `vLLM` & `cloudflared` (with Live Progress & Elapsed Time)

```python
import os, shutil, subprocess, sys, time

t0 = time.time()
print("[2/5] Installing vLLM (this can take 1–3 min)...")

proc = subprocess.Popen(
    [sys.executable, "-m", "pip", "install", "-q", "vllm"],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
)
while proc.poll() is None:
    print(f"\r      Installing vLLM... elapsed {time.time() - t0:.0f}s", end="", flush=True)
    time.sleep(2)
print()
if proc.returncode != 0:
    print(proc.stdout.read()[-1500:])
    raise RuntimeError("vLLM installation failed.")

cf_bin = shutil.which("cloudflared") or "/usr/local/bin/cloudflared"
if not os.path.exists(cf_bin):
    print("      Downloading cloudflared...")
    subprocess.run([
        "curl", "-fsSL", "-o", cf_bin,
        "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"
    ], check=True)
    os.chmod(cf_bin, 0o755)

CF_BIN = cf_bin
ver = subprocess.run([CF_BIN, "--version"], capture_output=True, text=True).stdout.strip()
print(f"      cloudflared: {ver}")
print(f"[2/5] Done in {time.time() - t0:.1f}s")
```

### Cell 3 — Start `vLLM` OpenAI-Compatible Server (with Live Progress & Elapsed Time)

```python
import os, subprocess, sys, time, urllib.request

t0 = time.time()
VLLM_LOG_PATH = os.path.join(LOG_DIR, "vllm.log")

cmd = [
    sys.executable, "-m", "vllm.entrypoints.openai.api_server",
    "--model", MODEL,
    "--host", "127.0.0.1",
    "--port", str(PORT),
    "--api-key", API_KEY,
    "--max-model-len", "8192",
    "--gpu-memory-utilization", "0.90",
    "--dtype", "half",
]

vllm_log = open(VLLM_LOG_PATH, "w")
vllm_proc = subprocess.Popen(cmd, stdout=vllm_log, stderr=subprocess.STDOUT)

print(f"[3/5] Starting vLLM on port {PORT} (first model download takes ~2–4 min)...")
url = f"http://127.0.0.1:{PORT}/v1/models"
req = urllib.request.Request(url, headers={"Authorization": f"Bearer {API_KEY}"})

for i in range(240):
    elapsed = time.time() - t0
    if vllm_proc.poll() is not None:
        print("\nvLLM exited early! Last log lines:")
        print(open(VLLM_LOG_PATH).read()[-2000:])
        raise RuntimeError("vLLM failed to start.")
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            if r.status == 200:
                print(f"\n[3/5] vLLM is ready in {elapsed:.1f}s!")
                break
    except Exception:
        tail = ""
        try:
            lines = open(VLLM_LOG_PATH).read().strip().splitlines()
            if lines:
                tail = lines[-1][:60]
        except Exception:
            pass
        print(f"\r      Waiting... {elapsed:.0f}s | {tail:<60}", end="", flush=True)
        time.sleep(2)
else:
    raise TimeoutError(f"Timed out waiting for vLLM. Check {VLLM_LOG_PATH}")
```

### Cell 4 — Start Cloudflare Tunnel, Smoke Test & Print `.env` (with Elapsed Time)

```python
import json, os, re, subprocess, time, urllib.request

t0 = time.time()
CF_LOG_PATH = os.path.join(LOG_DIR, "cloudflared.log")
cf_log = open(CF_LOG_PATH, "w")
cf_proc = subprocess.Popen(
    [CF_BIN, "tunnel", "--url", f"http://127.0.0.1:{PORT}"],
    stdout=cf_log, stderr=subprocess.STDOUT
)

print("[4/5] Opening Cloudflare Quick Tunnel...")
tunnel_url = None
for _ in range(45):
    elapsed = time.time() - t0
    if cf_proc.poll() is not None:
        print(open(CF_LOG_PATH).read()[-1500:])
        raise RuntimeError("cloudflared exited early.")
    text = open(CF_LOG_PATH).read()
    m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", text)
    if m:
        tunnel_url = m.group(0)
        break
    print(f"\r      Waiting for tunnel URL... {elapsed:.0f}s", end="", flush=True)
    time.sleep(1)

if not tunnel_url:
    print(open(CF_LOG_PATH).read()[-1500:])
    raise RuntimeError("Could not find Cloudflare tunnel URL.")

print(f"\n      Tunnel URL ready: {tunnel_url}")
print("      Running smoke test...")
payload = {
    "model": MODEL,
    "messages": [{"role": "user", "content": 'Reply with JSON only: {"ok": true}'}],
    "temperature": 0.1,
    "max_tokens": 64,
}
req = urllib.request.Request(
    f"{tunnel_url}/v1/chat/completions",
    data=json.dumps(payload).encode(),
    headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {API_KEY}",
    },
)
with urllib.request.urlopen(req, timeout=60) as r:
    data = json.loads(r.read().decode())
reply = data["choices"][0]["message"]["content"].strip()
print(f"      Smoke test OK: {reply[:80]}")

print("\n=== Paste this into ScopeOS Settings or .env ===")
print(f"LLM_BASE_URL={tunnel_url}/v1")
print(f"LLM_API_KEY={API_KEY}")
print(f"LLM_MODEL={MODEL}")
print("LLM_MAX_CONCURRENCY=1")
print("LLM_TIMEOUT_SECONDS=180")
print(f"[4/5] Done in {time.time() - t0:.1f}s — now run Cell 5 to keep it alive!")
```

### Cell 5 — Keep-Alive Monitor (Keeps Server & Tunnel Running + Clean Stop)

```python
import time, urllib.request

t0 = time.time()
print(f"[5/5] Keeping vLLM + Cloudflare tunnel alive on {PLATFORM}.")
print(f"      Endpoint : {tunnel_url}/v1")
print("      Press Stop / Interrupt button to shut everything down cleanly.\n")

try:
    while True:
        up = time.time() - t0
        mins, secs = divmod(int(up), 60)
        hrs, mins = divmod(mins, 60)

        vllm_ok = vllm_proc.poll() is None
        cf_ok = cf_proc.poll() is None

        # Lightweight local ping to verify API responsiveness
        ping_ms = None
        if vllm_ok:
            p0 = time.time()
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{PORT}/v1/models",
                    headers={"Authorization": f"Bearer {API_KEY}"}
                )
                with urllib.request.urlopen(req, timeout=5) as r:
                    if r.status == 200:
                        ping_ms = int((time.time() - p0) * 1000)
            except Exception:
                ping_ms = -1

        status = (
            f"\r[Uptime {hrs:02d}:{mins:02d}:{secs:02d}] "
            f"vLLM={'UP' if vllm_ok else 'DOWN'} "
            f"Tunnel={'UP' if cf_ok else 'DOWN'} "
            f"Ping={f'{ping_ms}ms' if ping_ms is not None and ping_ms >= 0 else 'ERR'}   "
        )
        print(status, end="", flush=True)

        if not vllm_ok or not cf_ok:
            print("\nOne of the background processes stopped! Check logs in", LOG_DIR)
            break

        time.sleep(15)
except KeyboardInterrupt:
    print("\n\nStopping vLLM and cloudflared...")
finally:
    for name, proc in [("cloudflared", cf_proc), ("vllm", vllm_proc)]:
        try:
            proc.terminate()
            print(f"  Stopped {name}")
        except Exception:
            pass
    print(f"[5/5] Shut down cleanly after {time.time() - t0:.1f}s.")
```

## Alternative Tunnel Options (Non-Colab/Kaggle Remote GPU)

### Option A: Cloudflare Named Tunnel (Stable URL)

```bash
cloudflared tunnel login
cloudflared tunnel create scopeos-llm
cloudflared tunnel route dns scopeos-llm llm.example.com
cloudflared tunnel run --url http://127.0.0.1:8000 scopeos-llm
```

Use `LLM_BASE_URL=https://llm.example.com/v1` with your server's `--api-key`.

### Option B: SSH Local Port Forwarding (No Public URL)

Run this on your **laptop** and keep the terminal open:

```bash
ssh -N -L 8000:127.0.0.1:8000 user@cloud-host
```

Then set in `.env`:

```dotenv
LLM_BASE_URL=http://localhost:8000/v1
LLM_API_KEY=unused
LLM_MODEL=Qwen/Qwen2.5-7B-Instruct
```

## Verifying the Connection from ScopeOS

Run the built-in preflight script from the project root:

```powershell
.venv\Scripts\python.exe scripts\check_llm.py            # table output + JSON-mode probe
.venv\Scripts\python.exe scripts\check_llm.py --json     # machine-readable
```

You can also inspect:

- **Header pill** in the UI (`http://localhost:5173`) — turns green with your model name when reachable.
- **`GET http://localhost:8000/llm/status`** — reachability, latency, model, and JSON-mode probe result.
- **Show AI I/O (N calls)** in the scan progress/results view (or `GET /scans/{id}/trace`) — shows the exact prompt sent, unmodified raw response (including `<think>...</think>` blocks), latency, and token usage for every LLM call.

## Tuning & Reliability Reference

| Variable | Default | Notes |
| :--- | :--- | :--- |
| `LLM_TIMEOUT_SECONDS` | `120` | Raise to `180` for slower Colab/Kaggle/local GPUs |
| `LLM_MAX_CONCURRENCY` | `4` | Set to `1` or `2` for a single GPU (game plans always run sequentially) |
| `LLM_JSON_MODE` | `true` | Tries `response_format={"type":"json_object"}` and automatically falls back to prompt-only JSON if rejected |
| `LLM_TEMPERATURE` | `0.1` | Low temperature keeps JSON output stable |
| `RETRY_MAX_ATTEMPTS` | `3` | Exponential backoff retries for transient LLM/GitHub errors |

### Built-in Guardrails

- **One item per call:** Each repo and issue is scored individually so smaller 7B–8B models stay accurate.
- **Think-block safe:** `<think>...</think>` blocks are stripped before JSON parsing while kept intact in the **AI I/O** trace viewer.
- **Repair retry:** Invalid JSON triggers one repair retry that feeds the Pydantic validation error back to the model.
- **Graceful fallbacks:** Failed query generation falls back to built-in templates; failed repo scoring uses deterministic signals; failed single-issue scoring is skipped with a warning.