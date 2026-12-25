# Tunneling a cloud-hosted model to your terminal

You have a model server running on a remote GPU machine (for example
`vLLM serve Qwen/Qwen2.5-7B-Instruct --host 0.0.0.0 --port 8000`, `ollama serve`
on `:11434`, or `llama-server` on `:8080`). You want ScopeOS on your laptop to
call it as if it were local.

Two options:

| | Cloudflare Tunnel | SSH port forwarding |
| --- | --- | --- |
| Public HTTPS URL | Yes (`https://…trycloudflare.com` or your hostname) | No — loopback only |
| Works from behind restrictive networks | Yes | Needs outbound SSH (port 22 or 443) |
| Works when backend is deployed in the cloud | Yes (set `LLM_BASE_URL` to the tunnel URL) | Only if the backend can SSH to the host |
| Extra software on GPU host | `cloudflared` | `sshd` (usually present) |
| Auth | **You must add a bearer token to the model server** | SSH login itself |

---

## Option A — Cloudflare Tunnel (`cloudflared`)

### A1. Quick tunnel (no Cloudflare account, 2 minutes)

On the **GPU host**:

```bash
# Install cloudflared (Linux example)
curl -L -o cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
chmod +x cloudflared && sudo mv cloudflared /usr/local/bin/

# Expose the inference server
cloudflared tunnel --url http://localhost:8000
```

`cloudflared` prints a URL such as
`https://random-words-1234.trycloudflare.com`. Everything under that hostname
is forwarded to port 8000. Quick-tunnel URLs are ephemeral: they change every
time you restart `cloudflared`.

On your **laptop** (`.env`):

```dotenv
LLM_BASE_URL=https://random-words-1234.trycloudflare.com/v1
LLM_API_KEY=<the bearer token you configured on the model server>
LLM_MODEL=Qwen/Qwen2.5-7B-Instruct
```

Verify:

```powershell
.venv\Scripts\python.exe scripts\check_llm.py
```

> **Security warning — do this before sharing the URL.** A quick tunnel puts
> your inference server on the public internet. Do **not** leave an
> unauthenticated vLLM/llama.cpp/Ollama endpoint behind it: anyone with the URL
> can run prompts on your GPU (and Ollama/llama.cpp servers have no auth by
> default). Protect it with one of:
>
> - **vLLM:** `vllm serve <model> --api-key "$(openssl rand -hex 24)"` —
>   vLLM then requires `Authorization: Bearer <key>`. Put the same key in
>   `LLM_API_KEY`.
> - **llama.cpp:** `llama-server -m model.gguf --api-key <key> --port 8000`.
> - **Ollama:** put it behind a small reverse proxy that checks
>   `Authorization`, or prefer Option B (SSH) instead.
>
> Treat the tunnel URL like a password: anyone who has it reaches your GPU
> until you stop `cloudflared`.

### A2. Named tunnel with your own domain (stable URL)

Requires a Cloudflare account and a domain on Cloudflare DNS.

```bash
cloudflared tunnel login
cloudflared tunnel create scopeos-llm
cloudflared tunnel route dns scopeos-llm llm.example.com
cloudflared tunnel run --url http://localhost:8000 scopeos-llm
```

Then use `LLM_BASE_URL=https://llm.example.com/v1`. With a named tunnel you can
also put **Cloudflare Access** in front of `llm.example.com` — note that Access
uses browser/cookie or service-token headers, while ScopeOS sends a plain
`Authorization: Bearer` header, so either use the model server's own API key or
a service token that passes through as a bearer header. For most hobby setups
the server-side `--api-key` is simpler.

Run `cloudflared` under `systemd` (or `tmux`) so the tunnel survives logout,
and point it at `127.0.0.1:<port>` so the GPU port itself is never exposed on
the VM's public interface.

### A3. Alternative: ngrok

The same idea works with `ngrok http 8000`; use the generated
`https://<id>.ngrok-free.app/v1` as `LLM_BASE_URL`. Keep the provider's auth in
place.

---

## Option B — SSH local port forwarding (no public exposure)

On your **laptop**:

```bash
ssh -N -L 8000:127.0.0.1:8000 user@cloud-host
```

Keep that terminal open (or use `autossh` / your SSH config). The remote port
8000 is now reachable only on your laptop's `localhost:8000`.

```dotenv
LLM_BASE_URL=http://localhost:8000/v1
LLM_API_KEY=unused
LLM_MODEL=Qwen/Qwen2.5-7B-Instruct
```

This is the safest option while developing: nothing is exposed to the internet,
and closing the SSH session cuts access immediately. It does not work for a
backend deployed on Render/Vercel unless that host also runs SSH (usually not
allowed) — in that case use the tunnel with an API key.

### Keep-alive tips

```sshconfig
Host gpu
    HostName 203.0.113.10
    User ubuntu
    ServerAliveInterval 30
    ServerAliveCountMax 3
    LocalForward 8000 127.0.0.1:8000
```

Then simply `ssh -N gpu`.

---

## Quick checklist

1. Model server listens on the GPU box and responds locally:
   `curl http://localhost:8000/v1/models` (add `-H "Authorization: Bearer <key>"` if you set an API key).
2. Tunnel or SSH forward is up.
3. From your laptop:
   `curl https://<tunnel>/v1/models` (or `http://localhost:8000/v1/models`) returns the model list.
4. `.env` has the matching `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`.
5. `.venv\Scripts\python.exe scripts\check_llm.py` prints `Reachable: yes` and
   JSON mode status.
6. For the frontend, the header pill shows the model name in green; run a scan.
