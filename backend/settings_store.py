"""In-app settings: validation, secret masking, and safe ``.env`` persistence.

The Settings tab talks to ``GET/POST /api/settings``.  Secrets are never sent
back to a client — only ``is_set`` and the last 4 characters.  When values are
saved they are applied to the running process immediately (new HTTP clients are
built from the updated :class:`Settings`) and written atomically to the local
``.env`` file so they survive a restart, while comments and unrelated lines in
that file are preserved.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import Settings
from .schemas import LLMTestRequest, SecretState, SettingsUpdate, SettingsView

logger = logging.getLogger(__name__)

# Canonical env-file key -> accepted existing names in priority order.
ENV_ALIASES: dict[str, tuple[str, ...]] = {
    "SUPABASE_SERVICE_ROLE_KEY": ("SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SERVICE_KEY"),
}

_ENV_LINE_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<export>export[ \t]+)?(?P<key>[A-Za-z_][A-Za-z0-9_]*)[ \t]*=(?P<value>.*)$"
)
_SAFE_ENV_VALUE_RE = re.compile(r"^[A-Za-z0-9_./:@+\-]*$")


class SettingsValidationError(ValueError):
    """User-facing validation problem (returned as HTTP 400)."""


class SettingsPersistenceError(RuntimeError):
    """The ``.env`` file could not be read or written (returned as HTTP 500)."""


# ---------------------------------------------------------------------------
# Masking & view
# ---------------------------------------------------------------------------


def mask_secret(value: str) -> SecretState:
    """Return only whether ``value`` is set and its last 4 characters."""
    if not value:
        return SecretState(is_set=False, last4=None)
    # Very short secrets would be revealed almost entirely by their last 4 chars.
    last4 = value[-4:] if len(value) >= 8 else None
    return SecretState(is_set=True, last4=last4)


_HOSTED_ENV_MARKERS = ("RENDER", "FLY_APP_NAME", "DYNO", "K_SERVICE", "RAILWAY_ENVIRONMENT", "VERCEL")


def settings_persistence_mode(settings: Settings) -> str:
    """How saved settings survive: ``local_file``, ``hosted``, or ``unwritable``.

    ``hosted`` platforms (Render, Fly, Heroku, Cloud Run, Railway, Vercel) run the
    backend from an ephemeral filesystem and manage env vars in their dashboard, so
    a ``.env`` write lasts only until the next deploy or restart.
    """
    if any(os.environ.get(marker) for marker in _HOSTED_ENV_MARKERS):
        return "hosted"
    env_path = Path(settings.settings_file)
    if env_path.exists():
        writable = os.access(env_path, os.W_OK)
    else:
        writable = os.access(env_path.parent, os.W_OK)
    return "local_file" if writable else "unwritable"


def build_settings_view(settings: Settings) -> SettingsView:
    return SettingsView(
        persistence=settings_persistence_mode(settings),
        github_token=mask_secret(settings.github_token),
        llm_base_url=settings.llm_base_url,
        llm_api_key=mask_secret(settings.llm_api_key),
        llm_model=settings.llm_model,
        tavily_api_key=mask_secret(settings.tavily_api_key),
        supabase_url=settings.supabase_url,
        supabase_service_role_key=mask_secret(settings.supabase_service_key),
        github_configured=settings.github_configured,
        supabase_configured=settings.supabase_configured,
        web_search_configured=bool(settings.tavily_api_key),
        env_file=str(settings.settings_file),
    )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _validate_secret(name: str, raw: str) -> str:
    """Secrets may be empty (clear) but must be a single token without spaces."""
    value = raw.strip()
    if any(ch.isspace() for ch in value) or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise SettingsValidationError(f"{name} must not contain spaces or control characters.")
    if len(value) > 8192:
        raise SettingsValidationError(f"{name} is unexpectedly long (max 8192 characters).")
    return value


def _validate_model(raw: str) -> str:
    value = raw.strip()
    if not value:
        raise SettingsValidationError("LLM_MODEL is required (for example qwen2.5:7b or llama-3.3-70b-versatile).")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise SettingsValidationError("LLM_MODEL must be a single line without control characters.")
    if len(value) > 200:
        raise SettingsValidationError("LLM_MODEL is too long (max 200 characters).")
    return value


def _validate_url(name: str, raw: str, *, allow_empty: bool) -> str:
    value = raw.strip()
    if not value:
        if allow_empty:
            return ""
        raise SettingsValidationError(f"{name} is required (for example http://localhost:11434/v1).")
    if any(ch.isspace() for ch in value) or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise SettingsValidationError(f"{name} must not contain spaces or control characters.")
    if len(value) > 2048:
        raise SettingsValidationError(f"{name} is too long (max 2048 characters).")
    try:
        parts = urlsplit(value)
        # Accessing .port validates numeric ports (raises ValueError otherwise).
        _ = parts.port
    except ValueError as exc:
        raise SettingsValidationError(f"{name} is not a valid URL: {exc}") from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc or not parts.hostname:
        raise SettingsValidationError(
            f"{name} must be a full http(s) URL, e.g. http://localhost:11434/v1 or https://api.groq.com/openai/v1."
        )
    return value.rstrip("/")


# ---------------------------------------------------------------------------
# Prepare runtime settings
# ---------------------------------------------------------------------------


def prepare_settings_update(current: Settings, update: SettingsUpdate) -> tuple[Settings, dict[str, str]]:
    """Validate ``update`` against ``current``.

    Returns ``(new_settings, env_values)`` where ``env_values`` maps canonical
    env-file keys to the values that must be persisted.  Raises
    :class:`SettingsValidationError` without side effects when invalid.
    """
    updates: dict[str, Any] = {}
    env_values: dict[str, str] = {}

    if update.github_token is not None:
        value = _validate_secret("GITHUB_TOKEN", update.github_token)
        updates["github_token"] = value
        env_values["GITHUB_TOKEN"] = value

    if update.llm_base_url is not None:
        value = _validate_url("LLM_BASE_URL", update.llm_base_url, allow_empty=False)
        updates["llm_base_url"] = value
        env_values["LLM_BASE_URL"] = value

    if update.llm_api_key is not None:
        value = _validate_secret("LLM_API_KEY", update.llm_api_key)
        updates["llm_api_key"] = value
        env_values["LLM_API_KEY"] = value

    if update.llm_model is not None:
        value = _validate_model(update.llm_model)
        updates["llm_model"] = value
        env_values["LLM_MODEL"] = value

    if update.tavily_api_key is not None:
        value = _validate_secret("TAVILY_API_KEY", update.tavily_api_key)
        updates["tavily_api_key"] = value
        env_values["TAVILY_API_KEY"] = value

    if update.supabase_url is not None:
        value = _validate_url("SUPABASE_URL", update.supabase_url, allow_empty=True)
        updates["supabase_url"] = value
        env_values["SUPABASE_URL"] = value

    if update.supabase_service_role_key is not None:
        value = _validate_secret("SUPABASE_SERVICE_ROLE_KEY", update.supabase_service_role_key)
        updates["supabase_service_key"] = value
        env_values["SUPABASE_SERVICE_ROLE_KEY"] = value

    if not env_values:
        return current, {}
    return current.model_copy(update=updates), env_values


def prepare_llm_test_settings(current: Settings, request: LLMTestRequest) -> Settings:
    """Merge draft LLM values over the saved settings for a connectivity probe."""
    updates: dict[str, Any] = {}
    if request.llm_base_url is not None:
        updates["llm_base_url"] = _validate_url("LLM_BASE_URL", request.llm_base_url, allow_empty=False)
    if request.llm_model is not None:
        updates["llm_model"] = _validate_model(request.llm_model)
    if request.llm_api_key is not None:
        updates["llm_api_key"] = _validate_secret("LLM_API_KEY", request.llm_api_key)
    if not updates:
        return current
    return current.model_copy(update=updates)


# ---------------------------------------------------------------------------
# Safe .env persistence
# ---------------------------------------------------------------------------


def _format_env_value(value: str) -> str:
    """Format a value so python-dotenv round-trips it exactly."""
    if _SAFE_ENV_VALUE_RE.fullmatch(value):
        return value
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    return f'"{escaped}"'


def _render_env_file(original: str, values: dict[str, str]) -> str:
    newline = "\r\n" if "\r\n" in original else "\n"
    lines = original.splitlines()

    # Map accepted env-file names (upper-case) to the canonical update key.
    name_to_canonical: dict[str, str] = {}
    for canonical in values:
        for alias in ENV_ALIASES.get(canonical, (canonical,)):
            name_to_canonical[alias.upper()] = canonical

    written: set[str] = set()
    rendered: list[str] = []
    for line in lines:
        match = _ENV_LINE_RE.match(line)
        canonical = name_to_canonical.get(match.group("key").upper()) if match else None
        if match is None or canonical is None:
            rendered.append(line)
            continue
        if canonical in written:
            # Drop duplicate assignments so the new value is unambiguous.
            continue
        indent = match.group("indent") or ""
        export = match.group("export") or ""
        rendered.append(f"{indent}{export}{match.group('key')}={_format_env_value(values[canonical])}")
        written.add(canonical)

    for canonical, value in values.items():
        if canonical not in written:
            rendered.append(f"{canonical}={_format_env_value(value)}")

    if not rendered:
        return ""
    return newline.join(rendered) + newline


def persist_env_values(path: str | Path, values: dict[str, str]) -> None:
    """Atomically update ``values`` in the env file at ``path``.

    Comments, blank lines, and unrelated variables are preserved.  The write
    goes to a temp file in the same directory and is swapped in with
    ``os.replace`` so a crash or disk error can never leave a half-written file.
    """
    target = Path(path)
    try:
        original = target.read_text(encoding="utf-8") if target.exists() else ""
    except OSError as exc:
        raise SettingsPersistenceError(f"Cannot read {target}: {exc}") from exc

    content = _render_env_file(original, values)

    tmp_path: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:  # pragma: no cover - not supported on all platforms
            pass
        os.replace(tmp_path, target)
        tmp_path = None
    except OSError as exc:
        raise SettingsPersistenceError(f"Cannot write {target}: {exc}") from exc
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:  # pragma: no cover - best effort cleanup
                pass
    logger.info("Persisted %d setting(s) to %s", len(values), target)
