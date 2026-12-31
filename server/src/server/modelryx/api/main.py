import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from modelryx import migrate
from modelryx.api.actions import router as actions_router
from modelryx.api.admin import router as admin_router
from modelryx.api.ai import router as ai_router
from modelryx.api.ai_capacity import router as ai_capacity_router
from modelryx.api.ai_feedback import router as ai_feedback_router
from modelryx.api.approval_delegations import router as approval_delegations_router
from modelryx.api.artifact_commits import router as artifact_commits_router
from modelryx.api.artifacts import router as artifacts_router
from modelryx.api.assemblies import router as assemblies_router
from modelryx.api.assistant import router as assistant_router
from modelryx.api.attachments import router as attachments_router
from modelryx.api.auth import router as auth_router
from modelryx.api.bom_analysis import router as bom_analysis_router
from modelryx.api.bom_export import router as bom_export_router
from modelryx.api.bundles import router as bundles_router
from modelryx.api.cad import editing_router as cad_editing_router
from modelryx.api.cad import router as cad_router
from modelryx.api.change_requests import router as change_requests_router
from modelryx.api.checkouts import router as checkouts_router
from modelryx.api.clash_exceptions import router as clash_exceptions_router
from modelryx.api.classification import router as classification_router
from modelryx.api.duplicate_checks import router as duplicate_checks_router
from modelryx.api.engineering_changes import router as engineering_changes_router
from modelryx.api.engineering_search import router as engineering_search_router
from modelryx.api.glossary import router as glossary_router
from modelryx.api.index_generations import router as index_generations_router
from modelryx.api.item_import import router as item_import_router
from modelryx.api.item_list_export import router as item_list_export_router
from modelryx.api.item_number_templates import router as item_number_templates_router
from modelryx.api.items import router as items_router
from modelryx.api.knowledge import router as knowledge_router
from modelryx.api.mcp import router as mcp_router
from modelryx.api.mcp import tokens_router as mcp_tokens_router
from modelryx.api.metadata import router as metadata_router
from modelryx.api.model_notes import router as model_notes_router
from modelryx.api.model_views import router as model_views_router
from modelryx.api.notifications import router as notifications_router
from modelryx.api.operations import router as operations_router
from modelryx.api.organization import router as organization_router
from modelryx.api.part_data import router as part_data_router
from modelryx.api.part_drafts import router as part_drafts_router
from modelryx.api.parts import router as parts_router
from modelryx.api.personal import router as personal_router
from modelryx.api.previews import router as previews_router
from modelryx.api.projects import router as projects_router
from modelryx.api.relationships import router as relationships_router
from modelryx.api.revision_approvals import router as revision_approvals_router
from modelryx.api.revision_comparisons import router as revision_comparisons_router
from modelryx.api.search import router as search_router
from modelryx.api.sizes import router as sizes_router
from modelryx.api.staging import router as staging_router
from modelryx.api.staging_workflows import router as staging_workflows_router
from modelryx.api.ui_views import router as ui_views_router
from modelryx.api.validation import router as validation_router
from modelryx.api.worker_health import router as worker_health_router
from modelryx.core.auth import Principal, current_principal
from modelryx.core.config import get_settings
from modelryx.core.db import check_pool, get_db
from modelryx.core.roles import legacy_role
from modelryx.core.uploads import run_blocking
from modelryx.engineering_search.catalog_loader import active_scenario_catalog
from modelryx.services.ai_request_context import AIRequestContextMiddleware
from modelryx.services.storage import get_storage, work_root

settings = get_settings()
logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("modelryx")


@asynccontextmanager
async def lifespan(_: FastAPI):
    active_scenario_catalog()
    get_storage(settings)
    work_root(settings)
    await run_blocking(check_pool)
    yield


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.add_middleware(AIRequestContextMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(actions_router)
app.include_router(worker_health_router)
app.include_router(bom_analysis_router)
app.include_router(admin_router)
app.include_router(approval_delegations_router)
app.include_router(organization_router)
app.include_router(projects_router)
app.include_router(ai_router)
app.include_router(ai_capacity_router)
app.include_router(ai_feedback_router)
app.include_router(glossary_router)
app.include_router(classification_router)
app.include_router(index_generations_router)
app.include_router(assistant_router)
app.include_router(artifacts_router)
app.include_router(artifact_commits_router)
app.include_router(items_router)
app.include_router(item_number_templates_router)
app.include_router(knowledge_router)
app.include_router(mcp_router)
app.include_router(mcp_tokens_router)
app.include_router(metadata_router)
app.include_router(attachments_router)
app.include_router(parts_router)
app.include_router(personal_router)
app.include_router(assemblies_router)
app.include_router(bom_export_router)
app.include_router(checkouts_router)
app.include_router(duplicate_checks_router)
app.include_router(engineering_changes_router)
app.include_router(change_requests_router)
app.include_router(engineering_search_router)
app.include_router(item_import_router)
app.include_router(item_list_export_router)
app.include_router(previews_router)
app.include_router(part_data_router)
app.include_router(model_views_router)
app.include_router(model_notes_router)
app.include_router(clash_exceptions_router)
app.include_router(revision_approvals_router)
app.include_router(relationships_router)
app.include_router(revision_comparisons_router)
app.include_router(bundles_router)
app.include_router(cad_router)
app.include_router(cad_editing_router)
app.include_router(part_drafts_router)
app.include_router(sizes_router)
app.include_router(search_router)
app.include_router(staging_router)
app.include_router(staging_workflows_router)
app.include_router(validation_router)
app.include_router(notifications_router)
app.include_router(operations_router)
app.include_router(ui_views_router)

# Note: Web frontend runs separately in development (Vite dev server)
# For production with integrated frontend, mount static files here


# Security headers on every API response. The API serves JSON and files, never pages, so
# JSON gets a deny-all CSP; files keep their own headers. The web app host sets its own
# headers (docs/security/browser-sessions.md#web-app-host-headers).
API_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}
API_JSON_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


def apply_security_headers(request: Request, response) -> None:
    for name, value in API_SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    content_type = response.headers.get("content-type", "")
    if "json" in content_type:
        response.headers.setdefault("Content-Security-Policy", API_JSON_CSP)
    if request.url.path.startswith("/api/v1/auth/"):
        response.headers["Cache-Control"] = "no-store"
    if request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")


# The audit log stores at most 64 characters. A longer ID would make every audited change fail,
# including the one that locks an account after too many failed sign-ins.
_REQUEST_ID = re.compile(r"[A-Za-z0-9._:/=+-]{1,64}")


def _request_id(request: Request) -> str:
    """The caller's ``X-Request-ID`` if it is safe to store and log, otherwise a new one."""
    supplied = request.headers.get("X-Request-ID", "")
    return supplied if _REQUEST_ID.fullmatch(supplied) else str(uuid.uuid4())


@app.middleware("http")
async def request_context(request: Request, call_next):
    request_id = _request_id(request)
    request.state.request_id = request_id
    started = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("request_failed request_id=%s path=%s", request_id, request.url.path)
        raise
    response.headers["X-Request-ID"] = request_id
    apply_security_headers(request, response)
    logger.info(
        "request_complete request_id=%s method=%s path=%s status=%s duration_ms=%.2f",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        (time.monotonic() - started) * 1000,
    )
    return response


class HealthResponse(BaseModel):
    status: str


class DetailedHealthResponse(BaseModel):
    status: str
    database: str
    timestamp: str


class SessionResponse(BaseModel):
    subject: str
    display_name: str
    role: str  # Deprecated display label kept for older clients; never authorize on it.
    roles: list[str]
    permissions: list[str]
    can_manage_groups: bool


@app.get("/health/live", response_model=HealthResponse, tags=["health"])
def live() -> HealthResponse:
    return HealthResponse(status="ok")


@app.get("/health/ready", response_model=HealthResponse, tags=["health"])
def ready(db: Annotated[Session, Depends(get_db)]) -> HealthResponse | JSONResponse:
    try:
        installed = migrate.current_revision(db.connection())
    except Exception:
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    if installed != migrate.head_revision():
        # Not ready until `python -m modelryx.migrate` has brought the schema to this release.
        logger.warning(
            "readiness schema_revision=%s expected=%s", installed, migrate.head_revision()
        )
        return JSONResponse(status_code=503, content={"status": "schema_outdated"})
    return HealthResponse(status="ok")


@app.get("/health", response_model=DetailedHealthResponse, tags=["health"])
def health(db: Annotated[Session, Depends(get_db)]) -> DetailedHealthResponse | JSONResponse:
    """
    Aggregated health check endpoint.
    Returns detailed status of all system components.
    """
    import datetime
    
    database_status = "ok"
    try:
        db.execute(text("SELECT 1"))
    except Exception as e:
        logger.warning("health_check database_failed: %s", str(e))
        database_status = "error"
        return JSONResponse(
            status_code=503,
            content={
                "status": "degraded",
                "database": database_status,
                "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
            },
        )
    
    return DetailedHealthResponse(
        status="ok",
        database=database_status,
        timestamp=datetime.datetime.now(datetime.UTC).isoformat(),
    )


@app.get("/api/v1/session", response_model=SessionResponse, tags=["session"])
def session(principal: Annotated[Principal, Depends(current_principal)]) -> SessionResponse:
    return SessionResponse(
        subject=principal.subject,
        display_name=principal.display_name,
        role=legacy_role(principal.roles),
        roles=list(principal.roles),
        permissions=sorted(principal.permissions),
        can_manage_groups=principal.can("system.administer") or principal.can_manage_groups,
    )
