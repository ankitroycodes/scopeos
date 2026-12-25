#!/usr/bin/env python3
"""ScopeOS one-command launcher (standard library only).

Starts the FastAPI backend (uvicorn --reload on port 8000) and the Vite
frontend (``npm run dev`` in ``frontend/`` on port 5173), waits until both are
responding, opens the app in the default browser, and tears both process trees
down cleanly on Ctrl+C.

Usage::

    python run.py
    .venv\\Scripts\\python.exe run.py
"""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
VENV_DIR = PROJECT_ROOT / ".venv"

BACKEND_PORT = 8000
BACKEND_URL = f"http://127.0.0.1:{BACKEND_PORT}"
BACKEND_HEALTH_URL = f"{BACKEND_URL}/health"
BACKEND_DOCS_URL = f"{BACKEND_URL}/docs"
FRONTEND_URL = "http://localhost:5173"

STARTUP_TIMEOUT_SECONDS = 90.0
POLL_INTERVAL_SECONDS = 0.5
PROBE_TIMEOUT_SECONDS = 1.0
SHUTDOWN_WAIT_SECONDS = 8.0

# Talk to localhost directly instead of through a system/env HTTP proxy.
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class LaunchError(RuntimeError):
    """A startup problem that should be reported without a traceback."""


def log(message: str = "") -> None:
    """Print a launcher status line (always flushed so output stays ordered)."""
    if message:
        print(f"[scopeos] {message}", flush=True)
    else:
        print(flush=True)


def log_error(message: str) -> None:
    lines = str(message).splitlines() or [""]
    log(f"ERROR: {lines[0]}")
    for line in lines[1:]:
        log(f"       {line}")


# ---------------------------------------------------------------------------
# Environment discovery
# ---------------------------------------------------------------------------


def pick_python() -> str:
    """Prefer the project's virtualenv interpreter, falling back to this one."""
    if os.name == "nt":
        candidates = [VENV_DIR / "Scripts" / "python.exe"]
    else:
        candidates = [VENV_DIR / "bin" / "python", VENV_DIR / "bin" / "python3"]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def find_npm() -> str | None:
    """Locate npm, preferring npm.cmd on Windows so it runs without a shell."""
    names = ("npm.cmd", "npm") if os.name == "nt" else ("npm",)
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def npm_command(npm: str, *args: str) -> list[str]:
    """Build an npm invocation that works on Windows, where npm is a ``.cmd`` shim."""
    if os.name == "nt":
        return ["cmd.exe", "/c", npm, *args]
    return [npm, *args]


def check_port_free(port: int) -> None:
    """Fail fast with a clear message when a port is already taken."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise LaunchError(
                f"Port {port} is already in use, so ScopeOS cannot start. "
                "Close the program using it (often a previous ScopeOS run still open) and try again. "
                f"Details: {exc}"
            ) from exc


def pause_before_exit(exit_code: int) -> None:
    """Keep the console open after a failure so the message can be read (double-click launches)."""
    if exit_code == 0 or not sys.stdin or not sys.stdin.isatty():
        return
    try:
        input("\nPress Enter to close this window...")
    except (EOFError, KeyboardInterrupt):
        pass


# ---------------------------------------------------------------------------
# Process helpers
# ---------------------------------------------------------------------------


def start_process(command: list[str], cwd: Path, label: str) -> subprocess.Popen:
    """Start a child in its own process group/session so its whole tree can be ended."""
    kwargs: dict[str, object] = {"cwd": str(cwd)}
    if os.name == "nt":
        # New process group: children ignore the parent's Ctrl+C, and our
        # cleanup uses `taskkill /F /T /PID` to kill the entire tree.
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        # New session: the child leads its own process group, so os.killpg()
        # reaches npm/node and uvicorn's reloader children too.
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen(command, **kwargs)  # type: ignore[arg-type]
    except OSError as exc:
        raise LaunchError(f"Could not start {label} ({' '.join(command)}): {exc}") from exc


def _kill_windows_tree(proc: subprocess.Popen, label: str) -> None:
    """Kill ``proc`` and all of its descendants via taskkill."""
    try:
        result = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )
        if result.returncode not in (0, 128):
            log(f"Warning: taskkill exited with code {result.returncode} for {label} (PID {proc.pid}).")
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"Warning: taskkill failed for {label} (PID {proc.pid}): {exc}")
        try:
            proc.kill()
        except OSError:
            pass


def _stop_process(proc: subprocess.Popen | None, label: str) -> None:
    if proc is None:
        return
    if proc.poll() is not None:
        log(f"{label} already stopped.")
        return

    if os.name == "nt":
        _kill_windows_tree(proc, label)
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except OSError:
                pass

    try:
        proc.wait(timeout=SHUTDOWN_WAIT_SECONDS)
        log(f"{label} stopped.")
        return
    except subprocess.TimeoutExpired:
        pass

    # Last resort: force-kill the group/process if the graceful path failed.
    if os.name != "nt":
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
    else:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
        log(f"{label} stopped.")
    except subprocess.TimeoutExpired:
        log(f"Warning: {label} (PID {proc.pid}) did not exit.")


def stop_all(backend: subprocess.Popen | None, frontend: subprocess.Popen | None) -> bool:
    """Stop the frontend and backend process trees. Returns True if any existed."""
    stopped_any = False
    for proc, label in ((frontend, "Frontend"), (backend, "Backend")):
        if proc is None:
            continue
        stopped_any = True
        # Don't let an impatient second Ctrl+C interrupt cleanup halfway through.
        while True:
            try:
                _stop_process(proc, label)
                break
            except KeyboardInterrupt:
                continue
    return stopped_any


# ---------------------------------------------------------------------------
# Readiness & browser
# ---------------------------------------------------------------------------


def probe_url(url: str) -> tuple[bool, str | None]:
    """Return ``(is_ready, error)`` for one HTTP GET."""
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "scopeos-launcher"})
        with _LOCAL_OPENER.open(request, timeout=PROBE_TIMEOUT_SECONDS) as response:
            status = getattr(response, "status", None) or response.getcode()
            if 200 <= status < 400:
                return True, None
            return False, f"HTTP {status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return False, str(reason)
    except Exception as exc:  # noqa: BLE001 - a probe must never crash the launcher
        return False, str(exc)


def wait_for_servers(backend: subprocess.Popen, frontend: subprocess.Popen) -> None:
    """Poll both servers until both respond, a child dies, or we time out."""
    log(f"Waiting for backend  {BACKEND_HEALTH_URL} ...")
    log(f"Waiting for frontend {FRONTEND_URL} ...")
    started = time.monotonic()

    backend_ready = False
    frontend_ready = False
    backend_error: str | None = "no response yet"
    frontend_error: str | None = "no response yet"

    while True:
        if not backend_ready:
            backend_ready, backend_error = probe_url(BACKEND_HEALTH_URL)
            if backend_ready:
                log(
                    f"Backend ready:  {BACKEND_URL}  "
                    f"(health: {BACKEND_HEALTH_URL}, docs: {BACKEND_DOCS_URL})"
                )
        if not frontend_ready:
            frontend_ready, frontend_error = probe_url(FRONTEND_URL)
            if frontend_ready:
                log(f"Frontend ready: {FRONTEND_URL}")

        if backend_ready and frontend_ready:
            return

        for label, proc, ready in (
            ("Backend", backend, backend_ready),
            ("Frontend", frontend, frontend_ready),
        ):
            code = proc.poll()
            if code is not None:
                where = "during startup" if not ready else "while waiting for the other server"
                raise LaunchError(
                    f"{label} process exited {where} (exit code {code}). "
                    "See the process output above for the cause."
                )

        elapsed = time.monotonic() - started
        if elapsed >= STARTUP_TIMEOUT_SECONDS:
            problems: list[str] = []
            if not backend_ready:
                problems.append(f"Backend  {BACKEND_HEALTH_URL} did not respond ({backend_error}).")
            if not frontend_ready:
                problems.append(f"Frontend {FRONTEND_URL} did not respond ({frontend_error}).")
            raise LaunchError(
                f"Startup timed out after {STARTUP_TIMEOUT_SECONDS:.0f}s.\n" + "\n".join(problems)
            )

        time.sleep(POLL_INTERVAL_SECONDS)


def open_browser() -> None:
    try:
        opened = webbrowser.open(FRONTEND_URL)
    except Exception as exc:  # noqa: BLE001 - e.g. no display/browser available
        log(f"Could not open a browser automatically: {exc}")
        log(f"Open {FRONTEND_URL} manually.")
        return
    if opened:
        log(f"Opened {FRONTEND_URL} in your default browser.")
    else:
        log(f"No browser was opened automatically - visit {FRONTEND_URL} manually.")


def watch_servers(backend: subprocess.Popen, frontend: subprocess.Popen) -> int:
    """Block until Ctrl+C or until one of the servers exits unexpectedly."""
    log("Both servers are running. Press Ctrl+C to stop them.")
    while True:
        backend_code = backend.poll()
        if backend_code is not None:
            log_error(f"Backend process stopped unexpectedly (exit code {backend_code}). Shutting down...")
            return 1
        frontend_code = frontend.poll()
        if frontend_code is not None:
            log_error(f"Frontend process stopped unexpectedly (exit code {frontend_code}). Shutting down...")
            return 1
        time.sleep(POLL_INTERVAL_SECONDS)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def check_backend_dependencies(python_exe: str) -> None:
    """Fail before starting anything when the backend's Python packages are missing."""
    probe = "import fastapi, uvicorn, httpx, openai, pydantic, pydantic_settings, dotenv"
    try:
        result = subprocess.run([python_exe, "-c", probe], capture_output=True, text=True, check=False)
    except OSError as exc:
        raise LaunchError(f"Could not run Python ({python_exe}): {exc}") from exc
    if result.returncode != 0:
        missing = (result.stderr.strip().splitlines() or ["unknown import error"])[-1]
        raise LaunchError(
            f"The backend's Python packages are not installed for {python_exe}\n"
            f"({missing})\n"
            "Install them once with:\n"
            f'    "{python_exe}" -m pip install -r backend/requirements.txt\n'
            "Then run the launcher again."
        )


def ensure_frontend_dependencies(npm: str) -> None:
    """Run ``npm install`` in frontend/ when node_modules is missing."""
    if (FRONTEND_DIR / "node_modules").is_dir():
        return
    log("frontend/node_modules is missing - running `npm install` first...")
    try:
        result = subprocess.run(npm_command(npm, "install"), cwd=str(FRONTEND_DIR), check=False)
    except OSError as exc:
        raise LaunchError(f"Could not run `npm install`: {exc}") from exc
    if result.returncode != 0:
        raise LaunchError(
            f"`npm install` failed with exit code {result.returncode}. "
            "Fix the error above and try again."
        )
    log("Frontend dependencies installed.")


def _interrupt_on_terminate(signum: int, frame: object) -> None:
    """Treat SIGTERM/SIGHUP (terminal closed, `kill`) like Ctrl+C so children are always stopped."""
    raise KeyboardInterrupt


def install_shutdown_handlers() -> None:
    for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _interrupt_on_terminate)
            except (ValueError, OSError):
                pass


def main() -> int:
    install_shutdown_handlers()
    log("ScopeOS launcher")
    python_exe = pick_python()
    log(f"Project root: {PROJECT_ROOT}")
    log(f"Python:       {python_exe} ({sys.version.split()[0]} on this launcher)")

    if not FRONTEND_DIR.is_dir():
        log_error(f"Frontend directory not found: {FRONTEND_DIR}")
        return 1

    npm = find_npm()
    if npm is None:
        log_error("npm was not found on PATH. Install Node.js 20+ (which includes npm) and reopen your terminal.")
        return 1
    log(f"npm:          {npm}")

    try:
        check_backend_dependencies(python_exe)
        check_port_free(BACKEND_PORT)
        check_port_free(5173)
    except LaunchError as exc:
        log_error(str(exc))
        return 1

    backend_cmd = [python_exe, "-m", "uvicorn", "backend.main:app", "--reload", "--port", str(BACKEND_PORT)]
    frontend_cmd = npm_command(npm, "run", "dev")

    backend: subprocess.Popen | None = None
    frontend: subprocess.Popen | None = None
    exit_code = 0
    try:
        ensure_frontend_dependencies(npm)

        log(f"Backend:   {BACKEND_URL}  (health: {BACKEND_HEALTH_URL}, docs: {BACKEND_DOCS_URL})")
        log(f"Frontend:  {FRONTEND_URL}")
        backend = start_process(backend_cmd, PROJECT_ROOT, "Backend")
        log(f"Started backend process (PID {backend.pid}).")
        frontend = start_process(frontend_cmd, FRONTEND_DIR, "Frontend")
        log(f"Started frontend process (PID {frontend.pid}).")

        wait_for_servers(backend, frontend)
        open_browser()
        exit_code = watch_servers(backend, frontend)
    except KeyboardInterrupt:
        log("")
        log("Ctrl+C received - stopping servers...")
        exit_code = 0
    except LaunchError as exc:
        log_error(str(exc))
        exit_code = 1
    except Exception as exc:  # noqa: BLE001 - report cleanly instead of a traceback
        log_error(f"Unexpected error: {exc}")
        exit_code = 1
    finally:
        if stop_all(backend, frontend):
            log("Shutdown complete.")
    return exit_code


if __name__ == "__main__":
    try:
        code = main()
    except KeyboardInterrupt:
        code = 130
    pause_before_exit(code)
    sys.exit(code)
