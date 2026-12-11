import asyncio
from contextlib import asynccontextmanager, suppress
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pymongo.errors import PyMongoError
from app.api import automation_validation, field_rules, filings, ftwilliams, sharefile
from app.auth import AuthenticationError, verify_cognito_id_token
from app.config import get_settings
from app.repositories import get_repository, reset_repository
from app.services.sharefile_processes import (
    start_sharefile_poll_process,
    start_sharefile_webhook_registration_process,
)


logger = logging.getLogger(__name__)


async def sharefile_poll_loop(interval_seconds: int) -> None:
    interval = max(interval_seconds, 60)
    while True:
        await asyncio.sleep(interval)
        try:
            start_sharefile_poll_process()
        except Exception:
            logger.exception("ShareFile background poll could not be started.")


async def sharefile_webhook_auto_register_loop(interval_seconds: int) -> None:
    interval = max(interval_seconds, 300)
    while True:
        try:
            start_sharefile_webhook_registration_process()
        except Exception:
            logger.exception("ShareFile webhook auto-registration could not be started.")
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.validate_runtime()
    await get_repository().ensure_indexes()
    poll_task = None
    decision_task = None
    import_task = None
    send_task = None
    if not settings.sharefile_work_queue_url:
        from app.services.field_decisions import run_field_decision_worker
        decision_task=asyncio.create_task(run_field_decision_worker())
        from app.services.import_outbox import run_content_import_worker
        import_task = asyncio.create_task(run_content_import_worker())
        from app.services.ftw_send_operations import run_ftw_send_worker
        send_task = asyncio.create_task(run_ftw_send_worker())
    webhook_auto_register_task = None
    # With SQS configured, a dedicated worker owns all ShareFile work. These
    # legacy local loops remain only for developer environments without SQS.
    if settings.sharefile_poll_enabled and not settings.sharefile_work_queue_url:
        poll_task = asyncio.create_task(sharefile_poll_loop(settings.sharefile_poll_interval_seconds))
        app.state.sharefile_poll_task = poll_task
        logger.info("ShareFile background polling enabled every %s seconds.", settings.sharefile_poll_interval_seconds)
    if settings.sharefile_webhook_auto_register_enabled and not settings.sharefile_work_queue_url:
        webhook_auto_register_task = asyncio.create_task(
            sharefile_webhook_auto_register_loop(settings.sharefile_webhook_discovery_interval_seconds)
        )
        app.state.sharefile_webhook_auto_register_task = webhook_auto_register_task
        logger.info(
            "ShareFile webhook auto-registration enabled every %s seconds.",
            settings.sharefile_webhook_discovery_interval_seconds,
        )
    try:
        yield
    finally:
        for task in (poll_task, webhook_auto_register_task, decision_task, import_task, send_task):
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


app = FastAPI(title="ERISAPros Schedule A API", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def recover_stale_database_pool(request: Request, call_next):
    try:
        return await call_next(request)
    except PyMongoError:
        logger.exception("MongoDB request failed; discarding the process-local connection pool.")
        reset_repository()
        return JSONResponse(
            status_code=503,
            content={"detail": "Database connection is recovering. Please retry."},
            headers={"Retry-After": "2"},
        )


PUBLIC_PATHS = {
    "/health",
    "/api/health",
    "/api/sharefile/oauth/callback",
    "/api/sharefile/webhook",
    "/api/sharefile/poll-scheduled",
}


@app.middleware("http")
async def require_login(request: Request, call_next):
    settings = get_settings()
    local_agent_path = request.url.path.startswith("/api/ftwilliams/local-agent/agent/")
    local_agent_pair_path = request.url.path == "/api/ftwilliams/local-agent/pair"
    if (
        not settings.auth_enabled
        or request.method == "OPTIONS"
        or request.url.path in PUBLIC_PATHS
        or local_agent_path
        or local_agent_pair_path
    ):
        return await call_next(request)

    authorization = request.headers.get("authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return JSONResponse(status_code=401, content={"detail": "Login is required."})

    try:
        request.state.user = await verify_cognito_id_token(token, settings)
    except AuthenticationError as exc:
        return JSONResponse(status_code=401, content={"detail": str(exc)})
    return await call_next(request)

app.include_router(filings.router)
app.include_router(field_rules.router)
app.include_router(ftwilliams.router)
app.include_router(sharefile.router)
app.include_router(automation_validation.router)
app.include_router(filings.router, prefix="/api")
app.include_router(field_rules.router, prefix="/api")
app.include_router(ftwilliams.router, prefix="/api")
app.include_router(sharefile.router, prefix="/api")
app.include_router(automation_validation.router, prefix="/api")


@app.get("/health")
async def health():
    return {"status": "ok", "stack": "react-python-mongodb"}


@app.get("/api/health")
async def api_health():
    return await health()
