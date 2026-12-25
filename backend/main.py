"""ScopeOS FastAPI application."""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from .config import Settings, get_settings
from .db import Storage
from .github_client import GitHubClient
from .inspector import (
    InspectorError,
    InspectorGitHubError,
    RepoNotFoundError,
    inspect_repository,
)
from .llm_client import LLMClient
from .pipeline import Pipeline, PipelineError
from .profile import is_valid_handle
from .repo_policy import MEGA_REPO_THRESHOLD, MIN_STARS
from .schemas import (
    Bookmark,
    BookmarkRequest,
    FeedbackRequest,
    HealthResponse,
    IssueFeedback,
    LLMStatus,
    LLMTrace,
    LLMTestRequest,
    Profile,
    ProfileRequest,
    RepoInspectRequest,
    RepoInspectResult,
    ScanCreated,
    ScanEvent,
    ScanHistoryItem,
    ScanRequest,
    ScanResult,
    ScanStatus,
    SettingsUpdate,
    SettingsView,
)
from .settings_store import (
    SettingsPersistenceError,
    SettingsValidationError,
    build_settings_view,
    persist_env_values,
    prepare_llm_test_settings,
    prepare_settings_update,
)
from .web_search import TavilyProvider

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# In-memory scan jobs
# ---------------------------------------------------------------------------


@dataclass
class Job:
    scan_id: str
    client_id: str
    status: str = "queued"
    events: list[ScanEvent] = field(default_factory=list)
    trace: list[LLMTrace] = field(default_factory=list)
    result: ScanResult | None = None
    error: str | None = None
    task: asyncio.Task[None] | None = None


class JobManager:
    def __init__(self, max_jobs: int = 60):
        self.max_jobs = max_jobs
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []

    def create(self, client_id: str) -> Job:
        job = Job(scan_id=str(uuid.uuid4()), client_id=client_id or "anonymous")
        self._jobs[job.scan_id] = job
        self._order.append(job.scan_id)
        self._evict()
        return job

    def _evict(self) -> None:
        if len(self._order) <= self.max_jobs:
            return
        for scan_id in list(self._order):
            if len(self._order) <= self.max_jobs:
                break
            job = self._jobs.get(scan_id)
            if job and job.status in ("done", "error") and scan_id != self._order[-1]:
                self._jobs.pop(scan_id, None)
                self._order.remove(scan_id)

    def get(self, scan_id: str, client_id: str | None = None) -> Job | None:
        job = self._jobs.get(scan_id)
        if job is None:
            return None
        if client_id and job.client_id != client_id:
            return None
        return job

    async def publish(self, job: Job, event: ScanEvent) -> None:
        job.events.append(event)


async def _run_job(job: Job, pipeline: Pipeline, request: ScanRequest, storage: Storage) -> None:
    job.status = "running"

    async def emit(event: ScanEvent) -> None:
        job.events.append(event)
        if event.type == "llm_trace":
            try:
                job.trace.append(LLMTrace.model_validate(event.data))
            except Exception:  # noqa: BLE001 - trace display must not fail a scan
                logger.warning("Ignoring malformed llm_trace event for scan %s", job.scan_id)

    try:
        if getattr(pipeline, "supports_client_id", False):
            result = await pipeline.run_scan(job.scan_id, request, emit, client_id=job.client_id)
        else:
            result = await pipeline.run_scan(job.scan_id, request, emit)
        job.result = result
        try:
            await storage.save_scan(job.client_id, result)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not save scan history: %s", exc)
        job.status = "done"
        job.events.append(
            ScanEvent(
                type="done",
                stage="done",
                message=f"Scan complete — {len(result.top_picks)} top pick(s) from {result.stats.issues_scored} scored issue(s).",
                data={"scan_id": job.scan_id},
            )
        )
    except PipelineError as exc:
        job.status = "error"
        job.error = str(exc)
        job.events.append(ScanEvent(type="error", stage="error", message=job.error))
    except asyncio.CancelledError:
        job.status = "error"
        job.error = "Scan was cancelled."
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("Scan %s crashed", job.scan_id)
        job.status = "error"
        job.error = f"Unexpected error: {exc}"
        job.events.append(ScanEvent(type="error", stage="error", message=job.error))


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def _client_id(x_client_id: str | None, client_id: str | None) -> str:
    value = (x_client_id or client_id or "").strip()
    if not value:
        return "anonymous"
    return value[:128]


def _sse(event: ScanEvent) -> str:
    return f"data: {event.model_dump_json()}\n\n"


def _validate_scan_request(request: ProfileRequest, settings: Settings | None = None) -> None:
    if not request.handle and not request.skills and not request.niche:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide a GitHub handle, select at least one skill, or enter a niche/focus.",
        )
    if request.handle and not is_valid_handle(request.handle):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"'{request.handle}' is not a valid GitHub username.")
    if request.max_stars is not None:
        if request.max_stars < MIN_STARS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"max_stars must be at least {MIN_STARS}.",
            )
        if request.max_stars >= MEGA_REPO_THRESHOLD and not request.include_mega_repos:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"max_stars of {request.max_stars} includes mega-repos ({MEGA_REPO_THRESHOLD:,}+ stars). "
                    "Enable include_mega_repos to allow them."
                ),
            )


async def _close_quietly(client: Any, *, label: str) -> None:
    if client is None:
        return
    aclose = getattr(client, "aclose", None)
    if aclose is None:
        return
    try:
        await aclose()
    except Exception as exc:  # noqa: BLE001 - cleanup must not mask shutdown errors
        logger.warning("Could not close %s: %s", label, exc)


async def _apply_runtime_settings(app: FastAPI, new_settings: Settings) -> None:
    """Rebuild runtime clients from ``new_settings`` and swap them in place.

    GitHub, LLM, and Tavily clients are recreated with the new credentials, the
    existing storage object is reconfigured (keeping its in-memory bookmarks),
    and the live pipeline is pointed at the new objects so subsequent scans and
    ``/llm/status`` calls use them immediately.
    """
    state = app.state
    old_clients = (state.github, state.llm, state.web)

    new_github = GitHubClient(
        new_settings.github_token,
        api_url=new_settings.github_api_url,
        max_attempts=new_settings.retry_max_attempts,
    )
    new_llm = LLMClient(new_settings)
    new_web = TavilyProvider(new_settings.tavily_api_key) if new_settings.tavily_api_key else None

    reconfigure = getattr(state.storage, "reconfigure", None)
    if reconfigure is not None:
        await reconfigure(new_settings)

    pipeline = state.pipeline
    pipeline.settings = new_settings
    pipeline.github = new_github
    pipeline.llm = new_llm
    pipeline.web_provider = new_web

    state.settings = new_settings
    state.github = new_github
    state.llm = new_llm
    state.web = new_web

    for index, client in enumerate(old_clients):
        if client is None or client is new_github or client is new_llm or client is new_web:
            continue
        await _close_quietly(client, label=f"replaced runtime client #{index}")


def create_app(settings: Settings | None = None, pipeline: Pipeline | None = None) -> FastAPI:
    configured_settings = settings

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> Any:
        app_settings = configured_settings or get_settings()
        owns_storage = pipeline is None or getattr(pipeline, "storage", None) is None
        storage = Storage(app_settings) if owns_storage else pipeline.storage  # type: ignore[union-attr]
        github: GitHubClient | None = None
        llm: Any = None
        web: TavilyProvider | None = None
        if pipeline is not None:
            active_pipeline = pipeline
            llm = getattr(pipeline, "llm", None)
            github = getattr(pipeline, "github", None)
            web = getattr(pipeline, "web_provider", None)
        else:
            github = GitHubClient(
                app_settings.github_token,
                api_url=app_settings.github_api_url,
                max_attempts=app_settings.retry_max_attempts,
            )
            llm = LLMClient(app_settings)
            web = TavilyProvider(app_settings.tavily_api_key) if app_settings.tavily_api_key else None
            active_pipeline = Pipeline(app_settings, github=github, llm=llm, web_provider=web, storage=storage)
        app.state.settings = app_settings
        app.state.storage = storage
        app.state.pipeline = active_pipeline
        app.state.github = github
        app.state.llm = llm
        app.state.web = web
        app.state.jobs = JobManager()
        app.state.settings_lock = asyncio.Lock()
        try:
            yield
        finally:
            for index, client in enumerate((app.state.github, app.state.llm, app.state.web)):
                await _close_quietly(client, label=f"runtime client #{index}")
            if owns_storage:
                await storage.aclose()

    app = FastAPI(title="ScopeOS API", version="1.0.0", lifespan=lifespan)

    cors_origins = (configured_settings or get_settings()).cors_origins_list
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ------------------------------------------------------------------
    # Health & LLM status
    # ------------------------------------------------------------------

    @app.get("/health", response_model=HealthResponse)
    async def health(request: Request) -> HealthResponse:
        s: Settings = request.app.state.settings
        return HealthResponse(
            github_configured=s.github_configured,
            supabase_configured=s.supabase_configured,
            web_search_configured=bool(s.tavily_api_key),
        )

    @app.get("/llm/status", response_model=LLMStatus)
    async def llm_status(
        request: Request,
        probe_json: bool = Query(default=False),
        light: bool = Query(default=False),
    ) -> LLMStatus:
        return await request.app.state.llm.status(probe_json=probe_json, light=light)

    @app.post("/llm/test", response_model=LLMStatus)
    async def test_llm_connection(body: LLMTestRequest, request: Request) -> LLMStatus:
        """Run the LLM preflight against draft values from the Settings form.

        Omitted fields fall back to the currently saved settings, and the draft
        is not persisted or applied.  An explicit empty ``llm_api_key`` tests
        without a bearer token (for example a fresh local Ollama server).
        """
        try:
            candidate = prepare_llm_test_settings(request.app.state.settings, body)
        except SettingsValidationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        client = LLMClient(candidate)
        try:
            return await client.status(probe_json=True)
        finally:
            await client.aclose()

    # ------------------------------------------------------------------
    # Runtime settings (persisted to .env)
    # ------------------------------------------------------------------

    @app.get("/api/settings", response_model=SettingsView)
    async def read_settings(request: Request) -> SettingsView:
        return build_settings_view(request.app.state.settings)

    @app.post("/api/settings", response_model=SettingsView)
    async def save_settings(body: SettingsUpdate, request: Request) -> SettingsView:
        state = request.app.state
        async with state.settings_lock:
            try:
                new_settings, env_values = prepare_settings_update(state.settings, body)
            except SettingsValidationError as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
            if not env_values:
                return build_settings_view(state.settings)
            try:
                await asyncio.to_thread(persist_env_values, new_settings.settings_file, env_values)
            except SettingsPersistenceError as exc:
                logger.error("Settings persistence failed: %s", exc)
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=f"Could not save settings to .env: {exc}",
                ) from exc
            await _apply_runtime_settings(request.app, new_settings)
            return build_settings_view(state.settings)

    # ------------------------------------------------------------------
    # Profile
    # ------------------------------------------------------------------

    @app.post("/profile", response_model=Profile)
    async def profile(body: ProfileRequest, request: Request) -> Profile:
        try:
            return await request.app.state.pipeline.build_profile(body)
        except PipelineError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Repository inspector
    # ------------------------------------------------------------------

    @app.post("/repos/inspect", response_model=RepoInspectResult)
    async def inspect_repo(
        body: RepoInspectRequest,
        request: Request,
        client_id: str | None = Query(default=None),
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> RepoInspectResult:
        state = request.app.state
        cid = _client_id(x_client_id, client_id)
        feedback_items: list[IssueFeedback] = []
        if state.storage is not None:
            try:
                feedback_items = await state.storage.list_feedback(cid)
            except Exception as exc:  # noqa: BLE001 - feedback is an enhancement, not a hard failure
                logger.warning("Could not load feedback history for %s: %s", cid, exc)
        try:
            return await inspect_repository(
                body.repo,
                github=state.github,
                llm=state.llm,
                settings=state.settings,
                max_issues=body.max_issues,
                include_ai_ideas=body.include_ai_ideas,
                feedback_items=feedback_items,
            )
        except RepoNotFoundError as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
        except InspectorGitHubError as exc:
            detail = str(exc)
            code = status.HTTP_429_TOO_MANY_REQUESTS if "rate limit" in detail.lower() else status.HTTP_502_BAD_GATEWAY
            raise HTTPException(status_code=code, detail=detail) from exc
        except InspectorError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Scans
    # ------------------------------------------------------------------

    @app.post("/scan", response_model=ScanCreated, status_code=status.HTTP_202_ACCEPTED)
    async def start_scan(
        body: ScanRequest,
        request: Request,
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> ScanCreated:
        _validate_scan_request(body, request.app.state.settings)
        jobs: JobManager = request.app.state.jobs
        job = jobs.create(_client_id(x_client_id, None))
        job.task = asyncio.create_task(_run_job(job, request.app.state.pipeline, body, request.app.state.storage))
        return ScanCreated(scan_id=job.scan_id)

    @app.get("/scan/{scan_id}", response_model=ScanStatus)
    async def scan_status(
        scan_id: str,
        request: Request,
        client_id: str | None = Query(default=None),
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> ScanStatus:
        job = request.app.state.jobs.get(scan_id, _client_id(x_client_id, client_id))
        if job is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scan not found.")
        job_trace = list(job.trace)
        if not job_trace and job.result is not None:
            job_trace = list(job.result.trace)
        return ScanStatus(
            scan_id=job.scan_id,
            status=job.status,  # type: ignore[arg-type]
            events=list(job.events),
            result=job.result,
            error=job.error,
            trace=job_trace,
        )

    @app.get("/scan/{scan_id}/events")
    async def scan_events(
        scan_id: str,
        request: Request,
        client_id: str | None = Query(default=None),
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> StreamingResponse:
        job = request.app.state.jobs.get(scan_id, _client_id(x_client_id, client_id))
        if job is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scan not found.")

        async def event_stream() -> Any:
            index = 0
            while True:
                events = list(job.events)
                while index < len(events):
                    event = events[index]
                    index += 1
                    yield _sse(event)
                    if event.type in ("done", "error"):
                        return
                if job.status in ("done", "error"):
                    # Terminal state reached; give the loop one more pass for a late terminal event.
                    if index >= len(job.events):
                        return
                    continue
                if await request.is_disconnected():
                    return
                await asyncio.sleep(0.2)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/scan/{scan_id}/cancel")
    async def cancel_scan(
        scan_id: str,
        request: Request,
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
        client_id: str | None = Query(default=None),
    ) -> dict[str, bool]:
        job = request.app.state.jobs.get(scan_id, _client_id(x_client_id, client_id))
        if job is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scan not found.")
        if job.status in ("done", "error"):
            return {"cancelled": False}
        job.status = "error"
        job.error = "Scan was cancelled."
        job.events.append(ScanEvent(type="error", stage="error", message=job.error))
        if job.task is not None and not job.task.done():
            job.task.cancel()
        return {"cancelled": True}

    # ------------------------------------------------------------------
    # Bookmarks
    # ------------------------------------------------------------------

    @app.post("/bookmark", response_model=Bookmark, status_code=status.HTTP_201_CREATED)
    async def add_bookmark(
        body: BookmarkRequest,
        request: Request,
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> Bookmark:
        return await request.app.state.storage.add_bookmark(_client_id(x_client_id, None), body.issue)

    @app.get("/bookmarks", response_model=list[Bookmark])
    async def list_bookmarks(
        request: Request,
        client_id: str | None = Query(default=None),
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> list[Bookmark]:
        return await request.app.state.storage.list_bookmarks(_client_id(x_client_id, client_id))

    @app.delete("/bookmark/{bookmark_id}")
    async def delete_bookmark(
        bookmark_id: str,
        request: Request,
        client_id: str | None = Query(default=None),
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> dict[str, bool]:
        removed = await request.app.state.storage.remove_bookmark(_client_id(x_client_id, client_id), bookmark_id)
        if not removed:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Bookmark not found.")
        return {"removed": True}

    # ------------------------------------------------------------------
    # Done / not-interested feedback
    # ------------------------------------------------------------------

    @app.post("/feedback", response_model=IssueFeedback, status_code=status.HTTP_201_CREATED)
    async def set_feedback(
        body: FeedbackRequest,
        request: Request,
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> IssueFeedback:
        try:
            return await request.app.state.storage.set_feedback(_client_id(x_client_id, None), body)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    @app.get("/feedback", response_model=list[IssueFeedback])
    async def list_feedback(
        request: Request,
        client_id: str | None = Query(default=None),
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> list[IssueFeedback]:
        return await request.app.state.storage.list_feedback(_client_id(x_client_id, client_id))

    @app.delete("/feedback/{feedback_id}")
    async def delete_feedback(
        feedback_id: str,
        request: Request,
        client_id: str | None = Query(default=None),
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> dict[str, bool]:
        removed = await request.app.state.storage.remove_feedback(
            _client_id(x_client_id, client_id), feedback_id
        )
        if not removed:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Feedback not found.")
        return {"removed": True}

    # ------------------------------------------------------------------
    # Scan history
    # ------------------------------------------------------------------

    @app.get("/scans", response_model=list[ScanHistoryItem])
    async def list_scans(
        request: Request,
        limit: int = Query(default=20, ge=1, le=100),
        client_id: str | None = Query(default=None),
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> list[ScanHistoryItem]:
        return await request.app.state.storage.list_scans(_client_id(x_client_id, client_id), limit=limit)

    @app.get("/scans/{scan_id}", response_model=ScanResult)
    async def get_scan(
        scan_id: str,
        request: Request,
        client_id: str | None = Query(default=None),
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> ScanResult:
        cid = _client_id(x_client_id, client_id)
        result = await request.app.state.storage.get_scan(cid, scan_id)
        if result is None:
            # A scan that is still running lives in the in-memory job store.
            job = request.app.state.jobs.get(scan_id, cid)
            if job is not None and job.result is not None:
                return job.result
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scan not found.")
        return result

    @app.get("/scans/{scan_id}/trace", response_model=list[LLMTrace])
    async def get_scan_trace(
        scan_id: str,
        request: Request,
        client_id: str | None = Query(default=None),
        x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    ) -> list[LLMTrace]:
        cid = _client_id(x_client_id, client_id)
        result = await request.app.state.storage.get_scan(cid, scan_id)
        if result is not None:
            return result.trace
        job = request.app.state.jobs.get(scan_id, cid)
        if job is not None:
            if job.trace:
                return list(job.trace)
            if job.result is not None:
                return list(job.result.trace)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scan not found.")

    return app


app = create_app()
