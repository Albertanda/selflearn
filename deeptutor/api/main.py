import asyncio
from contextlib import asynccontextmanager
import logging
import sys

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from deeptutor.logging import configure_logging
from deeptutor.services.config import (
    ensure_runtime_settings_files,
    export_runtime_settings_to_env,
    load_auth_settings,
    load_system_settings,
)
from deeptutor.services.config.origins import normalize_origins
from deeptutor.services.path_service import get_path_service

ensure_runtime_settings_files()
export_runtime_settings_to_env(overwrite=True)
configure_logging()
logger = logging.getLogger(__name__)


class _SuppressWsNoise(logging.Filter):
    """Suppress noisy uvicorn logs for WebSocket connection churn."""

    _SUPPRESSED = ("connection open", "connection closed")

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not any(f in msg for f in self._SUPPRESSED)


logging.getLogger("uvicorn.error").addFilter(_SuppressWsNoise())

CONFIG_DRIFT_ERROR_TEMPLATE = (
    "Configuration Drift Detected: Capability tool references {drift} are not "
    "registered in the runtime tool registry. Register the missing tools or "
    "remove the stale tool names from the capability manifests."
)


def validate_tool_consistency():
    """
    Validate that capability manifests only reference tools that are actually
    registered in the runtime ``ToolRegistry``.
    """
    try:
        from deeptutor.runtime.registry.capability_registry import get_capability_registry
        from deeptutor.runtime.registry.tool_registry import get_tool_registry

        capability_registry = get_capability_registry()
        tool_registry = get_tool_registry()
        available_tools = set(tool_registry.list_tools())

        referenced_tools = set()
        for manifest in capability_registry.get_manifests():
            referenced_tools.update(manifest.get("tools_used", []) or [])

        drift = referenced_tools - available_tools
        if drift:
            raise RuntimeError(CONFIG_DRIFT_ERROR_TEMPLATE.format(drift=drift))
    except RuntimeError:
        logger.exception("Configuration validation failed")
        raise
    except Exception:
        logger.exception("Failed to load configuration for validation")
        raise


def _build_cors_settings() -> dict[str, object]:
    """Build CORS settings for both localhost and remote Docker deployments."""
    system_settings = load_system_settings()
    auth_settings = load_auth_settings()
    frontend_port = str(system_settings["frontend_port"])
    extra_origins = normalize_origins(
        [system_settings["cors_origin"], system_settings["cors_origins"]]
    )
    origins = [
        f"http://localhost:{frontend_port}",
        f"http://127.0.0.1:{frontend_port}",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]
    for origin in extra_origins:
        if origin not in origins:
            origins.append(origin)

    # Auth is disabled by default. In that local/single-user mode, mirror the
    # pre-v1.3.8 behavior and allow remote Docker/LAN origins out of the box.
    # When auth is enabled, require explicit CORS_ORIGIN(S) for credentialed
    # cross-origin requests.
    allow_origin_regex = None if auth_settings["enabled"] else r"https?://.*"
    mode = "explicit" if auth_settings["enabled"] else "permissive"
    return {
        "allow_origins": origins,
        "allow_origin_regex": allow_origin_regex,
        "mode": mode,
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application lifecycle management
    Gracefully handle startup and shutdown events, avoid CancelledError
    """
    # Execute on startup
    logger.info("Application startup")

    # Validate configuration consistency
    validate_tool_consistency()

    # Initialize LLM client early so OPENAI_* env vars are available before
    # any downstream provider integrations start.
    try:
        from deeptutor.services.llm import get_llm_client

        llm_client = get_llm_client()
        logger.info(f"LLM client initialized: model={llm_client.config.model}")
    except Exception as e:
        logger.warning(f"Failed to initialize LLM client at startup: {e}")

    try:
        from deeptutor.events.event_bus import get_event_bus

        event_bus = get_event_bus()
        await event_bus.start()
        logger.info("EventBus started")
    except Exception as e:
        logger.warning(f"Failed to start EventBus: {e}")

    try:
        from deeptutor.services.cron import get_cron_service

        await get_cron_service().start()
    except Exception as e:
        logger.warning(f"Failed to start cron service: {e}")

    # Migrate any v1 memory files (PROFILE.md / SUMMARY.md) into a
    # backup folder so the v2 three-layer subsystem starts clean.
    try:
        from deeptutor.services.memory import migrate_v1_if_needed

        backup = migrate_v1_if_needed()
        if backup is not None:
            logger.info("v1 memory archived to %s", backup)
    except Exception as e:
        logger.warning(f"v1 memory migration failed: {e}")

    # SUB-R1 recovery: a worker cannot survive a process restart.  Mark only
    # abandoned queued/running jobs interrupted; do not rerun any task or spend
    # model budget.  The user's explicit retry creates a new attempt.
    try:
        from deeptutor.subjects.learning.course_tree import (
            recover_all_visible_workspaces as recover_course_transactions,
        )
        from deeptutor.subjects.learning.publication_transactions import (
            recover_all_visible_workspaces as recover_study_publications,
        )
        from deeptutor.subjects.workbench_jobs import recover_all_visible_workspaces
        recovered_publications = await asyncio.to_thread(recover_study_publications)
        if recovered_publications:
            logger.info("Restored %s interrupted study publication(s)", recovered_publications)
        recovered_courses = await asyncio.to_thread(recover_course_transactions)
        if recovered_courses:
            logger.info("Recovered %s course structure transaction(s)", recovered_courses)
        recovered = await asyncio.to_thread(recover_all_visible_workspaces)
        if recovered:
            logger.info("Marked %s interrupted workbench job(s)", recovered)
        from deeptutor.subjects.learning.budget_ledger import reconcile_all as reconcile_budgets

        reconciled_budgets = await asyncio.to_thread(reconcile_budgets)
        if reconciled_budgets:
            logger.info("Reconciled %s budget ledger(s) at startup", reconciled_budgets)

        # SUB-R3 durable dependency continuation: a retrieval job that
        # completed before a crash leaves its explicit study build queued. The
        # startup scan reads only persisted records, then schedules the bounded
        # extraction worker on this event loop.
        from deeptutor.subjects.study_index import (
            recover_prepared_parents,
            resumable_dependencies,
            start_study_worker,
        )

        # A crash between a completed source-preparation parent and its study
        # child is repaired from persisted metadata, not from browser polling.
        prepared_children = await asyncio.to_thread(recover_prepared_parents)
        for subject_id, job_id in prepared_children:
            start_study_worker(subject_id, job_id)
        resumed = await asyncio.to_thread(resumable_dependencies)
        for subject_id, job_id in resumed:
            start_study_worker(subject_id, job_id)

        # SL-03: a durable text/adoption intent may have been staged just
        # before a crash. Queue only the missing downstream retrieval update;
        # the saved text is never adopted again.
        from deeptutor.subjects.learning import adoption_updates
        from deeptutor.subjects.workbench_indexing import start_job_worker

        recovered_updates = await asyncio.to_thread(adoption_updates.recover_all)
        for subject_id, job_id in recovered_updates:
            start_job_worker(subject_id, job_id)
        if resumed or prepared_children or recovered_updates:
            logger.info(
                "Resumed %s dependent study job(s), %s prepared child(ren), %s update intent(s)",
                len(resumed),
                len(prepared_children),
                len(recovered_updates),
            )
    except Exception as e:
        logger.warning(f"Workbench recovery hook failed: {e}")

    from deeptutor.subjects.document_repair_recovery import recover_visible
    async def recover_reading_rounds():
        from deeptutor.subjects import courseware_upgrade
        await courseware_upgrade.recover_visible(resume_reading_jobs=recover_visible)

    reading_recovery = asyncio.create_task(recover_reading_rounds(), name="resume-document-readings")
    try:
        yield
    finally:
        reading_recovery.cancel()
        await asyncio.gather(reading_recovery, return_exceptions=True)

    # Execute on shutdown
    logger.info("Application shutdown")

    from deeptutor.subjects.workbench_indexing import shutdown_workbench
    await shutdown_workbench()

    # Wait for in-flight lecture-clean model calls before the LLM provider pool
    # is closed. The durable job becomes interrupted, never completed.
    try:
        from deeptutor.subjects.lecture_cleaning import shutdown_clean_workers

        stopped_clean = await shutdown_clean_workers()
        if stopped_clean:
            logger.info("Lecture clean workers stopped: %s", stopped_clean)
    except Exception as e:
        logger.warning(f"Failed to stop lecture clean workers: {e}")

    # Study extraction is another LLM writer. Wait for its actual calls to
    # exit before closing the provider pool; the durable job becomes
    # interrupted rather than a false completion.
    try:
        from deeptutor.subjects.study_index import shutdown_study_workers

        stopped_study = await shutdown_study_workers()
        if stopped_study:
            logger.info("Study index workers stopped: %s", stopped_study)
    except Exception as e:
        logger.warning(f"Failed to stop study index workers: {e}")

    from deeptutor.subjects.source_preparation import shutdown_page_workers
    await shutdown_page_workers()

    # DOC-R2 candidate parses use a private directory and do not publish to the
    # legacy cache. Stop their in-flight calls before providers close.
    try:
        from deeptutor.subjects.document_recognition import shutdown_document_workers

        stopped_docs = await shutdown_document_workers()
        if stopped_docs:
            logger.info("Document recognition workers stopped: %s", stopped_docs)
    except Exception as e:
        logger.warning(f"Failed to stop document recognition workers: {e}")

    # DOC-R3 visual workers are a separate bounded task set; stop in-flight
    # provider calls before clients close and leave only persisted attempts.
    try:
        from deeptutor.subjects.document_visual import shutdown_visual_workers

        stopped_visual = await shutdown_visual_workers()
        if stopped_visual:
            logger.info("Document visual workers stopped: %s", stopped_visual)
    except Exception as e:
        logger.warning(f"Failed to stop document visual workers: {e}")

    # Stop ASR workers owned by this process before providers/clients close.
    # Persisted jobs stay recoverable; no other user/process is enumerated.
    try:
        from deeptutor.services.asr.jobs import shutdown_asr

        stopped = await shutdown_asr()
        logger.info("ASR workers stopped: %s", stopped)
    except Exception as e:
        logger.warning(f"Failed to stop ASR workers: {e}")

    # Stop cron scheduler
    try:
        from deeptutor.services.cron import get_cron_service

        await get_cron_service().stop()
    except Exception as e:
        logger.warning(f"Failed to stop cron service: {e}")

    # Close pooled LLM SDK clients so their keep-alive sockets and transports
    # are released deterministically instead of waiting for interpreter GC.
    try:
        from deeptutor.services.llm.provider_factory import close_runtime_provider_pool

        await close_runtime_provider_pool()
        logger.info("LLM provider pool closed")
    except Exception as e:
        logger.warning(f"Failed to close LLM provider pool: {e}")

    try:
        from deeptutor.core.agentic.client import close_agentic_client_pool

        await close_agentic_client_pool()
        logger.info("Agentic LLM client pool closed")
    except Exception as e:
        logger.warning(f"Failed to close agentic LLM client pool: {e}")

    # Stop EventBus
    try:
        from deeptutor.events.event_bus import get_event_bus

        event_bus = get_event_bus()
        await event_bus.stop()
        logger.info("EventBus stopped")
    except Exception as e:
        logger.warning(f"Failed to stop EventBus: {e}")


app = FastAPI(
    title="DeepTutor API",
    version="1.0.0",
    lifespan=lifespan,
    # Disable automatic trailing slash redirects to prevent protocol downgrade issues
    # when deployed behind HTTPS reverse proxies (e.g., nginx).
    # Without this, FastAPI's 307 redirects may change HTTPS to HTTP.
    # See: https://github.com/HKUDS/DeepTutor/issues/112
    redirect_slashes=False,
)

# Access logging is funneled through this one middleware. uvicorn's own
# per-request access log is disabled on every launch path (run_server.py via
# access_log=False; the launcher and Docker via `--no-access-log`), so routine
# 200s — the chatty frontend polling of /settings, /tools, /knowledge/list,
# etc. — never reach the logs. Only non-200s are surfaced, since those are the
# ones worth seeing.
#
# The `deeptutor.access` logger gets its own INFO stdout handler rather than
# leaning on the root handlers: the root console handler runs at the global log
# level (WARNING by default), which would swallow these INFO access lines.
# propagate=False keeps them from also printing through root if the global
# level is ever lowered to INFO/DEBUG.
_access_logger = logging.getLogger("deeptutor.access")
if not any(getattr(h, "_deeptutor_access_handler", False) for h in _access_logger.handlers):
    _access_handler = logging.StreamHandler(sys.stdout)
    _access_handler.setLevel(logging.INFO)
    _access_handler.setFormatter(logging.Formatter("%(message)s"))
    _access_handler._deeptutor_access_handler = True  # type: ignore[attr-defined]
    _access_logger.addHandler(_access_handler)
    _access_logger.setLevel(logging.INFO)
    _access_logger.propagate = False


@app.middleware("http")
async def selective_access_log(request, call_next):
    response = await call_next(request)
    if response.status_code != 200:
        _access_logger.info(
            '%s - "%s %s HTTP/%s" %d',
            request.client.host if request.client else "-",
            request.method,
            request.url.path,
            request.scope.get("http_version", "1.1"),
            response.status_code,
        )
    return response


_cors_settings = _build_cors_settings()
logger.info(
    "CORS configured: mode=%s allow_origins=%s allow_origin_regex=%s",
    _cors_settings["mode"],
    _cors_settings["allow_origins"],
    _cors_settings["allow_origin_regex"],
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_settings["allow_origins"],
    allow_origin_regex=_cors_settings["allow_origin_regex"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize user directories on startup
try:
    from deeptutor.services.setup import init_user_directories

    init_user_directories()
except Exception:
    # Fallback: just create the main directory if it doesn't exist
    user_dir = get_path_service().get_public_outputs_root()
    if not user_dir.exists():
        user_dir.mkdir(parents=True)

# Import routers only after runtime settings are initialized.
# Some router modules load YAML settings at import time.
from deeptutor.api.routers import (
    asr as asr_router,
)
from deeptutor.api.routers import (
    attachments,
    auth,
    capabilities_settings,
    chat,
    co_writer,
    dashboard,
    imports,
    knowledge,
    mastery_path,
    memory,
    notebook,
    outputs,
    personas,
    question,
    question_notebook,
    quiz_judge,
    sessions,
    settings,
    skills,
    subject_learning,
    subject_workbench,
    subjects,
    system,
    unified_ws,
    voice,
)
from deeptutor.api.routers import document_recognition as document_recognition_router
from deeptutor.api.routers import (
    tools as tools_router,
)
from deeptutor.multi_user.router import router as multi_user_router  # noqa: E402

# Auth router is public — login/logout/register/status require no token
app.include_router(auth.router, prefix="/api/v1/auth", tags=["auth"])
app.include_router(outputs.router, prefix="/api/outputs", tags=["outputs"])

# All other routers require a valid session when AUTH_ENABLED=true.
# require_auth is a no-op when AUTH_ENABLED=false, so this is safe for local use.
from deeptutor.api.routers.auth import require_admin, require_auth  # noqa: E402

_auth = [Depends(require_auth)]
# Partner data is anchored at the admin workspace (data/partners) and shared
# process-wide, so management is admin-gated in multi-user deployments
# (single-user local runs are implicitly admin — no behaviour change there).
_admin = [Depends(require_admin)]

app.include_router(
    multi_user_router,
    prefix="/api/v1/multi-user",
    tags=["multi-user"],
    dependencies=_auth,
)

app.include_router(chat.router, prefix="/api/v1", tags=["chat"], dependencies=_auth)
app.include_router(
    question.router, prefix="/api/v1/question", tags=["question"], dependencies=_auth
)
app.include_router(
    knowledge.router, prefix="/api/v1/knowledge", tags=["knowledge"], dependencies=_auth
)
app.include_router(imports.router, prefix="/api/v1/imports", tags=["imports"], dependencies=_auth)
app.include_router(
    dashboard.router, prefix="/api/v1/dashboard", tags=["dashboard"], dependencies=_auth
)
app.include_router(
    mastery_path.router,
    prefix="/api/v1/learning",
    tags=["mastery-path"],
    dependencies=_auth,
)
app.include_router(
    co_writer.router, prefix="/api/v1/co_writer", tags=["co_writer"], dependencies=_auth
)
app.include_router(
    notebook.router, prefix="/api/v1/notebook", tags=["notebook"], dependencies=_auth
)
app.include_router(memory.router, prefix="/api/v1/memory", tags=["memory"], dependencies=_auth)
app.include_router(
    capabilities_settings.router,
    prefix="/api/v1/capabilities",
    tags=["capabilities"],
    dependencies=_auth,
)
app.include_router(
    sessions.router, prefix="/api/v1/sessions", tags=["sessions"], dependencies=_auth
)
app.include_router(
    question_notebook.router,
    prefix="/api/v1/question-notebook",
    tags=["question-notebook"],
    dependencies=_auth,
)
# Public UI-settings read (auth pages bootstrap the interface language
# before a session exists, so GET /api/v1/settings/ui must not be gated
# by _auth). Mounted first so the path resolves here, not on the gated
# settings router below.
app.include_router(
    settings.public_router,
    prefix="/api/v1/settings",
    tags=["settings"],
)
app.include_router(
    settings.router, prefix="/api/v1/settings", tags=["settings"], dependencies=_auth
)
# Per-user MCP servers. Deliberately only ``_auth``: the router's own routes
# resolve the owner server-side, and everything a non-admin can reach through it
# is remote-transport-only (see the module docstring). The admin registry above
# keeps its own ``require_admin``.
# CLI apps. Only ``_auth`` here as well, but for a different reason: the two
# routes that install or remove an app carry their own ``require_admin``, and
# what is left for an ordinary account is reading the catalog and toggling its
# own preference among apps an administrator already granted it.
app.include_router(skills.router, prefix="/api/v1/skills", tags=["skills"], dependencies=_auth)
app.include_router(
    subjects.router, prefix="/api/v1/subjects", tags=["subjects"], dependencies=_auth
)
app.include_router(
    subject_workbench.router,
    prefix="/api/v1/subjects",
    tags=["subjects"],
    dependencies=_auth,
)
app.include_router(
    subject_learning.router,
    prefix="/api/v1/subjects",
    tags=["subjects"],
    dependencies=_auth,
)
app.include_router(
    document_recognition_router.router,
    prefix="/api/v1/subjects",
    tags=["subjects"],
    dependencies=_auth,
)
app.include_router(
    asr_router.router,
    prefix="/api/v1/subjects",
    tags=["subjects"],
    dependencies=_auth,
)
app.include_router(
    personas.router, prefix="/api/v1/personas", tags=["personas"], dependencies=_auth
)
app.include_router(tools_router.router, prefix="/api/v1/tools", tags=["tools"], dependencies=_auth)
app.include_router(system.router, prefix="/api/v1/system", tags=["system"], dependencies=_auth)
app.include_router(voice.router, prefix="/api/v1/voice", tags=["voice"], dependencies=_auth)
app.include_router(
    attachments.router,
    prefix="/api/attachments",
    tags=["attachments"],
    dependencies=_auth,
)

# Unified WebSocket endpoint — auth is checked inside the handler (WebSockets
# cannot use FastAPI dependencies in the standard way)
app.include_router(unified_ws.router, prefix="/api/v1", tags=["unified-ws"])

# Quiz AI-judge WebSocket — same caveat as unified_ws above; auth is checked
# inside the handler so the WS upgrade isn't rejected by an HTTP-style dep.
app.include_router(quiz_judge.router, prefix="/api/v1", tags=["quiz-judge"])


@app.get("/")
async def root():
    return {"message": "Welcome to DeepTutor API"}


if __name__ == "__main__":
    from deeptutor.api.run_server import main as run_server_main

    run_server_main()
