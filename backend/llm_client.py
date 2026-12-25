"""OpenAI-compatible LLM wrapper.

Works unchanged against direct cloud APIs (Groq, Gemini, OpenAI, ...), local
runtimes (Ollama, llama.cpp, vLLM), or a Cloudflare-tunneled cloud endpoint —
only ``LLM_BASE_URL`` / ``LLM_API_KEY`` / ``LLM_MODEL`` change.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
import re
import time
from contextlib import contextmanager
from typing import Any, Awaitable, Callable, Iterator

from openai import AsyncOpenAI
from pydantic import BaseModel, ValidationError

from .config import Settings
from .prompts import (
    INSPECTOR_MAX_PROMPT_CHARS,
    build_game_plan_messages,
    build_inspector_messages,
    build_query_messages,
    build_repo_score_messages,
    build_triage_messages,
    describe_validation_error,
    extract_json_object,
    fallback_query_plan,
    game_plan_schema_hint,
    inspector_schema_hint,
    repo_score_schema_hint,
    strip_think_blocks,
    triage_schema_hint,
)
from .query_utils import normalize_issue_query
from .schemas import (
    GamePlan,
    InspectorAIResult,
    InspectorOpportunity,
    IssueCandidate,
    LLMStatus,
    LLMTrace,
    Profile,
    QueryPlan,
    RepoMeta,
    RepoScore,
    RepoSignals,
    TriageResult,
)

logger = logging.getLogger(__name__)

TraceListener = Callable[[LLMTrace], Awaitable[None] | None]
_trace_listener: contextvars.ContextVar[TraceListener | None] = contextvars.ContextVar(
    "scopeos_llm_trace_listener", default=None
)


@contextmanager
def capture_llm_traces(listener: TraceListener) -> Iterator[None]:
    """Route LLM traces from the current async context to ``listener``.

    The current task and tasks it spawns via ``asyncio.gather``/``create_task``
    inherit the context variable, so the pipeline can emit trace events live
    without threading callbacks through every micro-agent.
    """
    token = _trace_listener.set(listener)
    try:
        yield
    finally:
        _trace_listener.reset(token)


async def _publish_trace(trace: LLMTrace, listener: TraceListener) -> None:
    try:
        outcome = listener(trace)
        if inspect.isawaitable(outcome):
            await outcome
    except Exception:  # noqa: BLE001 - observability must never break a scan
        logger.warning("LLM trace listener failed", exc_info=True)


def _extract_usage(resp: Any) -> dict[str, int | None]:
    usage = getattr(resp, "usage", None)
    if usage is None:
        return {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}

    def pick(*names: str) -> int | None:
        for name in names:
            value = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return None

    prompt = pick("prompt_tokens", "input_tokens")
    completion = pick("completion_tokens", "output_tokens")
    total = pick("total_tokens")
    if total is None and (prompt is not None or completion is not None):
        total = (prompt or 0) + (completion or 0)
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}

_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}
_FORBIDDEN_QUERY_QUALIFIERS = re.compile(r"\b(?:repo|user|org):\S+", re.IGNORECASE)
_FORBIDDEN_REPO_QUALIFIERS = re.compile(
    r"\b(?:repo|user|org|stars|pushed|archived|fork|is):\S+", re.IGNORECASE
)


class LLMError(RuntimeError):
    """Raised when the model endpoint cannot be reached or keeps failing."""


class LLMValidationError(LLMError):
    """Raised when the model's structured output is still invalid after a repair retry."""


class LLMOutputTruncatedError(LLMError):
    """Raised when the model stopped because it hit the output token limit."""


def is_truncated_output_error(exc: BaseException | None) -> bool:
    """True when a model reply was explicitly cut off by ``max_tokens``."""
    if exc is None:
        return False
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, LLMOutputTruncatedError):
            return True
        message = str(current).lower()
        if "finish_reason=length" in message or "finish_reason: length" in message:
            return True
        if "finish_reason" in message and "length" in message and "truncat" in message:
            return True
        if "output was truncated" in message or "response was truncated" in message:
            return True
        current = current.__cause__ or current.__context__
    return False


# Qwen3 chat templates can spend thousands of completion tokens on hidden
# reasoning unless thinking is disabled explicitly for the request.
def _should_disable_thinking(model: str) -> bool:
    lowered = (model or "").lower()
    return "qwen" in lowered or "qwq" in lowered


INSPECTOR_MAX_OUTPUT_TOKENS = 3000
INSPECTOR_CONTEXT_WINDOW_TOKENS = 8192
_INSPECTOR_CONTEXT_HEADROOM = 128


def _inspector_max_tokens(messages: list[dict[str, Any]]) -> int:
    """Pick a generous but context-safe output cap for the inspector prompt.

    Normal prompts get 3,000 tokens so issue analyses + opportunities do not
    truncate mid-JSON; near-full 8,192-context prompts reserve fewer tokens so
    the request still fits the model window.
    """
    prompt_chars = sum(
        len(str(message.get("content") or ""))
        for message in messages
        if isinstance(message, dict)
    )
    # Conservative chars-per-token estimate (code/prose mix ~4 chars/token).
    estimated_prompt_tokens = (prompt_chars + 3) // 4 + 1
    available = (
        INSPECTOR_CONTEXT_WINDOW_TOKENS
        - estimated_prompt_tokens
        - _INSPECTOR_CONTEXT_HEADROOM
    )
    return max(512, min(INSPECTOR_MAX_OUTPUT_TOKENS, available))


_OFFLINE_EXCEPTION_NAMES = frozenset(
    {
        "APIConnectionError",
        "APITimeoutError",
        "ConnectError",
        "ConnectTimeout",
        "ConnectionError",
        "ConnectionResetError",
        "ConnectionRefusedError",
        "NetworkError",
        "PoolTimeout",
        "ReadTimeout",
        "RemoteProtocolError",
        "TimeoutError",
        "TimeoutException",
        "WriteTimeout",
    }
)
_OFFLINE_MESSAGE_FRAGMENTS = (
    "apiconnectionerror",
    "apitimeouterror",
    "connecterror",
    "connection refused",
    "connection error",
    "connection reset",
    "connection aborted",
    "connect call failed",
    "server disconnected",
    "all connection attempts failed",
    "timed out",
    "timeout while",
    "request timeout",
    "read timeout",
    "connect timeout",
    "network is unreachable",
    "name or service not known",
    "temporary failure in name resolution",
    "getaddrinfo failed",
    "no route to host",
    "endpoint unreachable",
    "ai endpoint offline",
)


def is_offline_error(exc: BaseException | None) -> bool:
    """True when ``exc`` means the LLM endpoint is unreachable or timed out.

    Validation / malformed-JSON errors are deliberately not treated as offline:
    those endpoints responded, so other stages can still try the model.
    """
    if exc is None:
        return False
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if not isinstance(current, LLMValidationError):
            if isinstance(current, (TimeoutError, ConnectionError)):
                return True
            if type(current).__name__ in _OFFLINE_EXCEPTION_NAMES:
                return True
            message = str(current).lower()
            if message and any(fragment in message for fragment in _OFFLINE_MESSAGE_FRAGMENTS):
                return True
        current = current.__cause__ or current.__context__
    return False


def _status_code(exc: Exception) -> int | None:
    code = getattr(exc, "status_code", None)
    return code if isinstance(code, int) else None


_CONTEXT_LIMIT_FRAGMENTS = (
    "maximum context length",
    "context_length_exceeded",
    "context length",
    "context window",
    "too many tokens",
    "reduce the length",
    "prompt is too long",
    "input is too long",
    "max_model_len",
    "max model len",
)
_CONTEXT_LIMIT_HINTS = ("context", "token", "too long", "max_model_len", "input length", "maximum length")


def is_context_length_error(exc: BaseException | None) -> bool:
    """True when the endpoint rejected a prompt for exceeding its context size."""
    if exc is None:
        return False
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        message = str(current).lower()
        if any(fragment in message for fragment in _CONTEXT_LIMIT_FRAGMENTS):
            return True
        name = type(current).__name__.lower()
        code = getattr(current, "status_code", None)
        if ("badrequest" in name or code in (400, 413, 422)) and any(
            hint in message for hint in _CONTEXT_LIMIT_HINTS
        ):
            return True
        current = current.__cause__ or current.__context__
    return False


def _is_retryable(exc: Exception) -> bool:
    code = _status_code(exc)
    if code is not None:
        return code in _RETRYABLE_STATUS
    name = type(exc).__name__
    return name in {"APIConnectionError", "APITimeoutError", "RateLimitError", "InternalServerError", "TimeoutError", "ConnectionError"}


def _is_json_mode_rejected(exc: Exception) -> bool:
    if is_context_length_error(exc):
        return False
    code = _status_code(exc)
    if code not in (400, 404, 415, 422):
        return False
    message = str(exc).lower()
    if "response_format" in message or "json_object" in message or "json mode" in message:
        return True
    return "json" in message and any(word in message for word in ("unsupported", "not supported", "invalid", "unknown"))


def _retry_delay(exc: Exception, attempt: int) -> float:
    retry_after = getattr(exc, "retry_after", None)
    if isinstance(retry_after, (int, float)) and retry_after > 0:
        return min(float(retry_after), 20.0)
    return min(1.0 * (2**attempt), 8.0)


class LLMClient:
    def __init__(
        self,
        settings: Settings,
        *,
        client: AsyncOpenAI | None = None,
        on_trace: TraceListener | None = None,
    ):
        self.settings = settings
        self.base_url = settings.llm_base_url.rstrip("/")
        self.model = settings.llm_model
        self.max_attempts = max(1, settings.retry_max_attempts)
        self._json_mode = settings.llm_json_mode
        self._semaphore = asyncio.Semaphore(max(1, settings.llm_max_concurrency))
        # Number of chat-completion HTTP attempts made (used for scan stats).
        self.calls = 0
        # Recent raw I/O traces (also forwarded to listeners / emitted live).
        self.traces: list[LLMTrace] = []
        self.on_trace = on_trace
        if client is not None:
            self._client = client
        else:
            kwargs: dict[str, Any] = {
                "api_key": settings.llm_api_key or "unused",
                "base_url": self.base_url,
                "timeout": settings.llm_timeout_seconds,
                "max_retries": 0,
            }
            if settings.llm_api_version:
                # Azure OpenAI style endpoints: /openai/deployments/<model>?api-version=...
                kwargs["default_query"] = {"api-version": settings.llm_api_version}
            self._client = AsyncOpenAI(**kwargs)

    async def aclose(self) -> None:
        try:
            await self._client.close()
        except Exception:  # pragma: no cover - defensive
            pass

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    async def _complete_with_meta(
        self,
        messages: list[dict[str, Any]],
        *,
        use_json: bool,
        max_tokens: int | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> tuple[str, str, dict[str, int | None], str | None]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.settings.llm_temperature,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max(1, int(max_tokens))
        if use_json:
            kwargs["response_format"] = {"type": "json_object"}
        if extra_body:
            kwargs["extra_body"] = extra_body
        # Every AI call is bounded by a hard timeout so an unreachable or hung
        # endpoint hands control back to the deterministic fallback promptly.
        timeout = max(0.05, float(self.settings.llm_timeout_seconds))
        resp = await asyncio.wait_for(
            self._client.chat.completions.create(**kwargs), timeout=timeout
        )
        choices = getattr(resp, "choices", None) or []
        if not choices:
            raise LLMError("Model returned no choices")
        choice = choices[0]
        content = getattr(getattr(choice, "message", None), "content", None)
        if isinstance(content, list):  # some gateways return content parts
            content = "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)
        raw_text = content or ""
        finish_reason = getattr(choice, "finish_reason", None)
        if not isinstance(finish_reason, str):
            finish_reason = None
        return raw_text.strip(), raw_text, _extract_usage(resp), finish_reason

    async def _complete(
        self,
        messages: list[dict[str, str]],
        *,
        use_json: bool,
        max_tokens: int | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> str:
        content, _raw, _usage, _finish_reason = await self._complete_with_meta(
            messages,
            use_json=use_json,
            max_tokens=max_tokens,
            extra_body=extra_body,
        )
        return content

    async def _record_trace(
        self,
        *,
        step: str,
        target: str | None,
        messages: list[dict[str, Any]],
        raw_response: str,
        latency_ms: int,
        usage: dict[str, int | None],
        status: str,
        error: str | None,
    ) -> None:
        trace = LLMTrace(
            step=step,
            target=target,
            model=self.model,
            messages=[
                {"role": str(message.get("role", "")), "content": str(message.get("content", ""))}
                for message in messages
            ],
            raw_response=raw_response,
            latency_ms=max(0, int(latency_ms)),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            total_tokens=usage.get("total_tokens"),
            status="ok" if status == "ok" else "error",
            error=error,
        )
        self.traces.append(trace)
        if len(self.traces) > 500:
            del self.traces[:-500]
        tokens_text = (
            f"{trace.prompt_tokens}+{trace.completion_tokens}={trace.total_tokens}"
            if trace.total_tokens is not None
            else "n/a"
        )
        line = (
            f"[LLM] step={step} latency={trace.latency_ms}ms tokens={tokens_text} "
            f"target={target or '-'} model={self.model} status={trace.status}"
        )
        if error:
            line += f" error={error[:240]}"
        print(line, flush=True)
        logger.info(line)
        listeners: list[TraceListener] = []
        for listener in (_trace_listener.get(), self.on_trace):
            if listener is not None and listener not in listeners:
                listeners.append(listener)
        for listener in listeners:
            await _publish_trace(trace, listener)

    async def _chat(
        self,
        messages: list[dict[str, Any]],
        *,
        step: str = "llm",
        target: str | None = None,
        max_tokens: int | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> str:
        return await self._chat_response(
            messages,
            step=step,
            target=target,
            max_tokens=max_tokens,
            extra_body=extra_body,
        )

    async def _chat_response(
        self,
        messages: list[dict[str, Any]],
        *,
        step: str = "llm",
        target: str | None = None,
        max_tokens: int | None = None,
        extra_body: dict[str, Any] | None = None,
    ) -> str:
        use_json = self._json_mode
        json_fallback_used = False
        attempt = 0
        last_exc: Exception | None = None
        async with self._semaphore:
            while attempt < self.max_attempts:
                self.calls += 1
                request_messages = [
                    {"role": str(message.get("role", "")), "content": str(message.get("content", ""))}
                    for message in messages
                ]
                started = time.perf_counter()
                try:
                    content, raw_text, usage, finish_reason = await self._complete_with_meta(
                        messages,
                        use_json=use_json,
                        max_tokens=max_tokens,
                        extra_body=extra_body,
                    )
                except Exception as exc:  # noqa: BLE001 - classified below
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    error_text = f"{type(exc).__name__}: {str(exc)[:400]}"
                    await self._record_trace(
                        step=step,
                        target=target,
                        messages=request_messages,
                        raw_response="",
                        latency_ms=latency_ms,
                        usage={},
                        status="error",
                        error=error_text,
                    )
                    if use_json and not json_fallback_used and _is_json_mode_rejected(exc):
                        # Provider does not support response_format=json_object: retry without it.
                        logger.info("LLM endpoint rejected JSON mode; falling back to prompt-enforced JSON")
                        use_json = False
                        json_fallback_used = True
                        continue
                    last_exc = exc
                    attempt += 1
                    if attempt < self.max_attempts and _is_retryable(exc):
                        await asyncio.sleep(_retry_delay(exc, attempt - 1))
                        continue
                    break
                latency_ms = int((time.perf_counter() - started) * 1000)
                truncated = finish_reason == "length"
                truncation_error = (
                    f"LLM output was truncated (finish_reason=length, {len(raw_text)} chars); "
                    "response hit the output token limit."
                )
                await self._record_trace(
                    step=step,
                    target=target,
                    messages=request_messages,
                    raw_response=raw_text,
                    latency_ms=latency_ms,
                    usage=usage,
                    status="error" if truncated else "ok",
                    error=truncation_error if truncated else None,
                )
                if truncated:
                    # Do not ask for a JSON repair of a half-written reply: the
                    # caller can retry with fewer items/shorter instructions or
                    # fall back to deterministic analysis.
                    raise LLMOutputTruncatedError(truncation_error)
                return content
        raise LLMError(f"LLM request failed: {type(last_exc).__name__}: {str(last_exc).strip()}".rstrip(": ")) from last_exc

    async def _structured(
        self,
        messages: list[dict[str, str]],
        model_cls: type[BaseModel],
        schema_hint: str,
        *,
        step: str = "llm",
        target: str | None = None,
        max_tokens: int | None = None,
        disable_thinking: bool = False,
    ) -> BaseModel:
        convo = list(messages)
        extra_body = (
            {"chat_template_kwargs": {"enable_thinking": False}}
            if disable_thinking
            else None
        )
        last_error: Exception | None = None
        for attempt in range(2):  # initial call + one repair retry
            content = await self._chat(
                convo,
                step=step,
                target=target,
                max_tokens=max_tokens,
                extra_body=extra_body,
            )
            try:
                data = extract_json_object(content)
                return model_cls.model_validate(data)
            except (ValueError, ValidationError) as exc:
                last_error = exc
                logger.info("Structured output invalid (attempt %s): %s", attempt + 1, exc)
                if attempt == 0:
                    cleaned_reply = strip_think_blocks(content).strip()
                    convo = list(messages) + [
                        {"role": "assistant", "content": cleaned_reply[:4000]},
                        {
                            "role": "user",
                            "content": (
                                f"Your previous reply was invalid: {describe_validation_error(exc)}\n"
                                "Fix ONLY the JSON syntax/schema error (missing commas, unescaped quotes, "
                                "trailing commas, or a truncated tail) without rewriting the whole payload. "
                                f"Reply again with ONLY one valid JSON object using exactly these keys: {schema_hint}. "
                                "No markdown fences, no commentary."
                            ),
                        },
                    ]
        raise LLMValidationError(f"LLM output failed validation after repair retry: {last_error}")

    # ------------------------------------------------------------------
    # Micro-agents
    # ------------------------------------------------------------------

    def _sanitize_queries(self, queries: list[str], max_queries: int) -> list[str]:
        cleaned: list[str] = []
        for query in queries:
            q = _FORBIDDEN_QUERY_QUALIFIERS.sub("", str(query))
            # GitHub issue search requires quoted multi-word labels and uses
            # updated: (not pushed:, which is repository-search only).
            q = normalize_issue_query(q)
            if not q:
                continue
            lowered = q.lower()
            if "is:issue" not in lowered:
                q = "is:issue " + q
            if "is:open" not in q.lower():
                q = "is:open " + q
            if q not in cleaned:
                cleaned.append(q)
        return cleaned[:max_queries]

    def _sanitize_repo_queries(self, queries: list[str], max_queries: int) -> list[str]:
        """Clean repository-search queries.

        Star, freshness, archived/fork, repo/org and issue-only qualifiers are
        stripped; the pipeline injects the enforced star and activity qualifiers
        from the active request settings.
        """
        cleaned: list[str] = []
        for query in queries:
            q = _FORBIDDEN_REPO_QUALIFIERS.sub("", str(query))
            q = " ".join(q.split())
            if not q or q.lower() in {item.lower() for item in cleaned}:
                continue
            cleaned.append(q)
        return cleaned[:max_queries]

    async def generate_queries(self, profile: Profile) -> QueryPlan:
        max_queries = self.settings.max_queries
        max_repo_queries = self.settings.max_repo_queries
        fallback = fallback_query_plan(
            profile, max_queries=max_queries, max_repo_queries=max_repo_queries
        )
        try:
            plan = await self._structured(
                build_query_messages(profile),
                QueryPlan,
                "repo_queries (list of strings), github_queries (list of strings), web_queries (list of strings)",
                step="query_gen",
                target=None,
            )
            assert isinstance(plan, QueryPlan)
        except LLMError:
            raise
        repo_queries = self._sanitize_repo_queries(plan.repo_queries, max_repo_queries)
        github_queries = self._sanitize_queries(plan.github_queries, max_queries)
        web_queries = plan.web_queries[:3]
        if not repo_queries:
            # Repo-first discovery: if the model omitted repo queries, use the
            # deterministic stack-matched templates rather than skipping it.
            repo_queries = list(fallback.repo_queries[:max_repo_queries])
        elif len(repo_queries) < min(2, max_repo_queries):
            merged = repo_queries + [q for q in fallback.repo_queries if q not in repo_queries]
            repo_queries = merged[:max_repo_queries]
        if len(github_queries) < 2:
            # Model produced too few usable queries: top up deterministically.
            merged = github_queries + [q for q in fallback.github_queries if q not in github_queries]
            github_queries = merged[:max_queries]
        if not web_queries:
            web_queries = fallback.web_queries
        return QueryPlan(repo_queries=repo_queries, github_queries=github_queries, web_queries=web_queries)

    async def score_repo(
        self,
        profile: Profile,
        repo: RepoMeta,
        signals: RepoSignals,
        starter_issues: list[IssueCandidate],
        *,
        readme_excerpt: str = "",
        contributing_excerpt: str = "",
    ) -> RepoScore:
        messages = build_repo_score_messages(
            profile,
            repo,
            signals,
            starter_issues,
            readme_excerpt=readme_excerpt,
            contributing_excerpt=contributing_excerpt,
        )
        result = await self._structured(
            messages, RepoScore, repo_score_schema_hint(), step="repo_scoring", target=repo.full_name
        )
        assert isinstance(result, RepoScore)
        return result

    async def triage(self, profile: Profile, issue: IssueCandidate, repo: RepoMeta) -> TriageResult:
        result = await self._structured(
            build_triage_messages(profile, issue, repo),
            TriageResult,
            triage_schema_hint(),
            step="issue_scoring",
            target=f"{repo.full_name}#{issue.number}",
        )
        assert isinstance(result, TriageResult)
        return result

    async def game_plan(
        self,
        profile: Profile,
        issue: IssueCandidate,
        repo: RepoMeta,
        tree: list[str],
        contributing_path: str | None,
        docs_snippets: dict[str, str],
    ) -> GamePlan:
        messages = build_game_plan_messages(profile, issue, repo, tree, contributing_path, docs_snippets)
        result = await self._structured(
            messages,
            GamePlan,
            game_plan_schema_hint(),
            step="game_plan",
            target=f"{repo.full_name}#{issue.number}",
        )
        assert isinstance(result, GamePlan)
        allowed = {path.lower(): path for path in tree}
        files: list[str] = []
        for path in result.files_to_read:
            canonical = allowed.get(str(path).strip().lstrip("./").lower())
            if canonical and canonical not in files:
                files.append(canonical)
        return GamePlan(steps_markdown=result.steps_markdown.strip(), files_to_read=files[:6])

    async def inspect_repo(
        self,
        repo: RepoMeta,
        issues: list[IssueCandidate],
        *,
        context: Any = None,
        include_ai_ideas: bool = True,
        max_issues: int | None = None,
    ) -> InspectorAIResult:
        """Analyze open issues and propose proactive unfiled PR opportunities."""

        def ctx_value(name: str, default: Any) -> Any:
            if context is None:
                return default
            if isinstance(context, dict):
                value = context.get(name, default)
            else:
                value = getattr(context, name, default)
            return default if value is None else value

        raw_signals = ctx_value("signals", RepoSignals())
        signals = (
            raw_signals
            if isinstance(raw_signals, RepoSignals)
            else RepoSignals.model_validate(raw_signals)
            if isinstance(raw_signals, dict)
            else RepoSignals()
        )
        raw_opps = ctx_value("deterministic_opportunities", [])
        opportunities: list[InspectorOpportunity] = []
        for item in raw_opps:
            if isinstance(item, InspectorOpportunity):
                opportunities.append(item)
            elif isinstance(item, dict):
                try:
                    opportunities.append(InspectorOpportunity.model_validate(item))
                except ValidationError:
                    continue
        languages = ctx_value("languages", {})
        if not isinstance(languages, dict):
            languages = {}
        stack = ctx_value("stack", [])
        if not isinstance(stack, list):
            stack = []
        tree = ctx_value("tree", [])
        if not isinstance(tree, list):
            tree = []
        docs_snippets = ctx_value("docs_snippets", {})
        if not isinstance(docs_snippets, dict):
            docs_snippets = {}
        manifests = ctx_value("manifests", {})
        if not isinstance(manifests, dict):
            manifests = {}
        workflow_texts = ctx_value("workflow_texts", {})
        if not isinstance(workflow_texts, dict):
            workflow_texts = {}
        ci_workflows = ctx_value("ci_workflows", [])
        if not isinstance(ci_workflows, list):
            ci_workflows = []
        top_level_tree = ctx_value("top_level_tree", [])
        if not isinstance(top_level_tree, list):
            top_level_tree = []
        max_prompt_chars = getattr(
            self.settings, "inspector_max_prompt_chars", INSPECTOR_MAX_PROMPT_CHARS
        )
        requested_max = max(
            1, int(max_issues if max_issues is not None else (len(issues) or 1))
        )
        available_issues = list(issues[:requested_max])
        base_limit = len(available_issues)
        attempts: list[tuple[int, bool]] = [(base_limit, False)]
        compact_limit = max(1, base_limit // 2) if base_limit else 0
        if base_limit > 1:
            # A truncated reply is retried with fewer issues and compact caps.
            attempts.append((compact_limit, True))
        elif (base_limit, True) not in attempts:
            # Even a single-issue reply can shrink its instructions/excerpts.
            attempts.append((base_limit, True))

        disable_thinking = _should_disable_thinking(self.model)
        result: InspectorAIResult | None = None
        last_truncated: LLMOutputTruncatedError | None = None
        for issue_limit, compact in attempts:
            subset = available_issues[:issue_limit]
            messages = build_inspector_messages(
                repo,
                languages=languages,
                stack=stack,
                signals=signals,
                ci_status=str(ctx_value("ci_status", "unknown")),
                ci_workflows=ci_workflows,
                has_contributing=bool(ctx_value("has_contributing", False)),
                contributing_path=ctx_value("contributing_path", None),
                has_tests=bool(ctx_value("has_tests", False)),
                top_level_tree=top_level_tree,
                tree=tree,
                docs_snippets=docs_snippets,
                manifests=manifests,
                issues=subset,
                deterministic_opportunities=opportunities,
                include_ai_ideas=include_ai_ideas,
                max_issues=max(1, issue_limit),
                workflows=workflow_texts,
                max_chars=max_prompt_chars,
                compact=compact,
            )
            max_tokens = _inspector_max_tokens(messages)
            try:
                candidate = await self._structured(
                    messages,
                    InspectorAIResult,
                    inspector_schema_hint(),
                    step="repo_inspect",
                    target=repo.full_name,
                    max_tokens=max_tokens,
                    disable_thinking=disable_thinking,
                )
            except LLMOutputTruncatedError as exc:
                last_truncated = exc
                logger.info(
                    "Inspector output truncated (limit=%s items, compact=%s); %s",
                    issue_limit,
                    compact,
                    "retrying compact" if (issue_limit, compact) != attempts[-1] else "falling back",
                )
                continue
            except Exception:
                if last_truncated is not None:
                    # A compact retry that also fails should still report the
                    # truncation that triggered it (clean deterministic path).
                    logger.info("Inspector compact retry failed; using truncation fallback")
                    raise last_truncated
                raise
            assert isinstance(candidate, InspectorAIResult)
            result = candidate
            break
        if result is None:
            assert last_truncated is not None
            raise last_truncated
        # Canonicalize AI-selected files against the real tree, like game_plan.
        allowed = {path.lower(): path for path in tree}
        for analysis in result.issues:
            files: list[str] = []
            for path in analysis.files_to_read:
                canonical = allowed.get(str(path).strip().lstrip("./").lower())
                if canonical and canonical not in files:
                    files.append(canonical)
            analysis.files_to_read = files[:6]
        return result

    # ------------------------------------------------------------------
    # Connectivity / preflight
    # ------------------------------------------------------------------

    async def status(self, *, probe_json: bool = False, light: bool = False) -> LLMStatus:
        """Check reachability. ``light`` only lists models (no tokens spent), used for polling."""
        start = time.perf_counter()
        reachable = False
        error: str | None = None
        latency_ms: int | None = None
        try:
            await asyncio.wait_for(self._client.models.list(), timeout=15.0)
            reachable = True
            latency_ms = int((time.perf_counter() - start) * 1000)
        except Exception as exc:  # noqa: BLE001
            error = f"{type(exc).__name__}: {str(exc)[:200]}"
        if not reachable and not light:
            # Some OpenAI-compatible gateways do not expose /models; try a tiny completion.
            start = time.perf_counter()
            try:
                await asyncio.wait_for(
                    self._complete([{"role": "user", "content": "ping"}], use_json=False),
                    timeout=min(30.0, self.settings.llm_timeout_seconds),
                )
                reachable = True
                error = None
                latency_ms = int((time.perf_counter() - start) * 1000)
            except Exception as exc:  # noqa: BLE001
                error = f"{type(exc).__name__}: {str(exc)[:200]}"

        json_ok: bool | None = None
        if probe_json and reachable:
            try:
                content = await asyncio.wait_for(
                    self._complete(
                        [
                            {"role": "system", "content": "You reply with JSON only."},
                            {"role": "user", "content": 'Return exactly {"ok": true}'},
                        ],
                        use_json=True,
                    ),
                    timeout=min(60.0, self.settings.llm_timeout_seconds),
                )
                extract_json_object(content)
                json_ok = True
            except Exception:  # noqa: BLE001
                json_ok = False

        return LLMStatus(
            reachable=reachable,
            base_url=self.base_url,
            model=self.model,
            latency_ms=latency_ms,
            json_mode=json_ok,
            error=error,
        )
