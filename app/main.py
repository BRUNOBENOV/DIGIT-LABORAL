from __future__ import annotations

import asyncio
import csv
import calendar
import hmac
import hashlib
import io
import gzip
import json
import math
import logging
import os
import re
import secrets
import uuid
import zipfile
from collections import Counter, OrderedDict
from decimal import Decimal
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, quote, urlencode

from PIL import Image, ImageChops, ImageOps

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from .static_assets import VersionedStaticFiles, static_asset_app
from fastapi.templating import Jinja2Templates
from sqlalchemy import String, case, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer, selectinload
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .ai_service import generate_assistance
from .auth import hash_password, verify_password
from .labor_calculator import amount as round_gs
from .labor_alerts import TEAM, anniversary_alerts, notification_scope, sync_labor_alerts
from .notification_inbox import inbox_context
from .labor_wage_rules import minimum_wage_for_period
from .salary_history import record_salary_change, salary_amount_on, salary_at, salary_for_period, salary_from_history
from .certificate_autofill import certificate_dossier_data, missing_contract_fields, has_pending_marker
from .notice_documents import saved_notice_dates, notice_date_defaults, is_notice_letter
from .pagination import Pagination, normalize_page_size
from .entity_selects import entity_choices, seed_choices
from .config import settings
from .database import Base, SessionLocal, apply_session_tenant_context, engine, postgres_rls_role_issues
from .document_export import (
    DOCUMENT_LABELS,
    ExportData,
    build_document_body,
    document_detail_table_data,
    document_signature_mode,
    document_receipt_mode,
    build_docx_bytes,
    build_pdf_bytes,
    contract_body_for_display,
    decode_metadata,
    encode_metadata,
    export_data_from_certificate,
    certificate_issuer_snapshot,
    certificate_issuer_data,
    format_date_long_es,
    safe_download_name,
)
from .period_coverage import build_annual_coverage, current_paraguay_date
from .paraguay_locations import PARAGUAY_CITIES, PARAGUAY_CITY_NAMES, PARAGUAY_DEPARTMENTS
from .models import (
    ActivationRequest,
    AIInteraction,
    Aguinaldo,
    AuditLog,
    Branch,
    BranchComplianceProfile,
    Company,
    CompanyBranding,
    CompanyComplianceProfile,
    CompanySection,
    ComplianceEvent,
    CompanyRequest,
    CalculationRecord,
    Document,
    Employee,
    EmployeeExit,
    FinalSettlement,
    MedicalExam,
    EmployeeEvent,
    EmployeeComplianceProfile,
    GeneratedCertificate,
    LaborArticle,
    LaborDeadline,
    LaborOperation,
    IntegrationBatch,
    IntegrationBatchItem,
    LaborParameter,
    Payroll,
    PayrollLine,
    PayrollComplianceDetail,
    SalaryImportDetail,
    PasswordResetToken,
    RequestAttachment,
    RequestComment,
    RequestWorkflow,
    Notification,
    NotificationDelivery,
    OfficialCertificateRecord,
    SalaryHistory,
    SecurityEvent,
    Studio,
    StudioPayment,
    User,
    UserSecurity,
    Vacation,
)
from .labor_operation_service import (
    OPERATION_LABELS,
    OPERATION_STATUSES,
    OPERATION_TYPES,
    operation_to_dict,
    validate_labor_operation,
)
from .medical_exam_service import (
    MEDICAL_EXAM_RESULTS,
    MEDICAL_EXAM_TYPES,
    MEDICAL_EXAM_WARNING_DAYS,
    generate_medical_exam_code,
    medical_exam_expiry_state,
    validate_medical_exam_fields,
)
from .notification_service import create_notification, dispatch_notification_outbox, send_notification_delivery
from .official_certificates import (
    OFFICIAL_CERTIFICATE_RESULTS,
    OFFICIAL_CERTIFICATE_STATUSES,
    OFFICIAL_CERTIFICATE_TYPES,
    days_until_expiry,
    default_expiry_date,
    official_certificate_state,
)
from .notification_worker import (
    sync_studio_reminders,
    create_due_official_certificate_notifications,
    create_due_request_notifications,
)
from .post_import_reactivation import reactivation_issue
from .employment_periods import historical_employment_periods, unified_employment_timeline

from .report_export import build_employee_report_pdf
from .report_center import REPORTS, REPORT_GROUPS, fetch_report, get_report, make_pdf, make_xlsx, report_sort_options, report_columns
from .backup_service import build_studio_export
from .seed import seed_database
from .labor_code_sync import (
    SOURCE_REGISTRY,
    article_sort_key,
    normalize_search,
    sync_labor_code,
)
from .legacy_employee_import import parse_legacy_employee_workbook, validate_legacy_employee_policy
from .historical_labor_context import (
    historical_vacation_page, historical_vacation_summary,
    historical_vacation_detail, historical_vacation_csv,
)
from .legacy_notice_import import (
    EVENT_TYPE as LEGACY_NOTICE_EVENT_TYPE, MAX_BYTES as LEGACY_NOTICE_MAX_BYTES,
    parse_legacy_notice_workbook, legacy_notice_preview, make_notice_event, legacy_notice_data,
)
from .historical_notice_context import (
    notice_history_summary, notice_history_detail, notice_history_page, notice_history_csv,
)
from .unified_labor_history import calculation_history_page, vacation_history_page, history_filter_params
from .legacy_salary_mov_import import EVENT_TYPE as LEGACY_MOV_EVENT_TYPE, historical_mov_detail
from .legacy_liq_import import EVENT_TYPE as LEGACY_LIQ_EVENT_TYPE, historical_liq_detail
from .legacy_notice_exceptions import list_notice_exceptions
from .legacy_vacation_import import (
    EVENT_TYPE as LEGACY_VACATION_EVENT_TYPE, MAX_BYTES as LEGACY_VACATION_MAX_BYTES,
    event_legacy_data, make_historical_vacation_event,
    parse_legacy_vacation_workbook, vacation_import_preview,
)
from .import_service import (
    ImportPreview,
    build_employee_template,
    load_preview,
    normalize_document_number,
    parse_employee_import,
    save_preview,
)
from .tenant_security import apply_postgres_rls
from .migration_service import migration_engine, run_migrations
from .observability import configure_logging, request_context_middleware
from .storage_service import storage
from .form_utils import OptionalQueryId, optional_int, optional_date, clean_text
from .compliance_deadlines import SALARIES, counts_by_company, deadline, projected
from .compliance_forms import (
    COMMUNICATION_GROUPS, ESTABLISHMENTS, HELP as COMMUNICATION_HELP, SCHEMAS, event_schema, field_values,
    stored_fields, supplemental_form, validation_issue, worker_issue,
)
from .compliance_service import (
    COMPLIANCE_STATUS_TRANSITIONS,
    INTEGRATION_BATCH_STATUS_TRANSITIONS,
    OFFICIAL_PORTALS,
    OFFICIAL_SOURCES,
    PENDING_COMPLIANCE_STATUSES,
    REI_EVENT_TYPES,
    REOP_EVENT_TYPES,
    REOP_PERMISSIONS_PORTAL,
    build_event_workbook,
    build_reop_annual_workbook,
    can_transition_compliance_status,
    company_profile_issues,
    create_compliance_event,
    ensure_compliance_event,
    register_batch,
    reop_permission_data,
    reop_permission_source_issue,
)
from .security_service import (
    build_totp_qr_svg,
    build_totp_secret,
    create_password_reset,
    get_or_create_security,
    is_locked,
    password_strength_error,
    record_failed_login,
    reset_login_failures,
    send_deadline_summary,
    send_password_reset_email,
    validate_password_reset,
    verify_totp,
)

BASE_DIR = Path(__file__).resolve().parent.parent
UPLOAD_DIR = BASE_DIR / "data" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
IMPORT_DIR = BASE_DIR / "data" / "imports"
IMPORT_DIR.mkdir(parents=True, exist_ok=True)
ALLOWED_UPLOAD_TYPES = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
MAX_UPLOAD_SIZE = settings.max_upload_size


def _trim_logo_margins(image: Image.Image) -> Image.Image:
    from .logo_presentation import trim_logo_margins

    return trim_logo_margins(image)


def smart_normalize_logo(content: bytes) -> tuple[bytes, str]:
    with Image.open(io.BytesIO(content)) as opened:
        if opened.width * opened.height > 25_000_000:
            raise ValueError("Logo exceeds pixel limit")
        image = ImageOps.exif_transpose(opened).convert("RGBA")
    image = _trim_logo_margins(image)
    target_box = (980, 280)
    canvas_size = (1100, 360)
    contained = ImageOps.contain(image, target_box, method=Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", canvas_size, (255, 255, 255, 0))
    offset = ((canvas.width - contained.width) // 2, (canvas.height - contained.height) // 2)
    canvas.alpha_composite(contained, offset)
    output = io.BytesIO()
    canvas.save(output, format="PNG", optimize=True)
    return output.getvalue(), "image/png"


def detect_logo_content_type(content: bytes) -> str | None:
    """Detect supported image types by file signature rather than browser MIME metadata."""
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


configure_logging(settings.json_logs)
logger = logging.getLogger("digit.main")


async def _periodic_notification_sweep() -> None:
    """Run reminder sweeps hourly while the web service process is awake."""
    await asyncio.sleep(60)
    while True:
        try:
            await asyncio.to_thread(create_due_request_notifications)
            await asyncio.to_thread(create_due_official_certificate_notifications)
            from .employee_exit_routes import sync_due_employee_exits_all_studios
            await asyncio.to_thread(sync_due_employee_exits_all_studios)
            await asyncio.to_thread(dispatch_notification_outbox)
        except Exception:
            logger.exception("Scheduled notification sweep failed")
        try:
            await asyncio.to_thread(sync_studio_reminders)
        except Exception:
            logger.exception("Labor reminder sweep failed")
        await asyncio.sleep(60 * 60)


@asynccontextmanager
async def lifespan(_: FastAPI):
    run_migrations()
    seed_database()
    if settings.rls_enabled:
        apply_postgres_rls(migration_engine)
    issues = settings.production_issues()
    issues.extend(postgres_rls_role_issues())
    if issues:
        logger.warning("Production readiness issues: %s", " | ".join(issues))
    reminder_task = asyncio.create_task(_periodic_notification_sweep())
    try:
        yield
    finally:
        reminder_task.cancel()
        try:
            await reminder_task
        except asyncio.CancelledError:
            pass


if settings.is_production and settings.secret_key == "cambiar-esta-clave-en-produccion":
    raise RuntimeError("DIGIT_SECRET_KEY debe configurarse con una clave segura en producción.")

class CSRFMiddleware:
    """Double-submit style session token validation for authenticated form posts."""

    def __init__(self, app):  # noqa: ANN001
        self.app = app

    async def __call__(self, scope, receive, send):  # noqa: ANN001
        if scope.get("type") != "http" or not settings.csrf_enabled:
            await self.app(scope, receive, send)
            return
        method = scope.get("method", "GET").upper()
        path = scope.get("path", "")
        protected = method in {"POST", "PUT", "PATCH", "DELETE"} and path not in {"/health", "/health/live", "/health/ready", "/internal/cron/notifications"}
        session = scope.get("session") or {}
        expected = session.get("csrf_token", "")
        if not protected:
            await self.app(scope, receive, send)
            return

        # Cap all POST bodies before buffering them for CSRF verification.
        # The previous fallback of None allowed unbounded memory use on routes
        # outside the calculator/import handlers.
        headers = {key.decode("latin1").lower(): value.decode("latin1") for key, value in scope.get("headers", [])}
        content_type = headers.get("content-type", "")
        if path == "/app/liquidaciones/conciliar-planilla":
            limit = 2 * 1024 * 1024 + 32768
        elif path in {"/app/liquidaciones/salarios/importar-reop/previsualizar", "/app/compliance/portal-reconciliation/importar-pdf"}:
            limit = 5 * 1024 * 1024 + 32768
        elif re.fullmatch(r"/app/liquidaciones/[0-9]+/reop-original", path):
            limit = 2 * 1024 * 1024 + 32768
        elif path.startswith("/herramientas/") or path.startswith("/app/liquidaciones/"):
            limit = 64000
        else:
            limit = max(settings.max_upload_size, settings.max_logo_size, 1024) + 256 * 1024
        content_length = headers.get("content-length", "")
        if content_length and (
            not content_length.isascii()
            or not content_length.isdigit()
            or len(content_length) > 20
            or int(content_length) > limit
        ):
            await Response("Formulario demasiado grande.", status_code=413)(scope, receive, send)
            return

        body_parts: list[bytes] = []
        body_size = 0
        more = True
        while more:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            if message.get("type") != "http.request":
                continue
            body_size += len(message.get("body", b""))
            if body_size > limit:
                await Response("Formulario demasiado grande.", status_code=413)(scope, receive, send)
                return
            body_parts.append(message.get("body", b""))
            more = message.get("more_body", False)
        body = b"".join(body_parts)
        supplied = headers.get("x-csrf-token", "")
        if not supplied and content_type.startswith("application/x-www-form-urlencoded"):
            parsed = parse_qs(body.decode("utf-8", errors="replace"))
            supplied = (parsed.get("csrf_token") or [""])[0]
        elif not supplied and content_type.startswith("multipart/form-data"):
            # Bind the token to its own multipart field. The previous expression
            # could cross the blank separator and match later binary file bytes;
            # compare_digest(str, str) then raised TypeError on non-ASCII bytes,
            # turning image uploads into HTTP 500 responses.
            match = re.search(
                rb'Content-Disposition:\s*form-data;\s*name="csrf_token"[^\r\n]*\r?\n\r?\n([A-Za-z0-9_-]{20,256})\r?\n',
                body,
            )
            if match:
                supplied = match.group(1).decode("ascii")
        expected_token = str(expected or "")
        supplied_token = str(supplied or "")
        if (
            not expected_token
            or not supplied_token
            or not expected_token.isascii()
            or not supplied_token.isascii()
            or not hmac.compare_digest(expected_token, supplied_token)
        ):
            response = Response("Solicitud rechazada por protección CSRF.", status_code=403)
            await response(scope, receive, send)
            return

        sent = False

        async def replay_receive():
            nonlocal sent
            if sent:
                # Replay the consumed body once, then preserve the server's
                # disconnect/backpressure channel. Repeating empty requests
                # starves StreamingResponse's ASGI <2.4 disconnect listener.
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay_receive, send)


try:
    _VERSION_FILE = Path(__file__).resolve().parents[1] / "VERSION"
    _DEFAULT_APP_VERSION = _VERSION_FILE.read_text(encoding="utf-8").strip() or "2.4.0"
except OSError:
    _DEFAULT_APP_VERSION = "2.4.0"
APP_VERSION = (os.getenv("DIGIT_APP_VERSION", _DEFAULT_APP_VERSION).strip() or _DEFAULT_APP_VERSION)
APP_COMMIT = os.getenv("RENDER_GIT_COMMIT", os.getenv("GITHUB_SHA", "")).strip()
APP_BUILD = APP_COMMIT[:7] if APP_COMMIT else "LOCAL"
APP_BRANCH = os.getenv("RENDER_GIT_BRANCH", os.getenv("GITHUB_REF_NAME", "")).strip() or "local"

app = FastAPI(title="Digit Laboral", version=APP_VERSION, lifespan=lifespan)
app.add_middleware(CSRFMiddleware)
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    same_site="lax",
    https_only=settings.secure_cookies,
    max_age=60 * 60 * 12,
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
app.middleware("http")(request_context_middleware)

@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self' 'unsafe-inline'; font-src 'self'; connect-src 'self'; frame-ancestors 'self'",
    )
    if settings.secure_cookies:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response
app.mount("/static", static_asset_app(VersionedStaticFiles(directory=str(BASE_DIR / "app" / "static"), version=APP_VERSION)), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    if request.url.path in {"/app/certificates", "/app/compliance/salary-import/export", "/app/compliance/portal-reconciliation/importar-pdf"} and "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"detail": "Revisá los datos del formulario: " + "; ".join(
            " → ".join(str(part) for part in error.get("loc", []) if part != "body") + ": " + error.get("msg", "Valor inválido")
            for error in exc.errors()
        )}, status_code=422)
    content_type = request.headers.get("content-type", "")
    is_form = content_type.startswith(("application/x-www-form-urlencoded", "multipart/form-data"))
    if is_form:
        messages = []
        for error in exc.errors():
            location = " → ".join(str(part) for part in error.get("loc", []) if part != "body")
            detail = error.get("msg", "Valor inválido")
            messages.append(f"{location}: {detail}" if location else detail)
        back = request.headers.get("referer", "")
        if not back.startswith(str(request.base_url)):
            back = "/app"
        body = templates.get_template("form_error.html").render(
            request=request, messages=messages, back=back, request_id=getattr(request.state, "request_id", "")
        )
        return HTMLResponse(body, status_code=422)
    return JSONResponse({"detail": exc.errors()}, status_code=422)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    location = (exc.headers or {}).get("Location")
    if location and 300 <= exc.status_code < 400:
        return RedirectResponse(location, status_code=exc.status_code)
    if request.url.path.startswith(("/health", "/api/certificates/", "/api/calculations/preaviso-proposal", "/api/employees/", "/api/companies/")) or request.url.path in {"/api/employees", "/api/companies"} or (
        (request.url.path in {"/app/certificates", "/app/compliance/salary-import/export", "/app/compliance/portal-reconciliation/importar-pdf"}
         or re.fullmatch(r"/app/calculations/\d+/status", request.url.path))
        and "application/json" in request.headers.get("accept", "")
    ):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
    body = templates.get_template("http_error.html").render(
        request=request,
        status_code=exc.status_code,
        detail=str(exc.detail or "No se pudo completar la solicitud."),
        request_id=getattr(request.state, "request_id", ""),
    )
    return HTMLResponse(body, status_code=exc.status_code, headers=exc.headers)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled application error", exc_info=exc)
    if request.url.path.startswith("/health"):
        return JSONResponse({"detail": "Internal server error"}, status_code=500)
    if request.url.path == "/app/compliance/portal-reconciliation/importar-pdf" and "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"detail": "No se pudo procesar la planilla. La incidencia quedó registrada.", "request_id": getattr(request.state, "request_id", "")}, status_code=500, headers={"Cache-Control":"no-store"})
    body = templates.get_template("http_error.html").render(
        request=request,
        status_code=500,
        detail="Ocurrió un error inesperado. La incidencia quedó registrada.",
        request_id=getattr(request.state, "request_id", ""),
    )
    return HTMLResponse(body, status_code=500)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def current_user(request: Request, db: Session) -> User | None:
    session_user_id = request.session.get("user_id")
    if not session_user_id:
        return None
    try:
        user_id = int(session_user_id)
    except (TypeError, ValueError):
        request.session.clear()
        return None

    # RLS must allow the signed-in user's row to be loaded before the user's
    # studio and role are known. The session cookie is signed by SessionMiddleware;
    # only the user ID is supplied at this stage, never a client-provided role.
    db.info["user_id"] = user_id
    db.info["user_role"] = ""
    db.info["studio_id"] = None
    db.info["is_superadmin"] = False
    apply_session_tenant_context(db)

    user = db.get(User, user_id)
    if not user:
        request.session.clear()
        return None
    security = get_or_create_security(db, user)
    session_version = int(request.session.get("security_version", 0) or 0)
    if session_version != security.session_version:
        request.session.clear()
        return None

    # Populate the remaining RLS context only after reading the canonical user
    # record from PostgreSQL, so tenant and role values cannot come from a form.
    db.info["studio_id"] = user.studio_id
    db.info["user_role"] = user.role
    db.info["is_superadmin"] = user.role == "superadmin"
    apply_session_tenant_context(db)
    return user


def require_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = current_user(request, db)
    if not user or not user.active:
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/login"})
    if user.role != "superadmin" and user.studio and (not user.studio.active or user.studio.payment_status != "Activo"):
        request.session.clear()
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/login?inactive=1"})
    return user


def require_roles(*roles: str):
    def dependency(user: User = Depends(require_user)) -> User:
        if user.role not in roles:
            raise HTTPException(403, "No tiene permiso para realizar esta acción.")
        return user

    return dependency


def company_ids_for_user(db: Session, user: User) -> list[int]:
    if user.role == "empresa":
        if not user.company_id or not user.studio_id:
            return []
        return list(db.scalars(select(Company.id).where(Company.id == user.company_id, Company.studio_id == user.studio_id)))
    if user.role == "abogado":
        if not user.id or not user.studio_id:
            return []
        return list(db.scalars(
            select(CompanyRequest.company_id)
            .join(RequestWorkflow, RequestWorkflow.request_id == CompanyRequest.id)
            .join(Company, Company.id == CompanyRequest.company_id)
            .where(
                Company.studio_id == user.studio_id,
                RequestWorkflow.assigned_user_id == user.id,
            )
            .distinct()
            .order_by(CompanyRequest.company_id)
        ))
    if user.studio_id:
        return list(db.scalars(select(Company.id).where(Company.studio_id == user.studio_id)))
    return []


def company_allowed(db: Session, user: User, company_id: int) -> Company:
    company = db.get(Company, company_id)
    if not company or company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Empresa no encontrada.")
    return company


def _ruc_digits(value: str | None) -> str:
    return re.sub(r"\D+", "", str(value or ""))


def ruc_check_digit(base_ruc: str) -> int:
    """Return the Paraguayan RUC verifier using the DNIT module-11 rule."""
    total = 0
    factor = 2
    for digit in reversed(base_ruc):
        total += int(digit) * factor
        factor = 2 if factor == 11 else factor + 1
    remainder = total % 11
    return 0 if remainder <= 1 else 11 - remainder


def normalize_company_ruc(value: str | None) -> str | None:
    """Normalize a Paraguayan RUC and verify its module-11 check digit.

    DNIT's SIFEN technical manual defines the RUC base field separately from
    its one-digit verifier. This local check validates the formula only; it
    does not query DNIT to confirm registration or current taxpayer status.
    """
    digits = _ruc_digits(value)
    if not 4 <= len(digits) <= 9:
        return None
    base_ruc, check_digit = digits[:-1], int(digits[-1])
    if not 3 <= len(base_ruc) <= 8 or ruc_check_digit(base_ruc) != check_digit:
        return None
    return f"{base_ruc}-{check_digit}"


def _company_profile(db: Session, company_id: int) -> CompanyComplianceProfile | None:
    return db.scalar(select(CompanyComplianceProfile).where(CompanyComplianceProfile.company_id == company_id))


def _company_api_record(db: Session, company: Company) -> dict:
    profile = _company_profile(db, company.id)
    updated_at = company.updated_at or company.created_at
    return {
        "id": company.id,
        "company_code": company.company_code,
        "legacy_code": company.legacy_code or "",
        "legacy_ruc": company.legacy_ruc or "",
        "legal_name": company.legal_name,
        "trade_name": company.trade_name or "",
        "owner_name": company.owner_name or "",
        "legal_representative": company.legal_representative or "",
        "address": company.address or "",
        "city": company.city or "",
        "department": profile.department if profile else "",
        "work_sector": company.work_sector or "",
        "work_location": company.work_location or "",
        "economic_activity": profile.economic_activity if profile else "",
        "phone": company.phone or "",
        "contact_name": company.contact_name or "",
        "email": company.email or "",
        "ips_employer_number": company.ips_employer_number or "",
        "mtess_employer_number": company.mtess_employer_number or "",
        "ruc": company.ruc or "",
        "legal_representative_document": profile.legal_representative_document if profile else "",
        "responsible_name": company.responsible_name or "",
        "notes": company.notes or "",
        "status": company.status or "Activa",
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


def _validate_company_payload(db: Session, payload: dict, existing: Company | None = None) -> dict:
    profile = _company_profile(db, existing.id) if existing else None
    raw_code = payload.get("company_code")
    if raw_code in (None, "") and existing:
        raw_code = existing.company_code
    try:
        company_code = int(str(raw_code).strip())
    except (TypeError, ValueError):
        raise HTTPException(422, "El Código Empresa es obligatorio y debe ser numérico.")
    if company_code <= 0 or company_code > 2_147_483_647:
        raise HTTPException(422, "El Código Empresa debe ser un entero positivo.")

    legal_name = str(payload.get("legal_name", existing.legal_name if existing else "") or "").strip()
    if not legal_name:
        raise HTTPException(422, "El nombre de la empresa es obligatorio.")
    if len(legal_name) > 200:
        raise HTTPException(422, "El nombre de la empresa no puede superar los 200 caracteres.")

    raw_ruc = payload.get("ruc", existing.ruc if existing else "")
    if raw_ruc in (None, "") and existing:
        raw_ruc = existing.ruc
    ruc = normalize_company_ruc(str(raw_ruc or ""))
    if not ruc and existing and _ruc_digits(str(raw_ruc or "")) == _ruc_digits(existing.ruc):
        # Legacy records were not all digit-verified. Let users edit other fields
        # without forcing an unverified historical RUC to change.
        ruc = existing.ruc
    if not ruc:
        raise HTTPException(
            422,
            "El RUC debe tener entre 3 y 8 dígitos base y un dígito verificador válido (módulo 11).",
        )

    city = str(payload.get("city", existing.city if existing else "Ciudad del Este") or "").strip()
    if city and city not in PARAGUAY_CITY_NAMES and not (existing and city == existing.city):
        raise HTTPException(422, "Seleccioná una ciudad de la lista de localidades paraguayas.")
    department = str(payload.get("department", profile.department if profile else "") or "").strip()
    if department and department not in PARAGUAY_DEPARTMENTS and not (profile and department == profile.department):
        raise HTTPException(422, "Seleccioná un departamento válido de Paraguay.")
    if city and department and not any(
        item["name"] == city and item["department"] == department for item in PARAGUAY_CITIES
    ):
        if not (existing and profile and city == existing.city and department == profile.department):
            raise HTTPException(422, "La ciudad seleccionada no corresponde al departamento indicado.")

    ips = re.sub(r"[\s.-]+", "", str(payload.get("ips_employer_number", existing.ips_employer_number if existing else "") or ""))
    mjt = re.sub(r"[\s.-]+", "", str(payload.get("mtess_employer_number", existing.mtess_employer_number if existing else "") or ""))
    ci = re.sub(r"[\s.-]+", "", str(payload.get("legal_representative_document", profile.legal_representative_document if profile else "") or ""))
    if ips and not ips.isdigit():
        raise HTTPException(422, "El número patronal IPS debe contener solamente dígitos.")
    if mjt and not mjt.isdigit():
        raise HTTPException(422, "El número patronal MJT debe contener solamente dígitos.")
    if ci and not ci.isdigit():
        raise HTTPException(422, "El número de C.I. debe contener solamente dígitos.")

    values = {
        "company_code": company_code,
        "legal_name": legal_name,
        "trade_name": str(payload.get("trade_name", existing.trade_name if existing else "") or "").strip(),
        "owner_name": str(payload.get("owner_name", existing.owner_name if existing else "") or "").strip(),
        "legal_representative": str(payload.get("legal_representative", existing.legal_representative if existing else "") or "").strip(),
        "address": str(payload.get("address", existing.address if existing else "") or "").strip(),
        "city": city,
        "department": department,
        "work_sector": str(payload.get("work_sector", existing.work_sector if existing else "") or "").strip(),
        "work_location": str(payload.get("work_location", existing.work_location if existing else "") or "").strip(),
        "economic_activity": str(payload.get("economic_activity", profile.economic_activity if profile else "") or "").strip(),
        "phone": str(payload.get("phone", existing.phone if existing else "") or "").strip(),
        "contact_name": str(payload.get("contact_name", existing.contact_name if existing else "") or "").strip(),
        "email": str(payload.get("email", existing.email if existing else "") or "").strip(),
        "ips_employer_number": ips,
        "mtess_employer_number": mjt,
        "ruc": ruc,
        "legal_representative_document": ci,
        "responsible_name": str(payload.get("responsible_name", existing.responsible_name if existing else "Sin asignar") or "Sin asignar").strip(),
        "notes": str(payload.get("notes", existing.notes if existing else "") or "").strip(),
    }
    limits = {
        "trade_name": 160, "owner_name": 180, "legal_representative": 180, "address": 240,
        "work_sector": 160, "work_location": 180, "economic_activity": 220,
        "phone": 60, "contact_name": 180, "email": 180, "ips_employer_number": 80,
        "mtess_employer_number": 80, "legal_representative_document": 40, "responsible_name": 160,
    }
    for field, maximum in limits.items():
        if len(values[field]) > maximum:
            raise HTTPException(422, f"El campo {field.replace('_', ' ')} supera el máximo de {maximum} caracteres.")
    return values


def _check_company_uniqueness(db: Session, studio_id: int, values: dict, exclude_id: int | None = None) -> None:
    code_query = select(Company.id).where(
        Company.studio_id == studio_id, Company.company_code == values["company_code"]
    )
    if exclude_id is not None:
        code_query = code_query.where(Company.id != exclude_id)
    if db.scalar(code_query) is not None:
        raise HTTPException(409, "El Código Empresa ya existe dentro de este estudio.")

    new_ruc_digits = _ruc_digits(values["ruc"])
    if new_ruc_digits:
        existing_companies = db.execute(select(Company.id, Company.ruc).where(Company.studio_id == studio_id))
        for current in existing_companies:
            if exclude_id is not None and current.id == exclude_id:
                continue
            if _ruc_digits(current.ruc) == new_ruc_digits:
                raise HTTPException(409, "Ya existe una empresa con ese RUC dentro del estudio.")


def _apply_company_payload(db: Session, company: Company, values: dict) -> None:
    for field in (
        "company_code", "legal_name", "trade_name", "owner_name", "legal_representative", "address",
        "city", "work_sector", "work_location", "phone", "contact_name", "email",
        "ips_employer_number", "mtess_employer_number", "ruc", "responsible_name", "notes",
    ):
        setattr(company, field, values[field])
    company.updated_at = datetime.now(UTC)
    profile = _company_profile(db, company.id)
    if profile is None:
        profile = CompanyComplianceProfile(company_id=company.id)
        db.add(profile)
    profile.department = values["department"]
    profile.economic_activity = values["economic_activity"]
    profile.legal_representative_document = values["legal_representative_document"]


def _employee_profile(db: Session, employee_id: int) -> EmployeeComplianceProfile | None:
    return db.scalar(
        select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id == employee_id)
    )


def _next_employee_code(db: Session, company_id: int) -> int:
    """Choose a readable legajo number scoped to one company; the DB constraint resolves races."""
    return int(db.scalar(
        select(func.max(Employee.employee_code)).where(Employee.company_id == company_id)
    ) or 0) + 1


def _employee_api_record(db: Session, employee: Employee) -> dict:
    profile = _employee_profile(db, employee.id)
    return {
        "id": employee.id,
        "employee_code": employee.employee_code,
        "company_id": employee.company_id,
        "company_name": employee.company.legal_name if employee.company else "",
        "branch_id": employee.branch_id,
        "branch_name": employee.branch.name if employee.branch else "",
        "section_id": employee.section_id,
        "section_name": employee.section.name if employee.section else "",
        "full_name": employee.full_name or "",
        "document_number": employee.document_number or "",
        "birth_date": employee.birth_date.isoformat() if employee.birth_date else None,
        "marital_status": profile.marital_status if profile else "",
        "nationality": profile.nationality if profile else "Paraguaya",
        "position": employee.position or "",
        "position_category": profile.position_category if profile else "",
        "admission_date": employee.admission_date.isoformat() if employee.admission_date else None,
        "termination_date": employee.termination_date.isoformat() if employee.termination_date else None,
        "contract_type": employee.contract_type or "Tiempo indefinido",
        "payment_frequency": employee.payment_frequency or "Mensual",
        "base_salary": int(employee.base_salary or 0),
        "ips_contributor": bool(employee.ips_contributor),
        "salary_type": profile.salary_type if profile else employee.payment_frequency or "Mensual",
        "work_schedule": profile.work_schedule if profile else "",
        "shift": profile.shift if profile else "Diurno",
        "weekly_hours": int(profile.weekly_hours if profile else 48),
        "daily_hours": int(profile.daily_hours if profile else 8),
        "ips_number": profile.ips_number if profile else "",
        "email": employee.email or "",
        "phone": employee.phone or "",
        "address": employee.address or "",
        "status": employee.status or "Activo",
        "notes": employee.notes or "",
        "created_at": employee.created_at.isoformat() if employee.created_at else None,
        "updated_at": employee.updated_at.isoformat() if employee.updated_at else None,
        "updated_by": employee.updated_by or "",
    }


def _validate_employee_payload(
    db: Session, payload: dict, existing: Employee | None = None
) -> dict:
    company_id = optional_int(payload.get("company_id"), field="empresa")
    if not company_id:
        raise HTTPException(422, "Seleccioná la empresa del funcionario.")
    company = db.get(Company, company_id)
    if not company or company.status == "Archivada":
        raise HTTPException(404, "La empresa seleccionada no está disponible.")

    raw_code = payload.get("employee_code", existing.employee_code if existing else None)
    if raw_code in (None, "") and existing:
        raw_code = existing.employee_code
    # New records and legacy records without a code use the same company sequence.
    # Explicit codes remain supported for existing integrations.
    if raw_code is None or (isinstance(raw_code, str) and not raw_code.strip()):
        raw_code = _next_employee_code(db, company_id)
    try:
        employee_code = int(str(raw_code).strip())
    except (TypeError, ValueError):
        raise HTTPException(422, "El Código Legajo debe ser numérico.")
    if employee_code <= 0 or employee_code > 2_147_483_647:
        raise HTTPException(422, "El Código Legajo debe ser un entero positivo.")

    full_name = clean_text(payload.get("full_name", existing.full_name if existing else ""), max_length=180)
    if not full_name:
        raise HTTPException(422, "El nombre completo del funcionario es obligatorio.")
    if len(full_name) > 180:
        raise HTTPException(422, "El nombre completo no puede superar los 180 caracteres.")

    document_number = normalize_document_number(
        str(payload.get("document_number", existing.document_number if existing else "") or "")
    )
    if not document_number:
        raise HTTPException(422, "La cédula o documento del funcionario es obligatorio.")
    if len(document_number) > 40:
        raise HTTPException(422, "La cédula no puede superar los 40 caracteres.")

    position = clean_text(payload.get("position", existing.position if existing else ""), max_length=140)
    if not position:
        raise HTTPException(422, "El cargo es obligatorio.")

    admission_raw = payload.get("admission_date", existing.admission_date if existing else None)
    admission_date = optional_date(admission_raw, field="fecha de ingreso")
    if not admission_date:
        raise HTTPException(422, "La fecha de ingreso es obligatoria y debe ser válida.")

    birth_date = optional_date(
        payload.get("birth_date", existing.birth_date if existing else None),
        field="fecha de nacimiento",
    )
    if birth_date and (birth_date >= admission_date or birth_date > date.today()):
        raise HTTPException(422, "La fecha de nacimiento debe ser anterior al ingreso y no puede ser futura.")

    termination_date = optional_date(
        payload.get("termination_date", existing.termination_date if existing else None),
        field="fecha de egreso",
    )
    if termination_date and termination_date < admission_date:
        raise HTTPException(422, "La fecha de egreso no puede ser anterior a la fecha de ingreso.")

    status_value = clean_text(payload.get("status", existing.status if existing else "Activo"), max_length=30)
    # Employment status and exit date are managed only by the separate exit workflow.
    # Regular edits must not re-activate a worker or erase a scheduled exit.
    if existing:
        if status_value != existing.status:
            raise HTTPException(409, "No se puede modificar el estado laboral desde Editar. Usá Registrar Egreso o Archivo.")
        if termination_date != existing.termination_date:
            raise HTTPException(409, "La fecha de egreso solo se modifica mediante el procedimiento de egreso.")
    elif status_value != "Activo":
        raise HTTPException(422, "Los legajos nuevos se registran como activos. La importación histórica utiliza un flujo independiente.")

    base_salary_raw = payload.get("base_salary", existing.base_salary if existing else None)
    if base_salary_raw in (None, ""):
        raise HTTPException(422, "El salario convenido es obligatorio.")
    try:
        base_salary = int(str(base_salary_raw).strip())
    except (TypeError, ValueError):
        raise HTTPException(422, "El salario convenido debe ser un número entero en guaraníes.")
    if not 0 <= base_salary <= 2_147_483_647:
        raise HTTPException(422, "El salario convenido debe estar entre 0 y 2.147.483.647 guaraníes.")
    if existing and base_salary != int(existing.base_salary or 0):
        raise HTTPException(409, "Usá Cambiar salario desde el legajo o una solicitud salarial aprobada.")

    contract_type = clean_text(
        payload.get("contract_type", existing.contract_type if existing else "Tiempo indefinido"),
        max_length=80,
    ) or "Tiempo indefinido"
    payment_frequency = clean_text(
        payload.get("payment_frequency", existing.payment_frequency if existing else "Mensual"),
        max_length=40,
    ) or "Mensual"

    def parse_fk(name: str, old_value: int | None = None) -> int | None:
        raw = payload.get(name, old_value)
        value = optional_int(raw, field=name) if raw not in (None, "") else None
        if value is not None and value <= 0:
            raise HTTPException(422, f"El campo {name} debe ser positivo.")
        return value

    branch_id = parse_fk("branch_id", existing.branch_id if existing else None)
    if branch_id is not None:
        branch = db.get(Branch, branch_id)
        if (
            not branch
            or branch.company_id != company_id
            or (not branch.active and not (existing and existing.branch_id == branch_id))
        ):
            raise HTTPException(422, "La sucursal debe pertenecer a la empresa seleccionada y estar activa.")

    section_id = parse_fk("section_id", existing.section_id if existing else None)
    if section_id is not None:
        section = db.get(CompanySection, section_id)
        if (
            not section
            or section.company_id != company_id
            or (not section.active and not (existing and existing.section_id == section_id))
        ):
            raise HTTPException(422, "La sección debe pertenecer a la empresa seleccionada y estar activa.")

    email = clean_text(payload.get("email", existing.email if existing else ""), max_length=180)
    if email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise HTTPException(422, "El correo electrónico no tiene un formato válido.")

    def boolean_value(value, default=False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"1", "true", "on", "yes", "si", "sí"}

    profile = _employee_profile(db, existing.id) if existing else None
    weekly_hours_raw = payload.get("weekly_hours", profile.weekly_hours if profile else 48)
    try:
        weekly_hours = int(weekly_hours_raw or 48)
    except (TypeError, ValueError):
        raise HTTPException(422, "Las horas semanales deben ser un número entero.")
    if not 1 <= weekly_hours <= 96:
        raise HTTPException(422, "Las horas semanales deben estar entre 1 y 96.")
    daily_hours_raw = payload.get("daily_hours", profile.daily_hours if profile else 8)
    try:
        daily_hours = int(daily_hours_raw or 8)
    except (TypeError, ValueError):
        raise HTTPException(422, "Las horas diarias deben ser un número entero.")
    if not 1 <= daily_hours <= 24:
        raise HTTPException(422, "Las horas diarias deben estar entre 1 y 24.")
    ips_number = re.sub(
        r"[\s.-]+", "",
        str(payload.get("ips_number", profile.ips_number if profile else "") or "")
    )
    if len(ips_number) > 80:
        raise HTTPException(422, "El número IPS del funcionario supera el máximo admitido.")
    if ips_number and not ips_number.isdigit():
        raise HTTPException(422, "El número IPS del funcionario debe contener solamente dígitos.")

    values = {
        "employee_code": employee_code,
        "company_id": company_id,
        "branch_id": branch_id,
        "section_id": section_id,
        "full_name": full_name,
        "document_number": document_number,
        "birth_date": birth_date,
        "position": position,
        "admission_date": admission_date,
        "termination_date": termination_date,
        "contract_type": contract_type,
        "payment_frequency": payment_frequency,
        "base_salary": base_salary,
        "ips_contributor": boolean_value(
            payload.get("ips_contributor"), existing.ips_contributor if existing else True
        ),
        "email": email,
        "phone": clean_text(payload.get("phone", existing.phone if existing else ""), max_length=60),
        "address": clean_text(payload.get("address", existing.address if existing else ""), max_length=240),
        "status": status_value,
        "notes": clean_text(payload.get("notes", existing.notes if existing else ""), max_length=5000),
        "nationality": clean_text(
            payload.get("nationality", profile.nationality if profile else "Paraguaya"), max_length=80
        ) or "Paraguaya",
        "marital_status": clean_text(
            payload.get("marital_status", profile.marital_status if profile else ""), max_length=40
        ),
        "position_category": clean_text(
            payload.get("position_category", profile.position_category if profile else ""), max_length=100
        ),
        "work_schedule": clean_text(
            payload.get("work_schedule", profile.work_schedule if profile else ""), max_length=120
        ),
        "shift": clean_text(payload.get("shift", profile.shift if profile else "Diurno"), max_length=60) or "Diurno",
        "weekly_hours": weekly_hours,
        "daily_hours": daily_hours,
        "ips_number": ips_number,
        "salary_type": clean_text(
            payload.get("salary_type", profile.salary_type if profile else payment_frequency), max_length=40
        ) or payment_frequency,
    }
    if len(values["phone"]) > 60 or len(values["address"]) > 240:
        raise HTTPException(422, "Revisá el largo del teléfono o la dirección.")
    return values


def _check_employee_uniqueness(
    db: Session, values: dict, exclude_id: int | None = None
) -> None:
    code_query = select(Employee.id).where(
        Employee.company_id == values["company_id"],
        Employee.employee_code == values["employee_code"],
    )
    document_query = select(Employee.document_number).where(Employee.company_id == values["company_id"])
    if exclude_id is not None:
        code_query = code_query.where(Employee.id != exclude_id)
        document_query = document_query.where(Employee.id != exclude_id)
    if db.scalar(code_query) is not None:
        raise HTTPException(409, "Ese Código Legajo ya existe dentro de la empresa.")
    normalized_document = values["document_number"]
    for current in db.scalars(document_query):
        if normalize_document_number(current) == normalized_document:
            raise HTTPException(409, "Ya existe un funcionario con esa cédula dentro de la empresa.")


def _apply_employee_payload(
    db: Session, employee: Employee, values: dict, user: User
) -> None:
    for field in (
        "employee_code", "branch_id", "section_id", "full_name", "document_number",
        "birth_date", "position", "admission_date", "termination_date", "contract_type",
        "payment_frequency", "base_salary", "ips_contributor", "email", "phone", "address",
        "status", "notes",
    ):
        setattr(employee, field, values[field])
    employee.updated_at = datetime.now(UTC)
    employee.updated_by = user.email
    profile = _employee_profile(db, employee.id)
    if profile is None:
        profile = EmployeeComplianceProfile(employee_id=employee.id)
        db.add(profile)
    profile.nationality = values["nationality"]
    profile.marital_status = values["marital_status"]
    profile.position_category = values["position_category"]
    profile.work_schedule = values["work_schedule"]
    profile.shift = values["shift"]
    profile.weekly_hours = values["weekly_hours"]
    profile.daily_hours = values["daily_hours"]
    profile.ips_number = values["ips_number"]
    profile.salary_type = values["salary_type"]


def _employee_for_edit(db: Session, user: User, employee_id: int) -> Employee:
    employee = db.scalar(select(Employee).where(
        Employee.id == employee_id,
        Employee.company_id.in_(company_ids_for_user(db, user)),
        Employee.status != "Archivado",
    ).with_for_update())
    if employee is None:
        raise HTTPException(404, "Funcionario no encontrado.")
    return employee


def _apply_employee_edit(db: Session, employee: Employee, values: dict, user: User) -> None:
    old_code = employee.employee_code
    old_admission = employee.admission_date
    if values["admission_date"] != old_admission:
        from .employment_period_service import periods_for_employee
        if periods_for_employee(db, employee.id):
            raise HTTPException(409, "El legajo tiene períodos laborales registrados. No se puede alterar el ingreso desde Editar ficha.")
    _apply_employee_payload(db, employee, values, user)
    detail = f"Legajo {old_code} → {employee.employee_code}; {employee.full_name}"
    if old_admission != employee.admission_date:
        correction = f"Fecha de ingreso del {old_admission:%d/%m/%Y} al {employee.admission_date:%d/%m/%Y}."
        add_employee_event(
            db, employee, user, "Corrección administrativa", "Fecha de ingreso actualizada",
            correction, current_paraguay_date(),
        )
        detail = f"{detail}. {correction}"
    else:
        add_employee_event(db, employee, user, "Actualización", "Datos del funcionario actualizados")
    write_audit(db, user, "editar", "funcionario", str(employee.id), detail)


async def _json_object(request: Request) -> dict:
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(400, "El cuerpo de la solicitud debe ser JSON válido.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(422, "El cuerpo JSON debe ser un objeto.")
    return payload


def default_labor_context(
    request: Request,
    db: Session,
    user: User,
    allowed_company_ids: list[int],
    company_id: int | None,
    employee_id: int | None,
) -> tuple[int | None, int | None]:
    """Validate only the selectors submitted inside this module; do not carry them elsewhere."""
    if employee_id is not None:
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id not in allowed_company_ids:
            raise HTTPException(404, "Funcionario no encontrado en tu espacio de trabajo.")
        if company_id is not None and employee.company_id != company_id:
            raise HTTPException(400, "El funcionario no pertenece a la empresa seleccionada.")
        company_id = employee.company_id
    if company_id is not None and company_id not in allowed_company_ids:
        raise HTTPException(404, "Empresa no encontrada.")
    if user.role == "empresa":
        if user.company_id not in allowed_company_ids:
            raise HTTPException(403, "La cuenta no tiene una empresa asignada.")
        if company_id is not None and company_id != user.company_id:
            raise HTTPException(403, "No podés consultar otra empresa.")
        company_id = user.company_id
    return company_id, employee_id


def write_audit(db: Session, user: User, action: str, entity: str, entity_id: str = "", detail: str = "") -> None:
    db.add(
        AuditLog(
            studio_id=user.studio_id,
            user_email=user.email,
            action=action,
            entity=entity,
            entity_id=entity_id,
            detail=detail,
        )
    )


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return (forwarded or (request.client.host if request.client else ""))[:80]


def use_privileged_auth_context(db: Session) -> None:
    """Allow trusted pre-authentication/startup operations under PostgreSQL RLS."""
    db.info["user_id"] = None
    db.info["user_role"] = "superadmin"
    db.info["studio_id"] = None
    db.info["is_superadmin"] = True
    apply_session_tenant_context(db)


def security_rate_limited(
    db: Session, request: Request, *, event_types: tuple[str, ...], limit: int, minutes: int, failures_only: bool = False
) -> bool:
    cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
    conditions = [
        SecurityEvent.ip_address == client_ip(request),
        SecurityEvent.event_type.in_(event_types),
        SecurityEvent.created_at >= cutoff,
    ]
    if failures_only:
        conditions.append(SecurityEvent.success.is_(False))
    count = db.scalar(select(func.count(SecurityEvent.id)).where(*conditions)) or 0
    return count >= limit


def write_security_event(
    db: Session, request: Request, event_type: str, success: bool,
    *, user: User | None = None, email: str = "", detail: str = "",
) -> None:
    db.add(
        SecurityEvent(
            studio_id=user.studio_id if user else None,
            user_id=user.id if user else None,
            email=(user.email if user else email).strip().lower()[:180],
            event_type=event_type[:80],
            success=success,
            ip_address=client_ip(request),
            user_agent=request.headers.get("user-agent", "")[:300],
            detail=detail[:1000],
        )
    )


def establish_session(request: Request, user: User, security: UserSecurity) -> None:
    request.session.clear()
    request.session["user_id"] = user.id
    request.session["security_version"] = security.session_version


def add_employee_event(
    db: Session, employee: Employee, user: User, event_type: str, title: str,
    detail: str = "", effective_date: date | None = None, amount: int | None = None,
) -> EmployeeEvent:
    event = EmployeeEvent(
        employee_id=employee.id,
        event_type=event_type,
        title=title,
        detail=detail,
        effective_date=effective_date or date.today(),
        amount=amount,
        created_by=user.email,
    )
    db.add(event)
    return event


def render(request: Request, template: str, db: Session, user: User | None = None, **context):
    csrf_token = request.session.get("csrf_token")
    if not csrf_token:
        csrf_token = secrets.token_urlsafe(32)
        request.session["csrf_token"] = csrf_token
    data = {
        "request": request,
        "csrf_token": csrf_token,
        "user": user,
        "active_path": request.url.path,
        "today": date.today(),
        "environment": settings.environment,
        "notification_unread_count": 0,
        **context,
        "app_version": APP_VERSION,
        "app_build": APP_BUILD,
        "app_commit": APP_COMMIT,
        "app_branch": APP_BRANCH,
    }
    if user and user.role != "superadmin":
        data["notification_unread_count"] = db.scalar(
            select(func.count(Notification.id)).where(
                *notification_scope(user),
                Notification.read_at.is_(None),
            )
        ) or 0
    if user and user.studio_id:
        data["studio"] = db.get(Studio, user.studio_id)
    return templates.TemplateResponse(request=request, name=template, context=data)


def format_gs(value: int | float | None) -> str:
    return f"{(value or 0):,.0f}".replace(",", ".")


def format_date(value: date | datetime | None) -> str:
    if not value:
        return "—"
    return value.strftime("%d/%m/%Y")


templates.env.filters["gs"] = format_gs
templates.env.filters["entity_choices"] = entity_choices
templates.env.filters["fecha"] = format_date

CERTIFICATE_TYPES = DOCUMENT_LABELS

templates.env.filters["fecha_larga"] = format_date_long_es


def build_certificate_body(
    document_type: str,
    company_name: str,
    employee_name: str,
    employee_document: str,
    position: str,
    admission_date: date | None,
    salary: int,
    observations: str,
) -> tuple[str, str]:
    """Compatibilidad con versiones anteriores y pruebas existentes."""
    return build_document_body(
        document_type,
        company_name=company_name,
        employee_name=employee_name,
        employee_document=employee_document,
        position=position,
        admission_date=admission_date,
        salary=salary,
        issue_date=date.today(),
        city="Ciudad del Este",
        metadata={"notes": observations},
    )

def get_parameter(db: Session, key: str, default: float = 0) -> float:
    parameter = db.scalar(select(LaborParameter).where(LaborParameter.key == key, LaborParameter.active.is_(True)))
    return float(parameter.value) if parameter else default


def safe_filename(name: str) -> str:
    base = Path(name).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return cleaned[:180] or "archivo"


def recalculate_payroll(db: Session, payroll: Payroll) -> None:
    lines = list(db.scalars(select(PayrollLine).where(PayrollLine.payroll_id == payroll.id)))
    payroll.total_gross = sum(x.gross for x in lines)
    payroll.total_ips_employee = sum(x.ips_employee for x in lines)
    payroll.total_discounts = sum(x.total_discounts for x in lines)
    payroll.total_net = sum(x.net for x in lines)


def json_dict(raw: str | None) -> dict:
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def get_or_create_branding(db: Session, company: Company) -> CompanyBranding:
    branding = db.scalar(select(CompanyBranding).where(CompanyBranding.company_id == company.id))
    if branding:
        return branding
    branding = CompanyBranding(
        company_id=company.id,
        signature_name=company.legal_representative or company.responsible_name or "",
        document_prefix=re.sub(r"[^A-Za-z0-9]", "", (company.trade_name or company.legal_name)[:3]).upper() or "DL",
    )
    db.add(branding)
    db.flush()
    return branding


def company_completeness(company: Company, branding: CompanyBranding | None, *,
                         branding_summary: tuple[bool, bool] | None = None) -> tuple[int, list[str]]:
    logo_present, signature_present = branding_summary if branding_summary is not None else (
        bool(branding and branding.logo_bytes), bool(branding and branding.signature_name)
    )
    fields = {
        "RUC": company.ruc,
        "dirección": company.address,
        "teléfono": company.phone,
        "correo": company.email,
        "representante legal": company.legal_representative,
        "número patronal IPS": company.ips_employer_number,
        "registro MTESS": company.mtess_employer_number,
        "logo": logo_present,
        "firma autorizada": signature_present,
    }
    missing = [label for label, value in fields.items() if not value]
    score = round((len(fields) - len(missing)) * 100 / len(fields))
    return score, missing


def calculate_values(
    *,
    calculation_type: str,
    ips_rate: float,
    gross: int = 0,
    other_income: int = 0,
    other_discount: int = 0,
    ips_base: int | None = None,
    apply_ips: bool = True,
    salary: int = 0,
    monthly_hours: float = 240,
    hours_quantity: float = 0,
    multiplier: float = 1,
    total_remunerations: int = 0,
    days: float = 0,
    reference_period: str = "",
    minimum_salary: int | None = None,
) -> tuple[dict, dict, int]:
    """Calculate legacy-module results without silently normalizing invalid input.

    Vacation uses a date-specific official monthly minimum resolved by the
    caller. Unknown or uncovered historical wage scales fail closed.
    """
    def whole_amount(name, value, *, nullable=False):
        if value is None and nullable:
            return None
        try:
            parsed = Decimal(str(0 if value is None else value))
        except (ValueError, TypeError, ArithmeticError):
            raise HTTPException(422, f"Revisá {name}: ingresá un importe entero válido.")
        if (
            not parsed.is_finite()
            or parsed < 0
            or parsed > Decimal("100000000000")
            or parsed != parsed.to_integral_value()
        ):
            raise HTTPException(422, f"Revisá {name}: el importe debe ser un entero entre 0 y 100.000.000.000.")
        return int(parsed)

    def finite_number(name, value, *, strictly_positive=False):
        try:
            parsed = Decimal(str(value))
        except (ValueError, TypeError, ArithmeticError):
            raise HTTPException(422, f"Revisá {name}: ingresá un número válido.")
        if not parsed.is_finite() or parsed < 0 or parsed > Decimal("100000000000"):
            raise HTTPException(422, f"Revisá {name}: el valor debe ser finito y no negativo.")
        if strictly_positive and parsed <= 0:
            raise HTTPException(422, f"{name} debe ser mayor que cero.")
        return parsed

    amounts = {
        "gross": whole_amount("haberes", gross),
        "other_income": whole_amount("otros ingresos", other_income),
        "other_discount": whole_amount("otros descuentos", other_discount),
        "ips_base": whole_amount("base IPS", ips_base, nullable=True),
        "salary": whole_amount("salario", salary),
        "total_remunerations": whole_amount("remuneraciones computables", total_remunerations),
        "minimum_salary": whole_amount("salario mínimo aplicable", minimum_salary, nullable=True),
    }
    monthly_hours_value = finite_number("horas mensuales", monthly_hours, strictly_positive=True)
    hours_quantity_value = finite_number("cantidad de horas", hours_quantity)
    multiplier_value = finite_number("multiplicador", multiplier, strictly_positive=True)
    days_value = finite_number("días", days)

    try:
        rate = Decimal(str(ips_rate))
    except (ValueError, TypeError, ArithmeticError):
        raise HTTPException(422, "La tasa IPS debe ser un número válido.")
    if not rate.is_finite() or rate < 0 or rate > 100:
        raise HTTPException(422, "La tasa IPS debe estar entre 0 y 100.")

    inputs = {
        **amounts,
        "monthly_hours": float(monthly_hours_value),
        "hours_quantity": float(hours_quantity_value),
        "multiplier": float(multiplier_value),
        "days": float(days_value),
        "apply_ips": bool(apply_ips),
        "ips_rate": float(rate),
        "reference_period": str(reference_period or "").strip()[:20],
    }
    if calculation_type == "salary":
        computable = amounts["gross"] + amounts["other_income"]
        effective_ips_base = amounts["ips_base"] if amounts["ips_base"] is not None else computable
        ips = round_gs(Decimal(effective_ips_base) * rate / Decimal("100")) if inputs["apply_ips"] else 0
        discounts = ips + amounts["other_discount"]
        if discounts > computable:
            raise HTTPException(422, "Los descuentos superan los haberes computables; corregí los conceptos antes de guardar.")
        amount = computable - discounts
        results = {
            "gross_computable": computable,
            "ips_base": effective_ips_base,
            "ips_rate": float(rate),
            "ips_employee": ips,
            "discounts": discounts,
            "net": amount,
        }
    elif calculation_type == "hours":
        base = Decimal(amounts["salary"]) / monthly_hours_value
        amount = round_gs(base * hours_quantity_value * multiplier_value)
        results = {"hour_value": round_gs(base), "total": amount}
    elif calculation_type == "aguinaldo":
        amount = round_gs(Decimal(amounts["total_remunerations"]) / Decimal("12"))
        results = {"total_remunerations": amounts["total_remunerations"], "aguinaldo": amount}
    elif calculation_type in {"vacation", "notice"}:
        if calculation_type == "vacation":
            if amounts["minimum_salary"] is None or amounts["minimum_salary"] <= 0:
                raise HTTPException(
                    422,
                    "No se pudo determinar el salario mínimo oficial del período. Seleccioná un mes con escala publicada y volvé a calcular.",
                )
            salary_base = max(amounts["salary"], amounts["minimum_salary"])
        else:
            salary_base = amounts["salary"]
        daily = Decimal(salary_base) / Decimal("30")
        amount = round_gs(daily * days_value)
        results = {"daily_value": round_gs(daily), "days": float(days_value), "total": amount}
        if calculation_type == "vacation":
            results.update({
                "salary_entered": amounts["salary"],
                "minimum_salary": amounts["minimum_salary"],
                "salary_base_used": salary_base,
                "reference_period": inputs["reference_period"],
            })
    else:
        raise HTTPException(400, "Tipo de cálculo inválido.")
    return inputs, results, amount

def calculation_label(value: str) -> str:
    if value.startswith("suite_"):
        from .labor_calculator import TITLES
        return TITLES.get(value[6:], value)
    return {
        "salary": "Salario neto",
        "hours": "Horas",
        "aguinaldo": "Aguinaldo",
        "vacation": "Vacaciones",
        "notice": "Preaviso",
    }.get(value, value.capitalize())


def next_document_number(db: Session, company: Company, document_type: str, branding: CompanyBranding | None) -> str:
    year = date.today().year
    prefix = (branding.document_prefix if branding else "DL") or "DL"
    # Serialize automatic number allocation per company in PostgreSQL. The row
    # lock is held by this request's transaction through certificate insertion
    # and commit, so concurrent requests cannot observe the same count.
    db.scalar(select(Company.id).where(Company.id == company.id).with_for_update())
    count = db.scalar(
        select(func.count(GeneratedCertificate.id)).where(
            GeneratedCertificate.company_id == company.id,
            GeneratedCertificate.document_type == document_type,
            func.extract("year", GeneratedCertificate.created_at) == year,
        )
    ) or 0
    code = re.sub(r"[^A-Za-z0-9]", "", document_type[:4]).upper()
    return f"{prefix}-{code}-{year}-{count + 1:05d}"


def build_ai_context(db: Session, company: Company | None, employee: Employee | None) -> dict:
    calculations: list[dict] = []
    if employee:
        items = list(
            db.scalars(
                select(CalculationRecord)
                .where(CalculationRecord.employee_id == employee.id)
                .order_by(CalculationRecord.created_at.desc())
                .limit(5)
            )
        )
        calculations = [
            {
                "id": item.id,
                "type": item.calculation_type,
                "period": item.reference_period,
                "amount": item.amount,
                "status": item.status,
                "results": json_dict(item.result_json),
            }
            for item in items
        ]
    return {
        "company": {
            "legal_name": company.legal_name if company else "",
            "ruc": company.ruc if company else "",
            "address": company.address if company else "",
            "legal_representative": company.legal_representative if company else "",
            "ips_employer_number": company.ips_employer_number if company else "",
            "mtess_employer_number": company.mtess_employer_number if company else "",
        },
        "employee": {
            "full_name": employee.full_name if employee else "",
            "document_number": employee.document_number if employee else "",
            "position": employee.position if employee else "",
            "admission_date": employee.admission_date.isoformat() if employee and employee.admission_date else "",
            "base_salary": salary_at(db, employee, current_paraguay_date()) if employee else 0,
            "contract_type": employee.contract_type if employee else "",
            "ips_contributor": employee.ips_contributor if employee else False,
        },
        "calculations": calculations,
    }


@app.get("/", response_class=HTMLResponse)
def landing(request: Request, db: Session = Depends(get_db)):
    if current_user(request, db):
        return RedirectResponse("/app", status_code=303)
    return render(request, "landing.html", db)


@app.get("/activacion", response_class=HTMLResponse)
def activation_page(request: Request, db: Session = Depends(get_db)):
    return render(request, "activation.html", db, sent=request.query_params.get("sent") == "1")


@app.post("/activacion")
def activation_submit(
    request: Request,
    studio_name: Annotated[str, Form()],
    contact_name: Annotated[str, Form()],
    email: Annotated[str, Form()],
    phone: Annotated[str, Form()],
    estimated_companies: Annotated[int, Form()] = 1,
    message: Annotated[str, Form()] = "",
    db: Session = Depends(get_db),
):
    use_privileged_auth_context(db)
    if security_rate_limited(db, request, event_types=("solicitud_activacion",), limit=5, minutes=60):
        raise HTTPException(429, "Se alcanzó el límite temporal de solicitudes. Intentá nuevamente más tarde.")
    item = ActivationRequest(
        studio_name=studio_name.strip(),
        contact_name=contact_name.strip(),
        email=email.strip().lower(),
        phone=phone.strip(),
        estimated_companies=max(1, estimated_companies),
        message=message.strip(),
    )
    db.add(item)
    write_security_event(db, request, "solicitud_activacion", True, email=email.strip().lower(), detail=studio_name.strip())
    db.commit()
    return RedirectResponse("/activacion?sent=1", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    if current_user(request, db):
        return RedirectResponse("/app", status_code=303)
    return render(request, "login.html", db, error=None)


@app.post("/login")
def login_action(
    request: Request,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
    db: Session = Depends(get_db),
):
    use_privileged_auth_context(db)
    if security_rate_limited(
        db, request, event_types=("inicio_sesion", "inicio_sesion_bloqueado"), limit=30, minutes=15, failures_only=True
    ):
        return render(request, "login.html", db, error="Demasiados intentos desde esta conexión. Esperá unos minutos.")
    normalized_email = email.strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == normalized_email))
    security = get_or_create_security(db, user) if user else None
    if security and is_locked(security):
        write_security_event(db, request, "inicio_sesion_bloqueado", False, user=user, detail="Cuenta temporalmente bloqueada")
        db.commit()
        return render(request, "login.html", db, error="Demasiados intentos. La cuenta está bloqueada temporalmente.")
    if not user or not verify_password(password, user.password_hash) or not user.active:
        if security:
            record_failed_login(security)
        write_security_event(db, request, "inicio_sesion", False, user=user, email=normalized_email, detail="Credenciales inválidas o cuenta inactiva")
        db.commit()
        return render(request, "login.html", db, error="Correo o contraseña incorrectos.")
    if user.role != "superadmin" and user.studio and (not user.studio.active or user.studio.payment_status != "Activo"):
        write_security_event(db, request, "inicio_sesion", False, user=user, detail="Estudio suspendido o pago no activo")
        db.commit()
        return render(request, "login.html", db, error="La cuenta todavía no está habilitada o su plan se encuentra suspendido.")
    db.info["studio_id"] = user.studio_id
    db.info["is_superadmin"] = user.role == "superadmin"
    apply_session_tenant_context(db)
    reset_login_failures(security)
    if security.totp_enabled:
        request.session.clear()
        request.session["pending_2fa_user_id"] = user.id
        request.session["pending_2fa_version"] = security.session_version
        request.session["pending_2fa_at"] = datetime.now(UTC).isoformat()
        db.commit()
        return RedirectResponse("/login/2fa", status_code=303)
    establish_session(request, user, security)
    user.last_login_at = datetime.now(UTC)
    write_audit(db, user, "inicio_sesion", "usuario", str(user.id))
    write_security_event(db, request, "inicio_sesion", True, user=user)
    db.commit()
    return RedirectResponse("/admin" if user.role == "superadmin" else "/app", status_code=303)


@app.get("/login/2fa", response_class=HTMLResponse)
def login_2fa_page(request: Request, db: Session = Depends(get_db)):
    pending_id = request.session.get("pending_2fa_user_id")
    if not pending_id:
        return RedirectResponse("/login", status_code=303)
    use_privileged_auth_context(db)
    user = db.get(User, int(pending_id))
    if not user or not user.active:
        request.session.clear()
        return RedirectResponse("/login", status_code=303)
    return render(request, "login_2fa.html", db, pending_email=user.email, error=None)


@app.post("/login/2fa")
def login_2fa_action(
    request: Request,
    code: Annotated[str, Form()],
    db: Session = Depends(get_db),
):
    use_privileged_auth_context(db)
    pending_id = request.session.get("pending_2fa_user_id")
    pending_at = request.session.get("pending_2fa_at", "")
    if not pending_id:
        return RedirectResponse("/login", status_code=303)
    try:
        requested_at = datetime.fromisoformat(pending_at)
        if requested_at.tzinfo is None:
            requested_at = requested_at.replace(tzinfo=UTC)
    except ValueError:
        requested_at = datetime.now(UTC) - timedelta(hours=1)
    if requested_at < datetime.now(UTC) - timedelta(minutes=10):
        request.session.clear()
        return RedirectResponse("/login?expired=1", status_code=303)
    user = db.get(User, int(pending_id))
    if not user:
        request.session.clear()
        return RedirectResponse("/login", status_code=303)
    security = get_or_create_security(db, user)
    if (not user.active or not security.totp_enabled or
            request.session.get("pending_2fa_version") != security.session_version or
            (user.role != "superadmin" and user.studio and
             (not user.studio.active or user.studio.payment_status != "Activo"))):
        request.session.clear()
        return RedirectResponse("/login", status_code=303)
    if is_locked(security):
        write_security_event(db, request, "segundo_factor_bloqueado", False, user=user, detail="Segundo factor intentado durante bloqueo temporal")
        db.commit()
        return render(
            request, "login_2fa.html", db, pending_email=user.email,
            error="La cuenta está bloqueada temporalmente por intentos fallidos. Volvé a iniciar sesión más tarde.",
        )
    if security_rate_limited(
        db, request, event_types=("segundo_factor",), limit=15, minutes=15, failures_only=True
    ):
        write_security_event(db, request, "segundo_factor_bloqueado", False, user=user, detail="Límite de intentos TOTP por conexión")
        db.commit()
        return render(
            request, "login_2fa.html", db, pending_email=user.email,
            error="Se alcanzó el límite de códigos de esta conexión. Esperá unos minutos antes de volver a intentar.",
        )
    if not verify_totp(security.totp_secret, code):
        record_failed_login(security)
        write_security_event(db, request, "segundo_factor", False, user=user, detail="Código TOTP inválido")
        db.commit()
        return render(request, "login_2fa.html", db, pending_email=user.email, error="El código no es válido.")
    reset_login_failures(security)
    db.info["studio_id"] = user.studio_id
    db.info["is_superadmin"] = user.role == "superadmin"
    apply_session_tenant_context(db)
    establish_session(request, user, security)
    user.last_login_at = datetime.now(UTC)
    write_audit(db, user, "inicio_sesion_2fa", "usuario", str(user.id))
    write_security_event(db, request, "segundo_factor", True, user=user)
    db.commit()
    return RedirectResponse("/admin" if user.role == "superadmin" else "/app", status_code=303)


@app.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_page(request: Request, db: Session = Depends(get_db)):
    return render(request, "forgot_password.html", db, sent=False, debug_url=None)


@app.post("/forgot-password", response_class=HTMLResponse)
def forgot_password_action(
    request: Request,
    email: Annotated[str, Form()],
    db: Session = Depends(get_db),
):
    use_privileged_auth_context(db)
    if security_rate_limited(db, request, event_types=("solicitud_restablecimiento",), limit=5, minutes=15):
        return render(request, "forgot_password.html", db, sent=True, debug_url=None)
    normalized = email.strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == normalized, User.active.is_(True)))
    debug_url = None
    if user:
        _, raw_token = create_password_reset(db, user, client_ip(request))
        reset_url = f"{settings.public_url.rstrip('/')}/reset-password/{raw_token}"
        sent = False
        try:
            sent = send_password_reset_email(user.email, reset_url)
        except Exception:
            sent = False
        if settings.environment != "production" and not sent:
            debug_url = reset_url
        write_security_event(db, request, "solicitud_restablecimiento", True, user=user, detail="Correo enviado" if sent else "SMTP no configurado")
    else:
        write_security_event(db, request, "solicitud_restablecimiento", False, email=normalized, detail="Correo no registrado")
    db.commit()
    return render(request, "forgot_password.html", db, sent=True, debug_url=debug_url)


@app.get("/reset-password/{token}", response_class=HTMLResponse)
def reset_password_page(token: str, request: Request, db: Session = Depends(get_db)):
    use_privileged_auth_context(db)
    item = validate_password_reset(db, token)
    return render(request, "reset_password.html", db, token=token, valid=bool(item), error=None)


@app.post("/reset-password/{token}", response_class=HTMLResponse)
def reset_password_action(
    token: str,
    request: Request,
    password: Annotated[str, Form()],
    password_confirm: Annotated[str, Form()],
    db: Session = Depends(get_db),
):
    use_privileged_auth_context(db)
    item = validate_password_reset(db, token)
    if not item:
        return render(request, "reset_password.html", db, token=token, valid=False, error="El enlace no es válido o ya venció.")
    if password != password_confirm:
        return render(request, "reset_password.html", db, token=token, valid=True, error="Las contraseñas no coinciden.")
    strength_error = password_strength_error(password)
    if strength_error:
        return render(request, "reset_password.html", db, token=token, valid=True, error=strength_error)
    # Serialize password resets for the account, including different links.
    user = db.scalar(select(User).where(User.id == item.user_id).with_for_update())
    if not user or not user.active:
        return render(request, "reset_password.html", db, token=token, valid=False, error="Cuenta no disponible.")
    # A competing request may have consumed the token while acquiring the lock.
    db.refresh(item)
    if not validate_password_reset(db, token):
        return render(request, "reset_password.html", db, token=token, valid=False, error="El enlace no es válido o ya venció.")
    user.password_hash = hash_password(password)
    user.must_change_password = False
    consumed_at = datetime.now(UTC)
    for reset in db.scalars(select(PasswordResetToken).where(
            PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))):
        reset.used_at = consumed_at
    security = get_or_create_security(db, user)
    security.session_version += 1
    security.password_changed_at = datetime.now(UTC)
    reset_login_failures(security)
    write_security_event(db, request, "restablecimiento_contrasena", True, user=user)
    db.commit()
    return RedirectResponse("/login?reset=1", status_code=303)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


@app.get("/app", response_class=HTMLResponse)
def dashboard(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db),
              work_period: str = "", work_filter: str = "pending", work_page: int = 1, work_q: str = ""):
    if user.role == "superadmin":
        return RedirectResponse("/admin", status_code=303)
    company_ids = company_ids_for_user(db, user)
    companies_count = len(company_ids)
    employee_count = db.scalar(select(func.count(Employee.id)).where(Employee.company_id.in_(company_ids), Employee.status == "Activo")) if company_ids else 0
    pending_count = db.scalar(select(func.count(CompanyRequest.id)).where(CompanyRequest.company_id.in_(company_ids), CompanyRequest.status.in_(["Pendiente", "En revisión", "Falta información", "Procesando", "Aprobada"]))) if company_ids else 0
    if user.role == "abogado" and company_ids:
        pending_count = db.scalar(
            select(func.count(CompanyRequest.id))
            .join(RequestWorkflow, RequestWorkflow.request_id == CompanyRequest.id)
            .where(
                CompanyRequest.company_id.in_(company_ids),
                RequestWorkflow.assigned_user_id == user.id,
                CompanyRequest.status.in_(["Pendiente", "En revisión", "Falta información", "Procesando", "Aprobada"]),
            )
        ) or 0
    payroll_count = db.scalar(select(func.count(Payroll.id)).where(Payroll.company_id.in_(company_ids), Payroll.status == "Borrador")) if company_ids else 0
    due_counts = counts_by_company(
        db, current_paraguay_date(), ComplianceEvent.company_id.in_(company_ids),
        ComplianceEvent.status.in_(PENDING_COMPLIANCE_STATUSES)
    ) if company_ids else {}
    compliance_pending_count = sum(item[0] for item in due_counts.values())
    compliance_overdue_count = sum(item[1] for item in due_counts.values())
    companies = list(db.scalars(select(Company).where(Company.id.in_(company_ids)).order_by(Company.created_at.desc()).limit(5))) if company_ids else []
    if user.role == "abogado" and company_ids:
        recent_requests = list(
            db.scalars(
                select(CompanyRequest)
                .join(RequestWorkflow, RequestWorkflow.request_id == CompanyRequest.id)
                .where(
                    CompanyRequest.company_id.in_(company_ids),
                    RequestWorkflow.assigned_user_id == user.id,
                )
                .order_by(RequestWorkflow.due_date.asc().nullslast(), CompanyRequest.created_at.desc())
                .limit(5)
            )
        )
    else:
        recent_requests = list(
            db.scalars(
                select(CompanyRequest)
                .where(CompanyRequest.company_id.in_(company_ids))
                .order_by(CompanyRequest.created_at.desc())
                .limit(5)
            )
        ) if company_ids else []
    documents_count = db.scalar(select(func.count(Document.id)).where(Document.company_id.in_(company_ids))) if company_ids else 0
    certificates_count = db.scalar(select(func.count(GeneratedCertificate.id)).where(GeneratedCertificate.company_id.in_(company_ids))) if company_ids else 0
    minimum_salary = db.scalar(select(LaborParameter).where(LaborParameter.key == "minimum_monthly_salary_general", LaborParameter.active.is_(True)))
    low_salary_count = 0
    if company_ids and minimum_salary:
        low_salary_count = db.scalar(select(func.count(Employee.id)).where(
            Employee.company_id.in_(company_ids), Employee.status == "Activo",
            salary_amount_on(current_paraguay_date()) < int(minimum_salary.value),
        )) or 0
    # Dashboard needs presence flags, not complete image files.
    branding_summary = {
        row.company_id: (bool(row.has_logo), bool(row.signature_name))
        for row in db.execute(
            select(CompanyBranding.company_id,
                   (func.length(CompanyBranding.logo_bytes) > 0).label("has_logo"),
                   CompanyBranding.signature_name)
            .where(CompanyBranding.company_id.in_(company_ids))
        )
    } if company_ids else {}
    branded_ids = {key for key, flags in branding_summary.items() if flags[0]}
    missing_logo_count = len(company_ids) - len(branded_ids)
    incomplete_company_count = 0
    for company in db.scalars(select(Company).where(Company.id.in_(company_ids))) if company_ids else []:
        score, _ = company_completeness(company, None, branding_summary=branding_summary.get(company.id, (False, False)))
        if score < 80:
            incomplete_company_count += 1
    recent_company_ids = [company.id for company in companies]
    recent_company_employee_counts = dict(db.execute(
        select(Employee.company_id, func.count(Employee.id))
        .where(Employee.company_id.in_(recent_company_ids))
        .group_by(Employee.company_id)
    ).all()) if recent_company_ids else {}
    recent_calculations = list(
        db.scalars(
            select(CalculationRecord)
            .where(CalculationRecord.company_id.in_(company_ids))
            .order_by(CalculationRecord.created_at.desc())
            .limit(5)
        )
    ) if company_ids else []
    automation_alerts = []
    upcoming_deadlines = list(db.scalars(select(LaborDeadline).where(
        LaborDeadline.company_id.in_(company_ids), LaborDeadline.status == "Pendiente",
        LaborDeadline.due_date <= date.today() + timedelta(days=7),
    ).order_by(LaborDeadline.due_date))) if company_ids else []
    overdue_deadlines = [item for item in upcoming_deadlines if item.due_date < date.today()]
    if overdue_deadlines:
        automation_alerts.append({"level": "danger", "title": "Vencimientos atrasados", "detail": f"{len(overdue_deadlines)} tareas superaron su fecha límite.", "href": "/app/calendar"})
    elif upcoming_deadlines:
        automation_alerts.append({"level": "warning", "title": "Agenda de los próximos días", "detail": f"{len(upcoming_deadlines)} tareas vencen dentro de 7 días.", "href": "/app/calendar"})
    if pending_count:
        automation_alerts.append({"level": "warning", "title": "Solicitudes pendientes", "detail": f"{pending_count} solicitudes necesitan seguimiento.", "href": "/app/requests"})
    if missing_logo_count:
        automation_alerts.append({"level": "info", "title": "Identidad visual incompleta", "detail": f"{missing_logo_count} empresas todavía no cargaron su logo.", "href": "/app/companies"})
    if incomplete_company_count:
        automation_alerts.append({"level": "warning", "title": "Expedientes incompletos", "detail": f"{incomplete_company_count} empresas tienen menos del 80% de datos completos.", "href": "/app/companies"})
    if low_salary_count:
        automation_alerts.append({"level": "danger", "title": "Salarios para revisar", "detail": f"{low_salary_count} funcionarios están por debajo del parámetro general cargado.", "href": "/app/employees"})
    if compliance_overdue_count:
        automation_alerts.insert(0, {"level": "danger", "title": "Cumplimiento vencido", "detail": f"{compliance_overdue_count} comunicaciones REI/REOP superaron su fecha prevista.", "href": "/app/compliance"})
    elif compliance_pending_count:
        automation_alerts.append({"level": "warning", "title": "Presentaciones pendientes", "detail": f"{compliance_pending_count} registros REI/REOP requieren validación o presentación.", "href": "/app/compliance"})
    monthly_work = None
    if user.role in {"administrador","contador","auxiliar"}:
        from .monthly_dashboard import build_monthly_dashboard, preferred_work_period
        today=current_paraguay_date()
        work_period=work_period or preferred_work_period(db,company_ids,today)
        if work_filter not in {"all","pending","critical","complete","reop_done","reop_review","salary_pending"}:
            raise HTTPException(422,"Filtro de trabajo mensual inválido.")
        try:
            monthly_work=build_monthly_dashboard(db,company_ids,work_period,today,PENDING_COMPLIANCE_STATUSES)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from exc
        filtered=[r for r in monthly_work["rows"] if work_filter=="all" or
                  (work_filter=="pending" and r["priority"]<2) or
                  (work_filter=="critical" and r["priority"]==0) or
                  (work_filter=="complete" and r["priority"]==2 and r["expected"]>0) or
                  (work_filter=="salary_pending" and r["missing"]+r["review"]>0) or
                  (work_filter=="reop_done" and (r["reop_list"]["observed"] or any(r["reop_progress"][k] for k in ("prevalidated","imported","presented")))) or
                  (work_filter=="reop_review" and r["reop_progress"]["corrections"]>0)]
        work_q=work_q.strip()[:120]
        if work_q:
            term=work_q.casefold()
            filtered=[r for r in filtered if term in r["name"].casefold() or term in str(r["code"] or "").casefold()]
        pages=max(1,(len(filtered)+19)//20)
        work_page=max(1,min(work_page,pages))
        monthly_work.update(visible=filtered[(work_page-1)*20:work_page*20],filtered_count=len(filtered),
                            page=work_page,pages=pages,filter=work_filter,today=today,query=work_q)
    return render(
        request,
        "dashboard.html",
        db,
        user,
        companies_count=companies_count,
        employee_count=employee_count or 0,
        documents_count=documents_count or 0,
        certificates_count=certificates_count or 0,
        pending_count=pending_count or 0,
        payroll_count=payroll_count or 0,
        compliance_pending_count=compliance_pending_count or 0,
        compliance_overdue_count=compliance_overdue_count or 0,
        companies=companies,
        recent_company_employee_counts=recent_company_employee_counts,
        recent_requests=recent_requests,
        minimum_salary=minimum_salary,
        low_salary_count=low_salary_count,
        missing_logo_count=missing_logo_count,
        incomplete_company_count=incomplete_company_count,
        recent_calculations=recent_calculations,
        automation_alerts=automation_alerts,
        monthly_work=monthly_work,
    )


@app.get("/app/companies", response_class=HTMLResponse)
def companies_page(
    request: Request,
    q: str = "",
    city: str = "",
    department: str = "",
    hide_archived: bool = False,
    company_quick: str = "all",
    company_sort: str = "name",
    direction: str = "asc",
    page: int = 1,
    page_size: int = 100,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if user.role == "empresa":
        return RedirectResponse(f"/app/companies/{user.company_id}", status_code=303)
    company_ids = company_ids_for_user(db, user)
    query = select(Company).where(Company.id.in_(company_ids)) if company_ids else select(Company).where(False)
    if hide_archived:
        query = query.where(Company.status != "Archivada")
    if q.strip():
        search = q.strip()[:180]
        term = "%" + search.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        digits = _ruc_digits(search)
        numeric_search = bool(digits and re.fullmatch(r"[0-9.\s-]+", search))
        query = query.where(or_(
            Company.legal_name.ilike(term, escape="!"),
            Company.ruc.ilike(term, escape="!"),
            Company.legacy_ruc.ilike(term, escape="!"),
            Company.legacy_code.ilike(term, escape="!"),
            Company.trade_name.ilike(term, escape="!"),
            Company.ips_employer_number.ilike(term, escape="!"),
            Company.mtess_employer_number.ilike(term, escape="!"),
            func.cast(Company.company_code, String).ilike(term, escape="!"),
            func.replace(func.replace(func.replace(Company.ruc, "-", ""), ".", ""), " ", "").contains(digits, autoescape=True) if numeric_search else False,
        ))
    if city.strip():
        query = query.where(Company.city == city.strip())
    if department.strip():
        query = query.where(Company.id.in_(
            select(CompanyComplianceProfile.company_id).where(CompanyComplianceProfile.department == department.strip())
        ))
    if company_quick not in {"all", "active", "archived", "no-logo", "no-patronal"}:
        company_quick = "all"
    if company_quick == "active":
        query = query.where(Company.status == "Activa")
    elif company_quick == "archived":
        query = query.where(Company.status == "Archivada")
    elif company_quick == "no-logo":
        query = query.where(~Company.branding.has(CompanyBranding.logo_bytes != b""))
    elif company_quick == "no-patronal":
        query = query.where(or_(func.coalesce(func.trim(Company.ips_employer_number), "") == "",
                                func.coalesce(func.trim(Company.mtess_employer_number), "") == ""))
    employee_count = select(func.count(Employee.id)).where(Employee.company_id == Company.id).correlate(Company).scalar_subquery()
    sort_columns = {"name": func.lower(Company.legal_name), "code": Company.company_code, "employees": employee_count}
    if company_sort not in sort_columns:
        company_sort = "name"
    direction = "desc" if direction == "desc" else "asc"
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    pager = Pagination("/app/companies", total, page, page_size, {
        "q": q, "city": city, "department": department, "hide_archived": hide_archived,
        "company_quick": company_quick, "company_sort": company_sort, "direction": direction,
    })
    ordered = sort_columns[company_sort].desc() if direction == "desc" else sort_columns[company_sort].asc()
    companies = list(db.scalars(query.order_by(
        ordered.nulls_last(), Company.id.asc()
    ).limit(pager.page_size).offset(pager.offset)))
    page_company_ids = [company.id for company in companies]
    # Fetch only the version of existing logos, never the binary image on the listing.
    logo_versions = dict(db.execute(
        select(CompanyBranding.company_id, CompanyBranding.updated_at)
        .where(CompanyBranding.company_id.in_(page_company_ids),
               func.length(CompanyBranding.logo_bytes) > 0)
    ).all()) if page_company_ids else {}
    employee_counts = dict(db.execute(select(Employee.company_id, func.count(Employee.id)).where(
        Employee.company_id.in_([company.id for company in companies])
    ).group_by(Employee.company_id)).all()) if companies else {}
    return render(
        request, "companies.html", db, user, companies=companies, q=q, selected_city=city,
        selected_department=department, hide_archived=hide_archived,
        departments=PARAGUAY_DEPARTMENTS, cities=PARAGUAY_CITIES,
        pager=pager, employee_counts=employee_counts, company_quick=company_quick,
        logo_versions=logo_versions,
        selected_sort=company_sort, sort_direction=direction,
    )


@app.post("/app/companies")
def add_company(
    legal_name: Annotated[str, Form()],
    ruc: Annotated[str, Form()],
    company_code: Annotated[str, Form()] = "",
    trade_name: Annotated[str, Form()] = "",
    owner_name: Annotated[str, Form()] = "",
    city: Annotated[str, Form()] = "Ciudad del Este",
    department: Annotated[str, Form()] = "",
    address: Annotated[str, Form()] = "",
    work_sector: Annotated[str, Form()] = "",
    work_location: Annotated[str, Form()] = "",
    economic_activity: Annotated[str, Form()] = "",
    phone: Annotated[str, Form()] = "",
    contact_name: Annotated[str, Form()] = "",
    email: Annotated[str, Form()] = "",
    legal_representative: Annotated[str, Form()] = "",
    legal_representative_document: Annotated[str, Form()] = "",
    ips_employer_number: Annotated[str, Form()] = "",
    mtess_employer_number: Annotated[str, Form()] = "",
    responsible_name: Annotated[str, Form()] = "Sin asignar",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    def form_error(message: str) -> RedirectResponse:
        return RedirectResponse(
            f"/app/companies?form_error={quote(message)}&open=companyModal",
            status_code=303,
        )

    name_value = legal_name.strip()
    if not name_value:
        return form_error("El nombre de la empresa es obligatorio.")
    if len(name_value) > 200:
        return form_error("El nombre de la empresa no puede superar los 200 caracteres.")
    if not ruc.strip():
        return form_error("El RUC es obligatorio.")
    normalized_ruc = normalize_company_ruc(ruc)
    if not normalized_ruc:
        return form_error("El RUC debe tener entre 3 y 8 dígitos base y un dígito verificador válido (módulo 11).")
    try:
        code_value = int(company_code.strip())
        if code_value <= 0 or code_value > 2_147_483_647:
            raise ValueError
    except ValueError:
        return form_error("El Código Empresa es obligatorio y debe ser numérico.")
    if department.strip() and department.strip() not in PARAGUAY_DEPARTMENTS:
        return form_error("Seleccioná un departamento válido de Paraguay.")
    if city.strip() and city.strip() not in PARAGUAY_CITY_NAMES:
        return form_error("Seleccioná una ciudad de la lista de localidades paraguayas.")
    if city.strip() and department.strip() and not any(
        item["name"] == city.strip() and item["department"] == department.strip() for item in PARAGUAY_CITIES
    ):
        return form_error("La ciudad seleccionada no corresponde al departamento indicado.")
    ips_clean = re.sub(r"[\s.-]+", "", ips_employer_number)
    mjt_clean = re.sub(r"[\s.-]+", "", mtess_employer_number)
    ci_clean = re.sub(r"[\s.-]+", "", legal_representative_document)
    if ips_clean and not ips_clean.isdigit():
        return form_error("El número patronal IPS debe contener solamente dígitos.")
    if mjt_clean and not mjt_clean.isdigit():
        return form_error("El número patronal MJT debe contener solamente dígitos.")
    if ci_clean and not ci_clean.isdigit():
        return form_error("El número de C.I. debe contener solamente dígitos.")

    code_exists = db.scalar(select(Company.id).where(
        Company.studio_id == user.studio_id, Company.company_code == code_value
    ))
    if code_exists:
        return RedirectResponse(
            f"/app/companies?code_duplicate=1&open=companyModal&company_code={code_value}",
            status_code=303,
        )
    duplicate_ruc = any(
        _ruc_digits(current.ruc) == _ruc_digits(normalized_ruc)
        for current in db.execute(select(Company.ruc).where(Company.studio_id == user.studio_id))
    )
    if duplicate_ruc:
        return RedirectResponse("/app/companies?duplicate=1&open=companyModal", status_code=303)

    studio = db.get(Studio, user.studio_id)
    count = db.scalar(select(func.count(Company.id)).where(Company.studio_id == user.studio_id)) or 0
    if studio and count >= studio.company_limit:
        return RedirectResponse("/app/companies?limit=1", status_code=303)
    company = Company(
        studio_id=user.studio_id,
        company_code=code_value,
        legal_name=name_value,
        trade_name=trade_name.strip(),
        owner_name=owner_name.strip(),
        ruc=normalized_ruc,
        city=city.strip(),
        address=address.strip(),
        work_sector=work_sector.strip(),
        work_location=work_location.strip(),
        phone=phone.strip(),
        contact_name=contact_name.strip(),
        email=email.strip(),
        legal_representative=legal_representative.strip(),
        ips_employer_number=ips_clean,
        mtess_employer_number=mjt_clean,
        responsible_name=responsible_name.strip() or "Sin asignar",
        updated_at=datetime.now(UTC),
    )
    db.add(company)
    try:
        db.flush()
        db.add(CompanyComplianceProfile(
            company_id=company.id,
            department=department.strip(),
            economic_activity=economic_activity.strip(),
            legal_representative_document=ci_clean,
        ))
        db.add(Branch(company_id=company.id, name="Casa central", city=company.city, address=company.address))
        get_or_create_branding(db, company)
        write_audit(db, user, "crear", "empresa", str(company.id), f"Código {company.company_code} · {company.legal_name}")
        db.commit()
    except IntegrityError:
        db.rollback()
        return RedirectResponse("/app/companies?duplicate=1&open=companyModal", status_code=303)
    return RedirectResponse(f"/app/companies/{company.id}", status_code=303)


@app.get("/app/companies/{company_id}", response_class=HTMLResponse)
def company_detail(request: Request, company_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    company = company_allowed(db, user, company_id)
    employee_rows = db.execute(
        select(Employee, salary_amount_on(current_paraguay_date()))
        .where(Employee.company_id == company_id).order_by(Employee.full_name)
    ).all()
    employees = [employee for employee, _ in employee_rows]
    requests_list = list(db.scalars(select(CompanyRequest).where(CompanyRequest.company_id == company_id).order_by(CompanyRequest.created_at.desc()).limit(10)))
    branches = list(db.scalars(select(Branch).where(Branch.company_id == company_id).order_by(Branch.name)))
    payrolls = list(db.scalars(select(Payroll).where(Payroll.company_id == company_id).order_by(Payroll.period.desc()).limit(6)))
    documents = list(db.scalars(select(Document).where(Document.company_id == company_id).order_by(Document.created_at.desc()).limit(8)))
    branding = get_or_create_branding(db, company)
    compliance_profile = _company_profile(db, company.id)
    completeness_score, missing_fields = company_completeness(company, branding)
    calculations = list(db.scalars(select(CalculationRecord).where(CalculationRecord.company_id == company_id).order_by(CalculationRecord.created_at.desc()).limit(6)))
    certificates_count = db.scalar(select(func.count(GeneratedCertificate.id)).where(GeneratedCertificate.company_id == company_id)) or 0
    db.commit()
    return render(
        request,
        "company_detail.html",
        db,
        user,
        company=company,
        employees=employees,
        salaries_by_employee={employee.id: salary for employee, salary in employee_rows},
        requests_list=requests_list,
        branches=branches,
        payrolls=payrolls,
        documents=documents,
        branding=branding,
        completeness_score=completeness_score,
        missing_fields=missing_fields,
        calculations=calculations,
        certificates_count=certificates_count,
        compliance_profile=compliance_profile,
        departments=PARAGUAY_DEPARTMENTS,
        cities=PARAGUAY_CITIES,
    )


@app.get("/app/companies/{company_id}/logo")
def company_logo(company_id: int, user: User = Depends(require_user), db: Session = Depends(get_db),
                 render: bool = False, fit: str | None = None, scale: int | None = None,
                 alignment: str | None = None, background: str | None = None):
    company = company_allowed(db, user, company_id)
    branding = db.scalar(select(CompanyBranding).where(CompanyBranding.company_id == company.id))
    if not branding or not branding.logo_bytes:
        raise HTTPException(404, "Logo no encontrado.")
    if render:
        from .logo_presentation import prepare_company_logo
        image = prepare_company_logo(
            branding.logo_bytes,
            fit=fit if fit is not None else branding.logo_fit,
            scale=scale if scale is not None else branding.logo_scale,
            alignment=alignment if alignment is not None else branding.logo_alignment,
            background=background if background is not None else branding.logo_background,
        )
        if image:
            return Response(content=image, media_type="image/png", headers={"Cache-Control": "private, no-store"})
    return Response(
        content=branding.logo_bytes,
        media_type=branding.logo_content_type or "image/png",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@app.post("/app/companies/{company_id}/logo")
async def upload_company_logo(
    company_id: int,
    logo: UploadFile = File(...),
    user: User = Depends(require_roles("administrador", "contador", "auxiliar", "empresa")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    target = f"/app/companies/{company.id}"

    def upload_error(message: str) -> RedirectResponse:
        return RedirectResponse(
            f"{target}?logo_error={quote(message)}&open=brandingModal",
            status_code=303,
        )

    if not logo.filename:
        return upload_error("Seleccioná una imagen antes de guardar.")

    upload_limit = max(settings.max_logo_size, 8 * 1024 * 1024)
    content = await logo.read(upload_limit + 1)
    if not content:
        return upload_error("El archivo seleccionado está vacío.")
    if len(content) > upload_limit:
        return upload_error(f"El logo supera el máximo permitido de {upload_limit / (1024 * 1024):g} MB.")
    if detect_logo_content_type(content) is None:
        return upload_error("El logo debe ser una imagen PNG, JPG/JPEG o WEBP válida.")

    try:
        optimized_bytes, optimized_type = smart_normalize_logo(content)
    except Exception as exc:
        logger.warning("Company logo processing failed for company_id=%s (%s)", company.id, type(exc).__name__)
        return upload_error("No se pudo procesar la imagen. Probá con un PNG, JPG o WEBP válido.")

    branding = get_or_create_branding(db, company)
    clean_name = safe_filename(logo.filename)
    base_name = clean_name.rsplit(".", 1)[0] if "." in clean_name else clean_name
    branding.logo_bytes = optimized_bytes
    branding.logo_content_type = optimized_type
    branding.logo_filename = f"{base_name or 'logo'}-normalizado.png"
    branding.updated_at = datetime.now(UTC)
    write_audit(db, user, "actualizar", "logo_empresa", str(company.id), company.legal_name)
    try:
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Could not save company logo for company_id=%s", company.id)
        return upload_error("No se pudo guardar el logo. Intentá nuevamente; si vuelve a fallar, avisá al administrador.")
    logger.info("Company logo saved (company_id=%s, size_bytes=%s)", company.id, len(optimized_bytes))
    return RedirectResponse(f"{target}?logo_saved=1", status_code=303)


@app.post("/app/companies/{company_id}/branding")
async def update_company_branding(
    company_id: int,
    primary_color: Annotated[str, Form()] = "#173B86",
    secondary_color: Annotated[str, Form()] = "#0B1F48",
    document_footer: Annotated[str, Form()] = "Generado por Digit Laboral",
    signature_name: Annotated[str, Form()] = "",
    signature_title: Annotated[str, Form()] = "Representante legal",
    document_prefix: Annotated[str, Form()] = "DL",
    show_ruc: Annotated[str | None, Form()] = None,
    show_contact: Annotated[str | None, Form()] = None,
    logo_fit: Annotated[str, Form()] = "contain",
    logo_scale: Annotated[int, Form()] = 100,
    logo_alignment: Annotated[str, Form()] = "center",
    logo_background: Annotated[str, Form()] = "white",
    logo: UploadFile | None = File(default=None),
    user: User = Depends(require_roles("administrador", "contador", "empresa")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    branding = get_or_create_branding(db, company)
    color_pattern = re.compile(r"^#[0-9A-Fa-f]{6}$")
    branding.logo_fit = logo_fit if logo_fit in {"contain", "cover"} else "contain"
    branding.logo_scale = max(60, min(140, logo_scale))
    branding.logo_alignment = logo_alignment if logo_alignment in {"left", "center", "right"} else "center"
    branding.logo_background = logo_background if logo_background in {"white", "transparent", "soft", "navy"} else "white"
    branding.primary_color = primary_color if color_pattern.fullmatch(primary_color) else "#173B86"
    branding.secondary_color = secondary_color if color_pattern.fullmatch(secondary_color) else "#0B1F48"
    branding.document_footer = document_footer.strip()[:240] or "Generado por Digit Laboral"
    branding.signature_name = signature_name.strip()[:180]
    branding.signature_title = signature_title.strip()[:140] or "Representante legal"
    branding.document_prefix = re.sub(r"[^A-Za-z0-9]", "", document_prefix.upper())[:12] or "DL"
    branding.show_ruc = show_ruc == "on"
    branding.show_contact = show_contact == "on"
    if logo and logo.filename:
        content = await logo.read(settings.max_logo_size + 1)
        if len(content) > settings.max_logo_size:
            raise HTTPException(413, f"El logo supera el máximo permitido de {settings.max_logo_size / (1024 * 1024):g} MB.")
        detected_type = detect_logo_content_type(content)
        if detected_type is None:
            raise HTTPException(415, "El logo debe ser una imagen PNG, JPG/JPEG o WEBP válida.")
        try:
            optimized_bytes, optimized_type = smart_normalize_logo(content)
        except Exception as exc:
            raise HTTPException(400, f"No se pudo procesar el logo: {exc}") from exc
        branding.logo_bytes = optimized_bytes
        branding.logo_content_type = optimized_type
        clean_name = safe_filename(logo.filename)
        base_name = clean_name.rsplit('.', 1)[0] if '.' in clean_name else clean_name
        branding.logo_filename = f"{base_name or 'logo'}-normalizado.png"
    branding.updated_at = datetime.now(UTC)
    write_audit(db, user, "actualizar", "identidad_visual", str(company.id), company.legal_name)
    db.commit()
    return RedirectResponse(f"/app/companies/{company.id}?branding=1", status_code=303)


@app.post("/app/companies/{company_id}/branding/delete-logo")
def delete_company_logo(
    company_id: int,
    user: User = Depends(require_roles("administrador", "contador", "empresa")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    branding = get_or_create_branding(db, company)
    branding.logo_bytes = None
    branding.logo_content_type = ""
    branding.logo_filename = ""
    write_audit(db, user, "eliminar", "logo_empresa", str(company.id), company.legal_name)
    db.commit()
    return RedirectResponse(f"/app/companies/{company.id}?logo_deleted=1", status_code=303)


@app.post("/app/companies/{company_id}/edit")
def edit_company(
    company_id: int,
    legal_name: Annotated[str, Form()],
    company_code: Annotated[str, Form()] = "",
    ruc: Annotated[str, Form()] = "",
    trade_name: Annotated[str, Form()] = "",
    owner_name: Annotated[str, Form()] = "",
    city: Annotated[str, Form()] = "",
    department: Annotated[str, Form()] = "",
    address: Annotated[str, Form()] = "",
    work_sector: Annotated[str, Form()] = "",
    work_location: Annotated[str, Form()] = "",
    economic_activity: Annotated[str, Form()] = "",
    phone: Annotated[str, Form()] = "",
    contact_name: Annotated[str, Form()] = "",
    email: Annotated[str, Form()] = "",
    legal_representative: Annotated[str, Form()] = "",
    legal_representative_document: Annotated[str, Form()] = "",
    ips_employer_number: Annotated[str, Form()] = "",
    mtess_employer_number: Annotated[str, Form()] = "",
    responsible_name: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    submitted_code = company_code.strip() or str(company.company_code or "")
    if not submitted_code and company.company_code is None:
        current_max = db.scalar(select(func.max(Company.company_code)).where(Company.studio_id == company.studio_id)) or 0
        submitted_code = str(int(current_max) + 1)
    values = _validate_company_payload(db, {
        "company_code": submitted_code,
        "legal_name": legal_name,
        "ruc": ruc.strip() or company.ruc,
        "trade_name": trade_name,
        "owner_name": owner_name,
        "legal_representative": legal_representative,
        "legal_representative_document": legal_representative_document,
        "address": address,
        "city": city or company.city,
        "department": department,
        "work_sector": work_sector,
        "work_location": work_location,
        "economic_activity": economic_activity,
        "phone": phone,
        "contact_name": contact_name,
        "email": email,
        "ips_employer_number": ips_employer_number,
        "mtess_employer_number": mtess_employer_number,
        "responsible_name": responsible_name,
        "notes": notes,
    }, existing=company)
    _check_company_uniqueness(db, company.studio_id, values, exclude_id=company.id)
    _apply_company_payload(db, company, values)
    write_audit(db, user, "editar", "empresa", str(company.id), f"Código {company.company_code} · {company.legal_name}")
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "El Código Empresa o el RUC ya está registrado.") from exc
    return RedirectResponse(f"/app/companies/{company_id}?company_saved=1", status_code=303)


@app.post("/app/companies/{company_id}/status")
def update_company_status(company_id: int, status_value: Annotated[str, Form(alias="status")], user: User = Depends(require_roles("administrador", "contador")), db: Session = Depends(get_db)):
    company = company_allowed(db, user, company_id)
    if status_value not in {"Activa", "Pendiente", "Suspendida", "Archivada"}:
        raise HTTPException(400, "El estado seleccionado para la empresa no es válido.")
    company.status = status_value
    company.updated_at = datetime.now(UTC)
    write_audit(db, user, "actualizar_estado", "empresa", str(company.id), status_value)
    db.commit()
    return RedirectResponse(f"/app/companies/{company_id}", status_code=303)


@app.post("/app/companies/{company_id}/delete")
def archive_company(
    company_id: int,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    company.status = "Archivada"
    company.updated_at = datetime.now(UTC)
    write_audit(db, user, "archivar", "empresa", str(company.id), f"Código {company.company_code} · {company.legal_name}")
    db.commit()
    return RedirectResponse("/app/companies?archived=1", status_code=303)


@app.get("/api/companies")
def api_list_companies(
    q: str = "",
    city: str = "",
    department: str = "",
    include_archived: bool = False,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    query = select(Company).where(Company.id.in_(company_ids)) if company_ids else select(Company).where(False)
    if not include_archived:
        query = query.where(Company.status != "Archivada")
    if q.strip():
        term = f"%{q.strip()}%"
        query = query.where(or_(
            Company.legal_name.ilike(term), Company.ruc.ilike(term), Company.trade_name.ilike(term),
            func.cast(Company.company_code, String).ilike(term),
        ))
    if city.strip():
        query = query.where(Company.city == city.strip())
    if department.strip():
        query = query.where(Company.id.in_(
            select(CompanyComplianceProfile.company_id).where(CompanyComplianceProfile.department == department.strip())
        ))
    records = list(db.scalars(query.order_by(Company.legal_name)))
    return {"count": len(records), "items": [_company_api_record(db, company) for company in records]}


@app.get("/api/companies/by-code/{company_code}")
def api_company_by_code(
    company_code: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if company_code <= 0:
        raise HTTPException(422, "El Código Empresa debe ser positivo.")
    company = db.scalar(select(Company).where(
        Company.company_code == company_code,
        Company.id.in_(company_ids_for_user(db, user)),
    ))
    if not company:
        raise HTTPException(404, "No se encontró una empresa con ese código en tu espacio de trabajo.")
    if company.status == "Archivada":
        raise HTTPException(409, "Código reservado por una empresa archivada. Consultá el listado de archivadas antes de registrar otra empresa.")
    return _company_api_record(db, company)


@app.get("/api/companies/{company_id}")
def api_company_by_id(
    company_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    return _company_api_record(db, company)


@app.post("/api/companies", status_code=201)
async def api_create_company(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    payload = await _json_object(request)
    values = _validate_company_payload(db, payload)
    _check_company_uniqueness(db, user.studio_id, values)
    studio = db.get(Studio, user.studio_id)
    count = db.scalar(select(func.count(Company.id)).where(Company.studio_id == user.studio_id)) or 0
    if studio and count >= studio.company_limit:
        raise HTTPException(409, "El estudio alcanzó el límite de empresas de su plan.")
    company = Company(
        studio_id=user.studio_id,
        company_code=values["company_code"],
        legal_name=values["legal_name"],
        ruc=values["ruc"],
        city=values["city"],
    )
    db.add(company)
    db.flush()
    _apply_company_payload(db, company, values)
    db.add(Branch(company_id=company.id, name="Casa central", city=company.city, address=company.address))
    get_or_create_branding(db, company)
    write_audit(db, user, "crear", "empresa", str(company.id), f"Código {company.company_code} · {company.legal_name}")
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "El Código Empresa o el RUC ya está registrado.") from exc
    db.refresh(company)
    return _company_api_record(db, company)


@app.put("/api/companies/{company_id}")
async def api_update_company(
    company_id: int,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    payload = await _json_object(request)
    merged = _company_api_record(db, company)
    merged.update(payload)
    values = _validate_company_payload(db, merged, existing=company)
    _check_company_uniqueness(db, company.studio_id, values, exclude_id=company.id)
    _apply_company_payload(db, company, values)
    write_audit(db, user, "editar", "empresa", str(company.id), f"Código {company.company_code} · {company.legal_name}")
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "El Código Empresa o el RUC ya está registrado.") from exc
    db.refresh(company)
    return _company_api_record(db, company)


@app.delete("/api/companies/{company_id}")
def api_archive_company(
    company_id: int,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    # Logical deletion preserves payrolls, calculations, certificates, requests and audit history.
    company = company_allowed(db, user, company_id)
    company.status = "Archivada"
    company.updated_at = datetime.now(UTC)
    write_audit(db, user, "archivar", "empresa", str(company.id), f"Código {company.company_code} · {company.legal_name}")
    db.commit()
    return {"ok": True, "id": company.id, "company_code": company.company_code, "status": company.status}


@app.post("/app/companies/{company_id}/branches")
def add_branch(
    company_id: int,
    name: Annotated[str, Form()],
    city: Annotated[str, Form()] = "",
    address: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    branch_name = name.strip()
    if not branch_name:
        raise HTTPException(400, "El nombre de la sucursal es obligatorio.")
    if len(branch_name) > 160:
        raise HTTPException(400, "El nombre de la sucursal no puede superar los 160 caracteres.")
    branch = Branch(company_id=company.id, name=branch_name, city=city.strip(), address=address.strip())
    db.add(branch)
    db.flush()
    write_audit(db, user, "crear", "sucursal", str(branch.id), branch.name)
    db.commit()
    return RedirectResponse(f"/app/companies/{company_id}", status_code=303)



@app.get("/app/sections", response_class=HTMLResponse)
def sections_page(
    request: Request,
    q: str = "",
    company_id: OptionalQueryId = None,
    include_inactive: bool = False,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Gestión de secciones dentro de Mantenimientos, limitada a las empresas autorizadas."""
    company_ids = company_ids_for_user(db, user)
    companies_query = (
        select(Company)
        .where(Company.id.in_(company_ids), Company.status != "Archivada")
        .order_by(Company.legal_name)
        if company_ids
        else select(Company).where(False)
    )
    companies = seed_choices(db, companies_query, Company, request=request)
    active_company_ids = {company.id for company in companies}

    company_id, _ = default_labor_context(request, db, user, company_ids, company_id, None)
    if company_id is not None and company_id not in active_company_ids:
        raise HTTPException(404, "Empresa no encontrada o archivada.")
    if company_id is None and companies:
        company_id = companies[0].id
    selected_company = next((item for item in companies if item.id == company_id), None)

    sections = []
    all_sections_count = 0
    active_sections_count = 0
    employee_counts = {}
    if company_id is not None:
        all_sections_count = db.scalar(
            select(func.count(CompanySection.id)).where(CompanySection.company_id == company_id)
        ) or 0
        active_sections_count = db.scalar(
            select(func.count(CompanySection.id)).where(
                CompanySection.company_id == company_id,
                CompanySection.active.is_(True),
            )
        ) or 0

        section_query = select(CompanySection).where(CompanySection.company_id == company_id)
        if not include_inactive:
            section_query = section_query.where(CompanySection.active.is_(True))
        if q.strip():
            term = f"%{q.strip()}%"
            section_query = section_query.where(or_(
                func.cast(CompanySection.section_code, String).ilike(term),
                CompanySection.name.ilike(term),
            ))
        sections = list(db.scalars(section_query.order_by(CompanySection.section_code, CompanySection.name)))
        employee_counts = dict(db.execute(
            select(Employee.section_id, func.count(Employee.id))
            .where(Employee.company_id == company_id, Employee.section_id.is_not(None))
            .group_by(Employee.section_id)
        ).all())

    return render(
        request,
        "sections.html",
        db,
        user,
        companies=companies,
        selected_company=selected_company,
        selected_company_id=company_id,
        q=q,
        include_inactive=include_inactive,
        sections=sections,
        all_sections_count=all_sections_count,
        active_sections_count=active_sections_count,
        employee_counts=employee_counts,
        can_manage_sections=user.role in {"administrador", "contador"},
    )


@app.get("/api/sections")
def api_list_company_sections(
    company_id: int,
    include_inactive: bool = False,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    query = select(CompanySection).where(CompanySection.company_id == company.id)
    if not include_inactive:
        query = query.where(CompanySection.active.is_(True))
    sections = list(db.scalars(query.order_by(CompanySection.section_code, CompanySection.name)))
    return {
        "items": [
            {
                "id": item.id,
                "company_id": item.company_id,
                "section_code": item.section_code,
                "name": item.name,
                "active": item.active,
                "updated_at": item.updated_at.isoformat() if item.updated_at else None,
                "updated_by": item.updated_by or "",
            }
            for item in sections
        ]
    }


@app.post("/api/sections", status_code=201)
async def api_create_company_section(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    payload = await _json_object(request)
    company_id = optional_int(payload.get("company_id"), field="empresa")
    if not company_id:
        raise HTTPException(422, "Seleccioná una empresa para la sección.")
    company = company_allowed(db, user, company_id)
    if company.status == "Archivada":
        raise HTTPException(409, "No se pueden agregar secciones a una empresa archivada.")
    try:
        section_code = int(str(payload.get("section_code", "")).strip())
    except (TypeError, ValueError):
        raise HTTPException(422, "El código de sección es obligatorio y debe ser numérico.")
    if section_code <= 0:
        raise HTTPException(422, "El código de sección debe ser positivo.")
    name = clean_text(payload.get("name", ""), max_length=140)
    if not name:
        raise HTTPException(422, "El nombre de la sección es obligatorio.")
    existing = list(db.scalars(select(CompanySection).where(CompanySection.company_id == company.id)))
    if any(item.section_code == section_code for item in existing):
        raise HTTPException(409, "Ese código de sección ya existe en la empresa.")
    if any(item.name.casefold() == name.casefold() for item in existing):
        raise HTTPException(409, "Ya existe una sección con ese nombre en la empresa.")
    section = CompanySection(
        company_id=company.id,
        section_code=section_code,
        name=name,
        active=True,
        updated_by=user.email,
        updated_at=datetime.now(UTC),
    )
    db.add(section)
    try:
        db.flush()
        write_audit(db, user, "crear", "seccion", str(section.id), f"{section.section_code} · {section.name}")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "El código o nombre de sección ya está registrado.") from exc
    return {
        "id": section.id, "company_id": section.company_id, "section_code": section.section_code,
        "name": section.name, "active": section.active,
        "updated_at": section.updated_at.isoformat() if section.updated_at else None,
        "updated_by": section.updated_by,
    }



@app.post("/api/sections/examples", status_code=201)
async def api_create_company_section_examples(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Carga un conjunto opcional de datos de prueba en una empresa vacía."""
    payload = await _json_object(request)
    company_id = optional_int(payload.get("company_id"), field="empresa")
    if not company_id:
        raise HTTPException(422, "Seleccioná una empresa para cargar los ejemplos.")
    company = company_allowed(db, user, company_id)
    if company.status == "Archivada":
        raise HTTPException(409, "No se pueden agregar secciones a una empresa archivada.")

    existing_count = db.scalar(
        select(func.count(CompanySection.id)).where(CompanySection.company_id == company.id)
    ) or 0
    if existing_count:
        raise HTTPException(409, "Los ejemplos solo se pueden cargar cuando la empresa no tiene secciones.")

    examples = [
        (1, "Administración"),
        (2, "Contabilidad"),
        (3, "Ventas"),
        (4, "Operaciones"),
    ]
    created = []
    try:
        for section_code, name in examples:
            section = CompanySection(
                company_id=company.id,
                section_code=section_code,
                name=name,
                active=True,
                updated_by=user.email,
                updated_at=datetime.now(UTC),
            )
            db.add(section)
            db.flush()
            write_audit(
                db,
                user,
                "crear",
                "seccion",
                str(section.id),
                f"Ejemplo inicial · {section.section_code} · {section.name}",
            )
            created.append(section)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "No se pudieron cargar los ejemplos por una duplicidad de código o nombre.") from exc

    return {
        "created": len(created),
        "items": [
            {
                "id": item.id,
                "company_id": item.company_id,
                "section_code": item.section_code,
                "name": item.name,
                "active": item.active,
                "updated_at": item.updated_at.isoformat() if item.updated_at else None,
                "updated_by": item.updated_by,
            }
            for item in created
        ],
    }


@app.put("/api/sections/{section_id}")
async def api_update_company_section(
    section_id: int,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    section = db.get(CompanySection, section_id)
    if not section:
        raise HTTPException(404, "Sección no encontrada.")
    company_allowed(db, user, section.company_id)
    payload = await _json_object(request)
    try:
        section_code = int(str(payload.get("section_code", section.section_code or "")).strip())
    except (TypeError, ValueError):
        raise HTTPException(422, "El código de sección debe ser numérico.")
    name = clean_text(payload.get("name", section.name), max_length=140)
    if section_code <= 0 or not name:
        raise HTTPException(422, "El código y nombre de la sección son obligatorios.")
    existing = list(db.scalars(select(CompanySection).where(
        CompanySection.company_id == section.company_id, CompanySection.id != section.id
    )))
    if any(item.section_code == section_code for item in existing):
        raise HTTPException(409, "Ese código de sección ya existe en la empresa.")
    if any(item.name.casefold() == name.casefold() for item in existing):
        raise HTTPException(409, "Ya existe una sección con ese nombre en la empresa.")
    section.section_code = section_code
    section.name = name
    if "active" in payload:
        section.active = str(payload["active"]).strip().lower() in {"true", "1", "yes", "on"}
    section.updated_by = user.email
    section.updated_at = datetime.now(UTC)
    write_audit(db, user, "editar", "seccion", str(section.id), f"{section.section_code} · {section.name}")
    db.commit()
    return {
        "id": section.id, "company_id": section.company_id, "section_code": section.section_code,
        "name": section.name, "active": section.active,
        "updated_at": section.updated_at.isoformat() if section.updated_at else None,
        "updated_by": section.updated_by,
    }


@app.delete("/api/sections/{section_id}")
def api_archive_company_section(
    section_id: int,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    section = db.get(CompanySection, section_id)
    if not section:
        raise HTTPException(404, "Sección no encontrada.")
    company_allowed(db, user, section.company_id)
    section.active = False
    section.updated_by = user.email
    section.updated_at = datetime.now(UTC)
    write_audit(db, user, "archivar", "seccion", str(section.id), f"{section.section_code} · {section.name}")
    db.commit()
    return {"ok": True, "id": section.id, "active": False}


@app.get("/api/employees")
def api_list_employees(
    q: str = "",
    company_id: int | None = None,
    section_id: int | None = None,
    status_value: str = "",
    include_archived: bool = False,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    query = select(Employee).where(Employee.company_id.in_(company_ids)) if company_ids else select(Employee).where(False)
    query = query.join(Company, Company.id == Employee.company_id)
    if not include_archived:
        query = query.where(Company.status != "Archivada")
    if company_id is not None:
        if company_id not in company_ids:
            raise HTTPException(404, "Empresa no encontrada.")
        query = query.where(Employee.company_id == company_id)
    if section_id is not None:
        query = query.where(Employee.section_id == section_id)
    if status_value:
        if status_value not in {"Activo", "Inactivo", "Desvinculado", "Archivado"}:
            raise HTTPException(422, "El estado seleccionado no es válido.")
        query = query.where(Employee.status == status_value)
    elif not include_archived:
        query = query.where(Employee.status != "Archivado")
    if q.strip():
        term = f"%{q.strip()}%"
        query = query.where(or_(
            Employee.full_name.ilike(term),
            Employee.document_number.ilike(term),
            Employee.position.ilike(term),
            func.cast(Employee.employee_code, String).ilike(term),
        ))
    employees = list(db.scalars(query.order_by(Employee.full_name)))
    return {"items": [_employee_api_record(db, item) for item in employees], "count": len(employees)}


@app.get("/api/employees/by-code/{employee_code}")
def api_employee_by_code(
    employee_code: int,
    company_id: int | None = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if employee_code <= 0:
        raise HTTPException(422, "El Código Legajo debe ser positivo.")
    if company_id is None:
        raise HTTPException(422, "Seleccioná la empresa para consultar el Código Legajo.")
    company = company_allowed(db, user, company_id)
    if company.status == "Archivada":
        raise HTTPException(409, "La empresa seleccionada está archivada. Seleccioná una empresa activa.")
    employee = db.scalar(select(Employee).where(
        Employee.company_id == company.id,
        Employee.employee_code == employee_code,
    ))
    if not employee:
        raise HTTPException(404, "No se encontró un funcionario con ese código en la empresa seleccionada.")
    if employee.status == "Archivado":
        raise HTTPException(409, "Código reservado por un legajo archivado. Consultá los archivados y restaurá el expediente si corresponde.")
    return _employee_api_record(db, employee) | {
        "current_salary": salary_at(db, employee, current_paraguay_date()),
    }


@app.get("/api/employees/{employee_id}")
def api_employee_by_id(
    employee_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id not in company_ids_for_user(db, user) or employee.status == "Archivado":
        raise HTTPException(404, "Funcionario no encontrado.")
    return _employee_api_record(db, employee)


@app.post("/api/employees", status_code=201)
async def api_create_employee(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    payload = await _json_object(request)
    company_id = optional_int(payload.get("company_id"), field="empresa")
    if not company_id:
        raise HTTPException(422, "Seleccioná la empresa del funcionario.")
    company = company_allowed(db, user, company_id)
    if company.status == "Archivada":
        raise HTTPException(409, "No se pueden agregar funcionarios a una empresa archivada.")
    # Serialize automatic allocations in the same company on PostgreSQL.
    # The unique constraint still protects against other concurrent writers.
    if payload.get("employee_code") is None or (isinstance(payload.get("employee_code"), str) and not payload["employee_code"].strip()):
        db.scalar(select(Company.id).where(Company.id == company.id).with_for_update())
    values = _validate_employee_payload(db, payload)
    _check_employee_uniqueness(db, values)
    employee = Employee(
        company_id=company.id,
        employee_code=values["employee_code"],
        branch_id=values["branch_id"],
        section_id=values["section_id"],
        full_name=values["full_name"],
        document_number=values["document_number"],
        birth_date=values["birth_date"],
        position=values["position"],
        admission_date=values["admission_date"],
        termination_date=values["termination_date"],
        contract_type=values["contract_type"],
        payment_frequency=values["payment_frequency"],
        base_salary=values["base_salary"],
        ips_contributor=values["ips_contributor"],
        email=values["email"],
        phone=values["phone"],
        address=values["address"],
        status=values["status"],
        notes=values["notes"],
        updated_at=datetime.now(UTC),
        updated_by=user.email,
    )
    db.add(employee)
    try:
        db.flush()
        _apply_employee_payload(db, employee, values, user)
        add_employee_event(
            db, employee, user, "Alta", "Alta de funcionario",
            f"Cargo: {employee.position}", employee.admission_date, employee.base_salary,
        )
        db.add(SalaryHistory(
            employee_id=employee.id, previous_salary=0, new_salary=employee.base_salary,
            effective_from=employee.admission_date, reason="Salario inicial", created_by=user.email,
        ))
        ensure_compliance_event(
            db, company_id=employee.company_id, employee_id=employee.id, branch_id=employee.branch_id,
            authority="REOP", event_type="Entrada", event_date=employee.admission_date, due_date=None,
            payload={"employee_id": employee.id}, created_by=user.email,
            source_key=f"employee:{employee.id}:entry:reop",
        )
        if employee.ips_contributor:
            ensure_compliance_event(
                db, company_id=employee.company_id, employee_id=employee.id, branch_id=employee.branch_id,
                authority="REI", event_type="Entrada", event_date=employee.admission_date, due_date=None,
                payload={"employee_id": employee.id}, created_by=user.email,
                source_key=f"employee:{employee.id}:entry:rei",
            )
        write_audit(db, user, "crear", "funcionario", str(employee.id), f"Legajo {employee.employee_code} · {employee.full_name}")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "El Código Legajo o la cédula ya está registrado en esa empresa.") from exc
    db.refresh(employee)
    return _employee_api_record(db, employee)


@app.put("/api/employees/{employee_id}")
async def api_update_employee(
    employee_id: int,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    employee = _employee_for_edit(db, user, employee_id)
    payload = await _json_object(request)
    if "company_id" in payload:
        try:
            requested_company_id = int(payload["company_id"])
        except (TypeError, ValueError):
            raise HTTPException(422, "El identificador de empresa no es válido.")
        if requested_company_id != employee.company_id:
            raise HTTPException(409, "La empresa de un legajo existente no se cambia desde la edición rápida.")
    merged = _employee_api_record(db, employee)
    merged.update(payload)
    merged["company_id"] = employee.company_id
    values = _validate_employee_payload(db, merged, existing=employee)
    _check_employee_uniqueness(db, values, exclude_id=employee.id)
    _apply_employee_edit(db, employee, values, user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "El código o la cédula ya está registrado en esa empresa.") from exc
    db.refresh(employee)
    return _employee_api_record(db, employee)


@app.delete("/api/employees/{employee_id}")
def obsolete_api_employee_delete(employee_id: int, user: User = Depends(require_roles("administrador", "contador")), db: Session = Depends(get_db)):
    raise HTTPException(410, "Esta ruta de eliminación directa fue retirada. Utilizá Eliminar definitivamente desde Acciones, con revisión y confirmación.")

# ---------------------------------------------------------------------------
# Mantenimientos · Exámenes médicos ocupacionales
# Solo administradores y contadores pueden consultar o administrar información
# médica. Todos los accesos se limitan a las empresas del estudio autenticado.
# ---------------------------------------------------------------------------

def _medical_exam_filtered_query(
    db: Session,
    user: User,
    *,
    q: str = "",
    employee_id: int | None = None,
    exam_type: str = "",
    result_filter: str = "",
):
    allowed_company_ids = company_ids_for_user(db, user)
    query = (
        select(MedicalExam)
        .join(Employee, Employee.id == MedicalExam.employee_id)
        .join(Company, Company.id == MedicalExam.company_id)
        .where(
            MedicalExam.company_id.in_(allowed_company_ids),
            Employee.company_id == MedicalExam.company_id,
        )
        .options(selectinload(MedicalExam.employee), selectinload(MedicalExam.company))
        if allowed_company_ids
        else select(MedicalExam).where(False)
    )
    if employee_id is not None:
        query = query.where(MedicalExam.employee_id == employee_id)
    if exam_type:
        if exam_type not in MEDICAL_EXAM_TYPES:
            raise HTTPException(422, "El tipo de examen seleccionado no es válido.")
        query = query.where(MedicalExam.exam_type == exam_type)
    if result_filter:
        if result_filter not in MEDICAL_EXAM_RESULTS:
            raise HTTPException(422, "El resultado seleccionado no es válido.")
        query = query.where(MedicalExam.result == result_filter)
    if q.strip():
        term = f"%{q.strip()[:100]}%"
        query = query.where(or_(
            MedicalExam.exam_code.ilike(term),
            Employee.full_name.ilike(term),
            Employee.document_number.ilike(term),
            func.cast(Employee.employee_code, String).ilike(term),
            Company.legal_name.ilike(term),
        ))
    return query


def _medical_exam_allowed(db: Session, user: User, exam_id: int) -> MedicalExam:
    exam = db.get(MedicalExam, exam_id)
    if not exam or exam.company_id not in company_ids_for_user(db, user):
        # No se revela si el ID existe en otra empresa/estudio.
        raise HTTPException(404, "Registro de examen médico no encontrado.")
    employee = db.get(Employee, exam.employee_id)
    if not employee or employee.company_id != exam.company_id:
        raise HTTPException(404, "Registro de examen médico no encontrado.")
    return exam


def _medical_exam_form_redirect(message: str, *, edit_id: int | None = None) -> RedirectResponse:
    query_string = f"form_error={quote(message)}"
    if edit_id is not None:
        query_string += f"&edit_id={edit_id}"
    query_string += "#medicalExamEditor"
    return RedirectResponse(f"/app/medical-exams?{query_string}", status_code=303)


@app.get("/app/medical-exams", response_class=HTMLResponse)
def medical_exams_page(
    request: Request,
    q: str = "",
    employee_id: OptionalQueryId = None,
    exam_type: str = "",
    result_filter: str = "",
    sort: str = "exam_date",
    direction: str = "asc",
    edit_id: OptionalQueryId = None,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    allowed_company_ids = company_ids_for_user(db, user)
    edit_record = _medical_exam_allowed(db, user, edit_id) if edit_id is not None else None
    employees = seed_choices(db, select(Employee)
        .join(Company, Company.id == Employee.company_id)
        .where(Employee.company_id.in_(allowed_company_ids), Company.status != "Archivada")
        .options(selectinload(Employee.company))
        .order_by(Company.legal_name, Employee.full_name), Employee, request=request, selected_ids=[edit_record.employee_id if edit_record else None]) if allowed_company_ids else []

    sort_columns = {
        "exam_code": MedicalExam.exam_code,
        "employee": Employee.full_name,
        "exam_type": MedicalExam.exam_type,
        "exam_date": MedicalExam.exam_date,
        "result": MedicalExam.result,
        "expires_on": MedicalExam.expires_on,
    }
    if sort not in sort_columns:
        sort = "exam_date"
    if direction not in {"asc", "desc"}:
        direction = "asc"

    query = _medical_exam_filtered_query(
        db, user, q=q, employee_id=employee_id, exam_type=exam_type, result_filter=result_filter
    )
    sort_column = sort_columns[sort]
    rows = list(db.scalars(
        query.order_by(sort_column.asc() if direction == "asc" else sort_column.desc(), MedicalExam.id.desc())
    ))
    today_value = date.today()
    expiry_states = {item.id: medical_exam_expiry_state(item.expires_on, today=today_value) for item in rows}

    if allowed_company_ids:
        total_count = db.scalar(select(func.count(MedicalExam.id)).where(
            MedicalExam.company_id.in_(allowed_company_ids)
        )) or 0
        expired_count = db.scalar(select(func.count(MedicalExam.id)).where(
            MedicalExam.company_id.in_(allowed_company_ids), MedicalExam.expires_on < today_value
        )) or 0
        expiring_count = db.scalar(select(func.count(MedicalExam.id)).where(
            MedicalExam.company_id.in_(allowed_company_ids),
            MedicalExam.expires_on >= today_value,
            MedicalExam.expires_on <= today_value + timedelta(days=MEDICAL_EXAM_WARNING_DAYS),
        )) or 0
    else:
        total_count = expired_count = expiring_count = 0

    return render(
        request, "medical_exams.html", db, user,
        exams=rows, employees=employees, q=q, employee_filter=employee_id,
        exam_type=exam_type, result_filter=result_filter, sort=sort, direction=direction,
        sort_options=[
            ("exam_date", "Fecha del examen"), ("expires_on", "Vencimiento"),
            ("employee", "Empleado"), ("exam_code", "Código"),
            ("exam_type", "Tipo"), ("result", "Resultado"),
        ],
        exam_types=MEDICAL_EXAM_TYPES, exam_results=MEDICAL_EXAM_RESULTS,
        expiry_states=expiry_states, today=today_value,
        total_count=total_count, expired_count=expired_count, expiring_count=expiring_count,
        edit_record=edit_record, form_error=request.query_params.get("form_error", ""),
        created=request.query_params.get("created") == "1",
        updated=request.query_params.get("updated") == "1",
        deleted=request.query_params.get("deleted") == "1",
    )


@app.post("/app/medical-exams/create")
def create_medical_exam(
    employee_id_raw: Annotated[str, Form(alias="employee_id")],
    exam_type: Annotated[str, Form()],
    exam_date_raw: Annotated[str, Form(alias="exam_date")],
    result: Annotated[str, Form()],
    expires_on_raw: Annotated[str, Form(alias="expires_on")],
    exam_code: Annotated[str, Form()] = "",
    observations: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    try:
        employee_id_value = int(employee_id_raw)
        if employee_id_value <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return _medical_exam_form_redirect("Seleccioná un empleado válido.")

    employee = db.get(Employee, employee_id_value)
    allowed_company_ids = company_ids_for_user(db, user)
    if not employee or employee.company_id not in allowed_company_ids:
        raise HTTPException(404, "Funcionario no encontrado.")
    company = company_allowed(db, user, employee.company_id)
    if company.status == "Archivada":
        return _medical_exam_form_redirect("No se pueden crear registros para una empresa archivada.")

    try:
        values = validate_medical_exam_fields(
            company_id=employee.company_id, exam_code=exam_code, exam_type=exam_type,
            exam_date_raw=exam_date_raw, result=result, expires_on_raw=expires_on_raw,
            observations=observations,
        )
    except ValueError as exc:
        return _medical_exam_form_redirect(str(exc))

    duplicate = db.scalar(select(MedicalExam.id).where(
        MedicalExam.company_id == employee.company_id, MedicalExam.exam_code == values["exam_code"]
    ))
    if duplicate:
        return _medical_exam_form_redirect("Ese código de examen ya existe en la empresa.")
    record = MedicalExam(
        company_id=employee.company_id, employee_id=employee.id, **values,
        created_by=user.email, updated_by=user.email,
    )
    db.add(record)
    try:
        db.flush()
        write_audit(db, user, "crear", "examen_medico", str(record.id),
                    f"{record.exam_code} · legajo {employee.employee_code or employee.id}")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        return _medical_exam_form_redirect("No se pudo guardar: el código de examen ya existe o los datos no son válidos.")
    return RedirectResponse("/app/medical-exams?created=1", status_code=303)


@app.post("/app/medical-exams/{exam_id}/edit")
def update_medical_exam(
    exam_id: int,
    employee_id_raw: Annotated[str, Form(alias="employee_id")],
    exam_type: Annotated[str, Form()],
    exam_date_raw: Annotated[str, Form(alias="exam_date")],
    result: Annotated[str, Form()],
    expires_on_raw: Annotated[str, Form(alias="expires_on")],
    exam_code: Annotated[str, Form()] = "",
    observations: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    record = _medical_exam_allowed(db, user, exam_id)
    try:
        employee_id_value = int(employee_id_raw)
        if employee_id_value <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return _medical_exam_form_redirect("Seleccioná un empleado válido.", edit_id=exam_id)
    employee = db.get(Employee, employee_id_value)
    if not employee or employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Funcionario no encontrado.")
    try:
        values = validate_medical_exam_fields(
            company_id=employee.company_id, exam_code=exam_code, exam_type=exam_type,
            exam_date_raw=exam_date_raw, result=result, expires_on_raw=expires_on_raw,
            observations=observations,
        )
    except ValueError as exc:
        return _medical_exam_form_redirect(str(exc), edit_id=exam_id)
    duplicate = db.scalar(select(MedicalExam.id).where(
        MedicalExam.company_id == employee.company_id,
        MedicalExam.exam_code == values["exam_code"],
        MedicalExam.id != record.id,
    ))
    if duplicate:
        return _medical_exam_form_redirect("Ese código de examen ya existe en la empresa.", edit_id=exam_id)

    old_code = record.exam_code
    record.company_id = employee.company_id
    record.employee_id = employee.id
    for key, value in values.items():
        setattr(record, key, value)
    record.updated_by = user.email
    record.updated_at = datetime.now(UTC)
    try:
        write_audit(db, user, "editar", "examen_medico", str(record.id),
                    f"{old_code} → {record.exam_code} · legajo {employee.employee_code or employee.id}")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        return _medical_exam_form_redirect("No se pudo actualizar: verificá el código y las fechas.", edit_id=exam_id)
    return RedirectResponse("/app/medical-exams?updated=1", status_code=303)


@app.post("/app/medical-exams/{exam_id}/delete")
def delete_medical_exam(
    exam_id: int,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    record = _medical_exam_allowed(db, user, exam_id)
    employee = db.get(Employee, record.employee_id)
    code = record.exam_code
    detail = f"{code} · legajo {(employee.employee_code or employee.id) if employee else record.employee_id}"
    write_audit(db, user, "eliminar", "examen_medico", str(record.id), detail)
    db.delete(record)
    db.commit()
    return RedirectResponse("/app/medical-exams?deleted=1", status_code=303)


@app.get("/app/medical-exams/export.csv")
def export_medical_exams_csv(
    q: str = "",
    employee_id: OptionalQueryId = None,
    exam_type: str = "",
    result_filter: str = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    query = _medical_exam_filtered_query(
        db, user, q=q, employee_id=employee_id, exam_type=exam_type, result_filter=result_filter
    )
    rows = list(db.scalars(query.order_by(MedicalExam.exam_date.desc(), MedicalExam.id.desc())))
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Código", "Empresa", "Empleado", "Cédula", "Tipo de examen",
                     "Fecha del examen", "Resultado", "Vigencia / vencimiento", "Estado de vigencia", "Observaciones"])
    today_value = date.today()
    for item in rows:
        writer.writerow([
            item.exam_code, item.company.legal_name, item.employee.full_name, item.employee.document_number,
            item.exam_type, item.exam_date.isoformat(), item.result, item.expires_on.isoformat(),
            medical_exam_expiry_state(item.expires_on, today=today_value), item.observations or "",
        ])
    filename = safe_download_name("Informe de examenes medicos", date.today().isoformat(), "csv")
    payload = ("\ufeff" + output.getvalue()).encode("utf-8")
    write_audit(db, user, "exportar", "informe_examenes_medicos", "", f"{len(rows)} registros")
    db.commit()
    return StreamingResponse(
        io.BytesIO(payload), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/app/medical-exams/{exam_id}/certificate.pdf")
def export_medical_exam_certificate(
    exam_id: int,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    record = _medical_exam_allowed(db, user, exam_id)
    employee = db.get(Employee, record.employee_id)
    company = db.get(Company, record.company_id)
    if not employee or not company:
        raise HTTPException(404, "Registro de examen médico no encontrado.")
    branding = db.scalar(select(CompanyBranding).where(CompanyBranding.company_id == company.id))
    primary_color = getattr(branding, "primary_color", "#173B86") if branding else "#173B86"
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(primary_color or "")):
        primary_color = "#173B86"
    body = (
        f"Código del registro: {record.exam_code}\n"
        f"Empleado: {employee.full_name}\n"
        f"Cédula de identidad: {employee.document_number}\n"
        f"Cargo: {employee.position or 'No consignado'}\n"
        f"Tipo de examen: {record.exam_type}\n"
        f"Fecha del examen: {record.exam_date.strftime('%d/%m/%Y')}\n"
        f"Resultado registrado: {record.result}\n"
        f"Vigencia / vencimiento: {record.expires_on.strftime('%d/%m/%Y')}\n"
        f"Estado de vigencia al {date.today().strftime('%d/%m/%Y')}: "
        f"{medical_exam_expiry_state(record.expires_on)}\n\n"
        f"Observaciones registradas: {record.observations or 'Sin observaciones consignadas.'}\n\n"
        "AVISO: Documento administrativo generado a partir de los datos ingresados en Digit Laboral. "
        "No constituye diagnóstico, certificado médico profesional ni reemplaza el informe emitido "
        "por el profesional o centro médico competente."
    )
    payload = build_pdf_bytes(ExportData(
        document_type="registro_examen_medico",
        title="Constancia administrativa de registro de examen médico ocupacional",
        city=company.city or "Paraguay",
        issue_date=date.today(),
        company_name=company.legal_name,
        company_ruc=company.ruc or "",
        company_address=company.address or "",
        company_phone=company.phone or "",
        company_email=company.email or "",
        legal_representative=company.legal_representative or "",
        primary_color=primary_color,
        employee_name=employee.full_name,
        employee_document=employee.document_number,
        position=employee.position or "",
        admission_date=employee.admission_date,
        body=body,
        status=record.result,
        created_by=user.email,
        created_at=record.created_at,
        metadata={"document_number": record.exam_code},
        document_footer="Documento administrativo interno. No sustituye el certificado o informe médico original.",
    ))
    filename = safe_download_name("Constancia examen medico", employee.full_name, "pdf")
    write_audit(db, user, "exportar", "constancia_examen_medico", str(record.id), record.exam_code)
    db.commit()
    return StreamingResponse(
        io.BytesIO(payload), media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/app/employees", response_class=HTMLResponse)
def employees_page(
    request: Request,
    q: str = "",
    company_id: OptionalQueryId = None,
    section_id: OptionalQueryId = None,
    status_filter: str = "",
    show_archived: bool = False,
    page: int = 1,
    page_size: int = 100,
    employee_quick: str = "all",
    employee_sort: str = "name",
    direction: str = "asc",
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    company_id, active_employee_id = default_labor_context(
        request, db, user, company_ids, company_id, None
    )
    query = select(Employee).where(Employee.company_id.in_(company_ids)) if company_ids else select(Employee).where(False)
    query = query.join(Company, Company.id == Employee.company_id)
    if not show_archived:
        query = query.where(Company.status != "Archivada")
    if company_id and company_id in company_ids:
        query = query.where(Employee.company_id == company_id)
    if active_employee_id:
        query = query.where(Employee.id == active_employee_id)
    if not show_archived and status_filter != "Archivado":
        query = query.where(Employee.status != "Archivado")
    if status_filter:
        if status_filter not in {"Activo", "Inactivo", "Desvinculado", "Archivado"}:
            raise HTTPException(422, "El estado seleccionado no es válido.")
        query = query.where(Employee.status == status_filter)
    if section_id:
        query = query.where(Employee.section_id == section_id)
    if employee_quick not in {"all", "active", "ips", "no-section", "no-ips", "exited"}:
        employee_quick = "all"
    if employee_quick == "active":
        query = query.where(Employee.status == "Activo")
    elif employee_quick == "ips":
        query = query.where(Employee.ips_contributor.is_(True))
    elif employee_quick == "no-section":
        query = query.where(Employee.section_id.is_(None))
    elif employee_quick == "no-ips":
        query = query.where(Employee.ips_contributor.is_(False))
    elif employee_quick == "exited":
        query = query.where(Employee.status == "Desvinculado")
    if q.strip():
        search = q.strip()[:180]
        term = "%" + search.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        normalized = normalize_document_number(search)
        normalized_term = "%" + normalized.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        query = query.where(or_(
            Employee.full_name.ilike(term, escape="!"),
            Employee.document_number.ilike(term, escape="!"),
            Employee.position.ilike(term, escape="!"),
            Company.legal_name.ilike(term, escape="!"),
            func.cast(Employee.employee_code, String).ilike(term, escape="!"),
            func.replace(func.replace(Employee.document_number, ".", ""), " ", "").ilike(normalized_term, escape="!") if normalized else False,
        ))
    from .employee_exit_routes import sync_due_employee_exits
    if sync_due_employee_exits(db):
        db.commit()
    total_count = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    effective_salary = salary_amount_on(current_paraguay_date()).label("effective_salary")
    sort_columns = {
        "name": func.lower(Employee.full_name), "code": Employee.employee_code,
        "company": func.lower(Company.legal_name), "section": func.lower(CompanySection.name),
        "admission": Employee.admission_date, "salary": effective_salary,
        "document": Employee.document_number, "position": func.lower(Employee.position),
        "ips": Employee.ips_contributor, "status": Employee.status,
    }
    if employee_sort not in sort_columns:
        employee_sort = "name"
    direction = "desc" if direction == "desc" else "asc"
    pager = Pagination("/app/employees", total_count, page, page_size, {
        "q": q, "company_id": company_id, "section_id": section_id, "status_filter": status_filter,
        "show_archived": show_archived, "employee_quick": employee_quick,
        "employee_sort": employee_sort, "direction": direction,
    })
    page, page_size, total_pages = pager.page, pager.page_size, pager.pages
    if employee_sort == "section":
        query = query.outerjoin(CompanySection, Employee.section_id == CompanySection.id)
    sort_column = sort_columns[employee_sort]
    sort_expression = sort_column.desc() if direction == "desc" else sort_column.asc()
    records = db.execute(
        query.options(selectinload(Employee.company), selectinload(Employee.section))
        .add_columns(effective_salary).order_by(sort_expression.nulls_last(), Employee.id.asc())
        .limit(page_size).offset((page - 1) * page_size)
    ).all()
    employees = [employee for employee, _ in records]
    salaries_by_employee = {employee.id: salary for employee, salary in records}
    # Surface other employer records for the SAME document without confusing
    # them with duplicate rows. One scoped query replaces per-row lookups.
    document_company_counts: dict[str, int] = {}
    if employees:
        page_documents = {
            normalize_document_number(item.document_number)
            for item in employees if item.document_number
        }
        if page_documents:
            from sqlalchemy import distinct
            normalized_sql = func.replace(func.replace(Employee.document_number, ".", ""), " ", "")
            linked = db.execute(
                select(normalized_sql, func.count(distinct(Employee.company_id)))
                .where(Employee.company_id.in_(company_ids), normalized_sql.in_(page_documents))
                .group_by(normalized_sql)
            ).all()
            document_company_counts = {key: int(count) for key, count in linked}
    companies_query = select(Company).where(Company.id.in_(company_ids))
    if not show_archived:
        companies_query = companies_query.where(Company.status != "Archivada")
    companies = seed_choices(db, companies_query.order_by(Company.legal_name), Company, request=request) if company_ids else []
    branch_query = select(Branch).where(Branch.company_id.in_(company_ids)).order_by(Branch.name) if company_ids else select(Branch).where(False)
    branches = list(db.scalars(branch_query))
    section_query = select(CompanySection).where(CompanySection.company_id.in_(company_ids)).order_by(CompanySection.company_id, CompanySection.section_code, CompanySection.name) if company_ids else select(CompanySection).where(False)
    sections = list(db.scalars(section_query))
    employee_profiles = {
        item.employee_id: item for item in db.scalars(
            select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id.in_([employee.id for employee in employees]))
        )
    } if employees else {}
    exits_by_employee = {}
    settlements_by_employee = {}
    if employees:
        ids = [item.id for item in employees]
        for item in db.scalars(
            select(EmployeeExit).where(EmployeeExit.employee_id.in_(ids), EmployeeExit.status != "Cancelado")
            .order_by(EmployeeExit.id.desc())
        ):
            exits_by_employee.setdefault(item.employee_id, item)
        for item in db.scalars(
            select(FinalSettlement).where(FinalSettlement.employee_id.in_(ids))
            .order_by(FinalSettlement.id.desc())
        ):
            settlements_by_employee.setdefault(item.employee_id, item)
    reactivatable_employee_ids = set()
    if user.role in {"administrador", "contador"}:
        reactivatable_employee_ids = {
            employee.id for employee in employees
            if not reactivation_issue(
                employee, company=employee.company,
                has_settlement=employee.id in settlements_by_employee,
                has_exit=employee.id in exits_by_employee,
            )
        }
    minimum_salary = db.scalar(select(LaborParameter).where(
        LaborParameter.key == "minimum_monthly_salary_general", LaborParameter.active.is_(True)
    ))
    return render(
        request, "employees.html", db, user,
        employees=employees, companies=companies, branches=branches, sections=sections,
        employee_profiles=employee_profiles, exits_by_employee=exits_by_employee,
        settlements_by_employee=settlements_by_employee, q=q, selected_company=company_id,
        reactivatable_employee_ids=reactivatable_employee_ids,
        selected_section=section_id, status_filter=status_filter, show_archived=show_archived,
        selected_employee=active_employee_id, minimum_salary=minimum_salary,
        salaries_by_employee=salaries_by_employee,
        document_company_counts=document_company_counts,
        total_count=total_count, current_page=page, total_pages=total_pages,
        selected_sort=employee_sort, sort_direction=direction,
        pager=pager, employee_quick=employee_quick,
    )



def _legacy_employee_preview_path(token: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise ValueError("Token de importación inválido.")
    return IMPORT_DIR / f"legacy_employee_{token}.json.gz"


def _save_legacy_employee_preview(token: str, payload: dict) -> None:
    path = _legacy_employee_preview_path(token)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))


def _load_legacy_employee_preview(token: str, *, max_age_hours: int = 4) -> dict:
    path = _legacy_employee_preview_path(token)
    if not path.exists():
        raise FileNotFoundError("La vista previa ya no está disponible. Volvé a subir el archivo.")
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    created_at = datetime.fromisoformat(payload["created_at"])
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=UTC)
    if created_at < datetime.now(UTC) - timedelta(hours=max_age_hours):
        path.unlink(missing_ok=True)
        raise ValueError("La vista previa expiró. Volvé a subir el archivo.")
    return payload


@app.get("/app/import/legacy-employees", response_class=HTMLResponse)
def legacy_employee_import_start(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    return render(request, "legacy_employee_import_start.html", db, user)


@app.post("/app/import/legacy-employees/preview")
async def legacy_employee_import_preview(
    file: UploadFile = File(),
    historical_only: Annotated[bool, Form()] = False,
    exclude_inconsistent_terminations: Annotated[bool, Form()] = False,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    content = await file.read(8 * 1024 * 1024 + 1)
    if len(content) > 8 * 1024 * 1024:
        raise HTTPException(413, "El archivo supera el máximo permitido de 8 MB.")
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(422, "Subí el archivo Excel histórico en formato .xlsx.")

    company_ids = company_ids_for_user(db, user)
    companies = list(db.scalars(select(Company).where(Company.id.in_(company_ids)))) if company_ids else []
    profiles = {
        item.company_id: item
        for item in db.scalars(
            select(CompanyComplianceProfile).where(CompanyComplianceProfile.company_id.in_(company_ids))
        )
    } if company_ids else {}
    branches_by_company: dict[int, Branch] = {}
    if company_ids:
        for branch in db.scalars(
            select(Branch).where(Branch.company_id.in_(company_ids), Branch.active.is_(True)).order_by(Branch.id)
        ):
            branches_by_company.setdefault(branch.company_id, branch)

    companies_by_legacy_code: dict[str, list[dict]] = {}
    for company in companies:
        if not company.legacy_code:
            continue
        profile = profiles.get(company.id)
        branch = branches_by_company.get(company.id)
        companies_by_legacy_code.setdefault(str(company.legacy_code).strip(), []).append({
            "id": company.id,
            "name": company.legal_name,
            "status": company.status,
            "branch_id": branch.id if branch else None,
            "department": profile.department if profile else "",
        })
    try:
        parsed = parse_legacy_employee_workbook(
            content,
            file.filename,
            companies_by_legacy_code,
            max_rows=15_000,
            today=date.today(),
            historical_only=historical_only,
            exclude_inconsistent_terminations=exclude_inconsistent_terminations,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    token = uuid.uuid4().hex
    payload = {
        "token": token,
        "user_id": user.id,
        "studio_id": user.studio_id or 0,
        "created_at": datetime.now(UTC).isoformat(),
        **parsed,
    }
    _save_legacy_employee_preview(token, payload)
    write_audit(
        db, user, "previsualizar", "importacion_historica_funcionarios", token,
        f"{file.filename}: {parsed['summary']['source_rows']} filas, "
        f"{parsed['summary']['importable']} legajos candidatos, {parsed['summary']['excluded']} excluidos; "
        f"solo históricos={historical_only}; excluir egresos inconsistentes={exclude_inconsistent_terminations}.",
    )
    db.commit()
    return RedirectResponse(f"/app/import/legacy-employees/{token}", status_code=303)


@app.get("/app/import/legacy-employees/{token}", response_class=HTMLResponse)
def legacy_employee_import_preview_page(
    token: str,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    try:
        preview = _load_legacy_employee_preview(token)
    except (ValueError, FileNotFoundError) as exc:
        return RedirectResponse(f"/app/import/legacy-employees?error={quote(str(exc))}", status_code=303)
    if preview["user_id"] != user.id or preview["studio_id"] != (user.studio_id or 0):
        raise HTTPException(403, "La vista previa no pertenece a esta sesión o estudio.")

    company_ids = {item["company_id"] for item in preview["candidates"]}
    visible_company_ids = set(company_ids_for_user(db, user))
    if not company_ids.issubset(visible_company_ids):
        raise HTTPException(403, "La vista previa contiene empresas fuera del estudio actual.")

    existing_pairs: set[tuple[int, str]] = set()
    if company_ids:
        existing_records = db.scalars(select(Employee).where(Employee.company_id.in_(company_ids)))
        existing_pairs = {
            (item.company_id, normalize_document_number(item.document_number))
            for item in existing_records
        }
    already_exists = sum(
        1 for item in preview["candidates"]
        if (item["company_id"], normalize_document_number(item["document_number"])) in existing_pairs
    )
    summary = dict(preview["summary"])
    summary["already_exists"] = already_exists
    summary["will_create"] = max(0, summary["importable"] - already_exists)
    return render(
        request, "legacy_employee_import_preview.html", db, user,
        token=token, filename=preview["filename"], summary=summary,
        candidates=preview["candidates"][:30], excluded=preview["excluded"],
        import_options=preview.get("options") or {},
    )


@app.post("/app/import/legacy-employees/{token}/confirm")
def legacy_employee_import_confirm(
    token: str,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    try:
        preview = _load_legacy_employee_preview(token)
    except (ValueError, FileNotFoundError) as exc:
        return RedirectResponse(f"/app/import/legacy-employees?error={quote(str(exc))}", status_code=303)
    if preview["user_id"] != user.id or preview["studio_id"] != (user.studio_id or 0):
        raise HTTPException(403, "La vista previa no pertenece a esta sesión o estudio.")

    company_ids = {item["company_id"] for item in preview["candidates"]}
    visible_company_ids = set(company_ids_for_user(db, user))
    if not company_ids.issubset(visible_company_ids):
        raise HTTPException(403, "La vista previa contiene empresas fuera del estudio actual.")

    try:
        validate_legacy_employee_policy(preview)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    existing_by_company: dict[int, set[str]] = {}
    existing_codes_by_company: dict[int, set[int]] = {}
    source_codes_by_company: dict[int, set[int]] = {}
    assigned_codes_by_company: dict[int, set[int]] = {}
    next_code_by_company: dict[int, int] = {}
    if company_ids:
        existing_records = list(db.scalars(select(Employee).where(Employee.company_id.in_(company_ids))))
        for employee in existing_records:
            existing_by_company.setdefault(employee.company_id, set()).add(
                normalize_document_number(employee.document_number)
            )
            if employee.employee_code is not None:
                existing_codes_by_company.setdefault(employee.company_id, set()).add(employee.employee_code)
        for item in preview["candidates"]:
            raw_code = str(item.get("legacy_employee_code") or "")
            if raw_code.isdigit() and int(raw_code) > 0:
                source_codes_by_company.setdefault(item["company_id"], set()).add(int(raw_code))
        for company_id in company_ids:
            existing_codes = existing_codes_by_company.get(company_id, set())
            source_codes = source_codes_by_company.get(company_id, set())
            assigned_codes_by_company[company_id] = set(existing_codes)
            next_code_by_company[company_id] = max(existing_codes | source_codes | {0}) + 1

    new_employees: list[Employee] = []
    candidate_refs: list[dict] = []
    skipped_existing = 0
    for item in preview["candidates"]:
        company_id = item["company_id"]
        document_number = normalize_document_number(item["document_number"])
        if document_number in existing_by_company.get(company_id, set()):
            skipped_existing += 1
            continue

        assigned_codes = assigned_codes_by_company.setdefault(
            company_id, set(existing_codes_by_company.get(company_id, set()))
        )
        source_codes = source_codes_by_company.get(company_id, set())
        raw_code = item.get("legacy_employee_code") or ""
        requested_code = int(raw_code) if str(raw_code).isdigit() and int(raw_code) > 0 else None
        if requested_code is not None and requested_code not in assigned_codes:
            employee_code = requested_code
        else:
            employee_code = next_code_by_company.get(company_id, 1)
            while employee_code in assigned_codes or employee_code in source_codes:
                employee_code += 1
        assigned_codes.add(employee_code)
        next_code_by_company[company_id] = max(next_code_by_company.get(company_id, 1), employee_code + 1)

        employee = Employee(
            company_id=company_id,
            branch_id=item.get("branch_id"),
            employee_code=employee_code,
            full_name=item["full_name"][:180],
            document_number=document_number[:40],
            birth_date=date.fromisoformat(item["birth_date"]) if item.get("birth_date") else None,
            position=(item.get("position") or "No informado")[:140],
            admission_date=date.fromisoformat(item["admission_date"]),
            termination_date=date.fromisoformat(item["termination_date"]) if item.get("termination_date") else None,
            contract_type="No especificado",
            payment_frequency="No especificado",
            base_salary=max(0, int(item.get("base_salary") or 0)),
            ips_contributor=bool(item.get("ips_contributor")),
            phone=(item.get("phone") or "")[:60],
            address=(item.get("address") or "")[:240],
            notes=(item.get("notes") or "")[:5000],
            status=item["status"],
            updated_at=datetime.now(UTC),
            updated_by=user.email,
        )
        new_employees.append(employee)
        candidate_refs.append(item)
        existing_by_company.setdefault(company_id, set()).add(document_number)

    try:
        db.add_all(new_employees)
        db.flush()
        profiles_to_add = []
        events_to_add = []
        for employee, item in zip(new_employees, candidate_refs):
            profile_values = item["profile"]
            profiles_to_add.append(EmployeeComplianceProfile(
                employee_id=employee.id,
                document_type=profile_values.get("document_type") or "CI",
                sex=profile_values.get("sex") or "",
                nationality=profile_values.get("nationality") or "No informado",
                marital_status=profile_values.get("marital_status") or "No informado",
                birth_place=profile_values.get("birth_place") or "",
                department=profile_values.get("department") or "",
                district=profile_values.get("district") or "",
                profession=profile_values.get("profession") or "",
                occupation_code=profile_values.get("occupation_code") or "",
                position_category=profile_values.get("position_category") or "",
                work_schedule=profile_values.get("work_schedule") or "No informado",
                shift=profile_values.get("shift") or "Diurno",
                weekly_hours=int(profile_values.get("weekly_hours") or 48),
                salary_type=profile_values.get("salary_type") or "No especificado",
                daily_hours=int(profile_values.get("daily_hours") or 8),
                ips_number=profile_values.get("ips_number") or "",
                dependent_children=int(profile_values.get("dependent_children") or 0),
                indigenous=bool(profile_values.get("indigenous")),
                disability=bool(profile_values.get("disability")),
                rei_status="Pendiente",
                reop_status="Pendiente",
                updated_at=datetime.now(UTC),
            ))
            for historical_event in item["events"]:
                events_to_add.append(EmployeeEvent(
                    employee_id=employee.id,
                    event_type=historical_event["event_type"],
                    title=historical_event["title"][:180],
                    detail=historical_event["detail"],
                    effective_date=date.fromisoformat(historical_event["effective_date"]),
                    amount=historical_event.get("amount"),
                    created_by=user.email,
                ))
        db.add_all(profiles_to_add)
        db.add_all(events_to_add)
        created_count = len(new_employees)
        write_audit(
            db, user, "confirmar", "importacion_historica_funcionarios", token,
            f"{preview['filename']}: {created_count} legajos creados; "
            f"{skipped_existing} existentes omitidos; {len(events_to_add)} eventos históricos; "
            f"{len(preview['excluded'])} excluidos; política={preview.get('options') or {}}.",
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            409,
            "La base detectó un código o documento duplicado durante la importación. No se guardó ningún registro; revisá la vista previa y volvé a intentar.",
        ) from exc
    except Exception:
        db.rollback()
        raise

    _legacy_employee_preview_path(token).unlink(missing_ok=True)
    return RedirectResponse(
        f"/app/employees?show_archived=true&legacy_imported={created_count}"
        f"&legacy_skipped={skipped_existing}&legacy_events={len(events_to_add)}"
        f"&legacy_excluded={len(preview['excluded'])}",
        status_code=303,
    )


@app.get("/app/employees/{employee_id}", response_class=HTMLResponse)
def employee_detail_page(
    employee_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Funcionario no encontrado.")
    from .employee_exit_routes import sync_due_employee_exits, latest_exit, latest_settlement
    if sync_due_employee_exits(db, employee_id=employee.id):
        db.commit()
        db.refresh(employee)
    employee_exit = latest_exit(db, employee.id)
    final_settlement = latest_settlement(db, employee.id)
    from .employee_company_change_routes import related_employers
    other_employer_records = related_employers(db, user, employee)
    events = list(db.scalars(select(EmployeeEvent).where(EmployeeEvent.employee_id == employee.id).order_by(EmployeeEvent.effective_date.desc(), EmployeeEvent.created_at.desc())))
    salaries = list(db.scalars(select(SalaryHistory).where(SalaryHistory.employee_id == employee.id).order_by(SalaryHistory.effective_from.desc(), SalaryHistory.created_at.desc(), SalaryHistory.id.desc())))
    salary_reference = current_paraguay_date()
    documents = list(db.scalars(select(Document).where(Document.employee_id == employee.id).order_by(Document.created_at.desc())))
    certificates = list(db.scalars(select(GeneratedCertificate).where(GeneratedCertificate.employee_id == employee.id).order_by(GeneratedCertificate.created_at.desc())))
    calculations = list(db.scalars(select(CalculationRecord).where(CalculationRecord.employee_id == employee.id).order_by(CalculationRecord.created_at.desc()).limit(30)))
    vacations = list(db.scalars(select(Vacation).where(Vacation.employee_id == employee.id).order_by(Vacation.period_year.desc())))
    payroll_lines = list(db.scalars(select(PayrollLine).where(PayrollLine.employee_id == employee.id).order_by(PayrollLine.id.desc()).limit(24)))
    deadlines = list(db.scalars(select(LaborDeadline).where(LaborDeadline.employee_id == employee.id).order_by(LaborDeadline.due_date)))
    from .employment_period_service import periods_for_employee
    from .models import EmploymentPeriodSalary
    saved_periods = periods_for_employee(db, employee.id)
    period_salaries = {}
    if saved_periods:
        for change in db.scalars(select(EmploymentPeriodSalary).where(
            EmploymentPeriodSalary.employment_period_id.in_([p.id for p in saved_periods])
        ).order_by(EmploymentPeriodSalary.effective_from.desc(), EmploymentPeriodSalary.id.desc())):
            period_salaries.setdefault(change.employment_period_id, []).append(change)
    historical_event_details = {
        event.id: (
            historical_vacation_detail(event) if event.event_type == LEGACY_VACATION_EVENT_TYPE
            else historical_mov_detail(event) if event.event_type == LEGACY_MOV_EVENT_TYPE
            else historical_liq_detail(event) if event.event_type == LEGACY_LIQ_EVENT_TYPE
            else notice_history_detail(event)
        )
        for event in events
        if event.event_type in {LEGACY_VACATION_EVENT_TYPE, LEGACY_NOTICE_EVENT_TYPE, LEGACY_MOV_EVENT_TYPE, LEGACY_LIQ_EVENT_TYPE}
    }
    return render(
        request, "employee_detail.html", db, user, employee=employee, events=events, salaries=salaries,
        current_salary=salary_from_history(employee, salaries, salary_reference), salary_reference=salary_reference,
        documents=documents, certificates=certificates, calculations=calculations, vacations=vacations,
        payroll_lines=payroll_lines, deadlines=deadlines,
        employee_profile=_employee_profile(db, employee.id),
        employee_exit=employee_exit, final_settlement=final_settlement,
        other_employer_records=other_employer_records,
        can_reactivate=user.role in {"administrador", "contador"} and not reactivation_issue(
            employee, company=employee.company,
            has_settlement=final_settlement is not None, has_exit=employee_exit is not None,
        ),
        historical_event_details=historical_event_details,
        unified_periods=unified_employment_timeline(saved_periods, historical_employment_periods(events)),
        saved_periods=saved_periods, period_salaries=period_salaries,
    )


@app.post("/app/employees/{employee_id}/events")
def add_employee_event_action(
    employee_id: int,
    event_type: Annotated[str, Form()],
    title: Annotated[str, Form()],
    effective_date: Annotated[date, Form()],
    detail: Annotated[str, Form()] = "",
    amount: Annotated[int | None, Form()] = None,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    add_employee_event(db, employee, user, event_type.strip(), title.strip(), detail.strip(), effective_date, amount)
    write_audit(db, user, "crear", "evento_funcionario", str(employee.id), title.strip())
    db.commit()
    return RedirectResponse(f"/app/employees/{employee.id}#timeline", status_code=303)


@app.get("/app/import/employees/template.xlsx")
def employee_import_template(user: User = Depends(require_user)):
    data = build_employee_template()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=plantilla_funcionarios_digit_laboral.xlsx"},
    )


@app.post("/app/import/employees/preview")
async def employee_import_preview(
    company_id: Annotated[int, Form()],
    file: UploadFile = File(),
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    content = await file.read(8 * 1024 * 1024 + 1)
    if len(content) > 8 * 1024 * 1024:
        raise HTTPException(413, "El archivo supera el máximo permitido de 8 MB.")
    try:
        rows = parse_employee_import(content, file.filename or "archivo.xlsx", settings.max_import_rows)
    except ValueError as exc:
        return RedirectResponse(f"/app/employees?import_error={quote(str(exc))}", status_code=303)
    token = uuid.uuid4().hex
    preview = ImportPreview(
        company_id=company.id, studio_id=user.studio_id or 0, user_id=user.id,
        created_at=datetime.now(UTC).isoformat(), filename=file.filename or "archivo", rows=rows,
    )
    save_preview(IMPORT_DIR, token, preview)
    write_audit(db, user, "previsualizar", "importacion_funcionarios", token, f"{company.legal_name}: {len(rows)} filas")
    db.commit()
    return RedirectResponse(f"/app/import/employees/{token}", status_code=303)


@app.get("/app/import/employees/{token}", response_class=HTMLResponse)
def employee_import_preview_page(
    token: str, request: Request, user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    try:
        preview = load_preview(IMPORT_DIR, token)
    except (ValueError, FileNotFoundError) as exc:
        return RedirectResponse(f"/app/employees?import_error={quote(str(exc))}", status_code=303)
    if preview.user_id != user.id or preview.studio_id != (user.studio_id or 0):
        raise HTTPException(403)
    company = company_allowed(db, user, preview.company_id)
    existing_employees = {}
    for item in db.scalars(select(Employee).where(Employee.company_id == company.id)):
        normalized_document = normalize_document_number(item.document_number)
        if normalized_document:
            existing_employees.setdefault(normalized_document, item)
    existing_documents = set(existing_employees)
    duplicate_count = sum(row.data.get("document_number") in existing_documents for row in preview.rows if row.valid)
    salary_change_count = sum(
        1 for row in preview.rows
        if row.valid
        and row.data.get("document_number") in existing_employees
        and int(row.data.get("base_salary") or 0) != existing_employees[row.data["document_number"]].base_salary
    )
    return render(
        request, "employee_import_preview.html", db, user, token=token, preview=preview, company=company,
        duplicate_count=duplicate_count, existing_documents=existing_documents,
        existing_employees=existing_employees, salary_change_count=salary_change_count,
    )


@app.post("/app/import/employees/{token}/confirm")
def employee_import_confirm(
    token: str,
    duplicate_action: Annotated[str, Form()] = "skip",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    try:
        preview = load_preview(IMPORT_DIR, token)
    except (ValueError, FileNotFoundError) as exc:
        return RedirectResponse(f"/app/employees?import_error={quote(str(exc))}", status_code=303)
    if preview.user_id != user.id or preview.studio_id != (user.studio_id or 0):
        raise HTTPException(403)
    company = company_allowed(db, user, preview.company_id)
    existing_employees = {}
    for item in db.scalars(select(Employee).where(Employee.company_id == company.id)):
        normalized_document = normalize_document_number(item.document_number)
        if normalized_document:
            existing_employees.setdefault(normalized_document, item)
    created = updated = skipped = salary_changes_requires_request = 0
    for row in preview.rows:
        if not row.valid:
            skipped += 1
            continue
        data = row.data
        document_number = normalize_document_number(data.get("document_number"))
        if not document_number:
            skipped += 1
            continue
        employee = existing_employees.get(document_number)
        if employee and duplicate_action != "update":
            skipped += 1
            continue
        admission = date.fromisoformat(data["admission_date"])
        birth = date.fromisoformat(data["birth_date"]) if data.get("birth_date") else None
        if employee:
            # Los archivos pueden actualizar la ficha, pero no el salario vigente.
            # Cualquier diferencia debe tramitarse con una solicitud salarial aprobada.
            if int(data.get("base_salary") or 0) != employee.base_salary:
                salary_changes_requires_request += 1
            employee.full_name = data["full_name"]
            employee.position = data["position"]
            employee.admission_date = admission
            employee.birth_date = birth
            employee.contract_type = data["contract_type"]
            employee.payment_frequency = data["payment_frequency"]
            employee.ips_contributor = data["ips_contributor"]
            employee.email = data["email"]
            employee.phone = data["phone"]
            employee.address = data["address"]
            employee.notes = data["notes"]
            employee.updated_at = datetime.now(UTC)
            employee.updated_by = user.email
            add_employee_event(db, employee, user, "Importación", "Datos actualizados por importación", f"Archivo: {preview.filename}")
            updated += 1
        else:
            employee = Employee(
                company_id=company.id, employee_code=_next_employee_code(db, company.id),
                full_name=data["full_name"], document_number=data["document_number"],
                birth_date=birth, position=data["position"], admission_date=admission,
                contract_type=data["contract_type"], payment_frequency=data["payment_frequency"],
                base_salary=data["base_salary"], ips_contributor=data["ips_contributor"],
                email=data["email"], phone=data["phone"], address=data["address"], notes=data["notes"],
                updated_at=datetime.now(UTC), updated_by=user.email,
            )
            db.add(employee)
            db.flush()
            existing_employees[document_number] = employee
            add_employee_event(db, employee, user, "Alta", "Funcionario importado", f"Archivo: {preview.filename}", admission, employee.base_salary)
            db.add(SalaryHistory(
                employee_id=employee.id, previous_salary=0, new_salary=employee.base_salary,
                effective_from=admission, reason="Salario inicial importado", created_by=user.email,
            ))
            created += 1
    write_audit(
        db, user, "confirmar", "importacion_funcionarios", token,
        f"{company.legal_name}: {created} creados, {updated} actualizados, {skipped} omitidos, "
        f"{salary_changes_requires_request} cambios salariales derivados a solicitud",
    )
    db.commit()
    (IMPORT_DIR / f"{token}.json").unlink(missing_ok=True)
    return RedirectResponse(
        f"/app/employees?imported={created}&updated={updated}&skipped={skipped}"
        f"&salary_changes={salary_changes_requires_request}&company_id={company.id}",
        status_code=303,
    )


@app.post("/app/employees")
def add_employee(
    company_id: Annotated[int, Form()],
    full_name: Annotated[str, Form()],
    document_number: Annotated[str, Form()],
    position_name: Annotated[str, Form(alias="position")],
    admission_date: Annotated[date, Form()],
    base_salary: Annotated[int, Form()],
    employee_code: Annotated[str, Form()] = "",
    branch_id: Annotated[str, Form()] = "",
    section_id: Annotated[str, Form()] = "",
    birth_date: Annotated[str, Form()] = "",
    contract_type: Annotated[str, Form()] = "Tiempo indefinido",
    payment_frequency: Annotated[str, Form()] = "Mensual",
    nationality: Annotated[str, Form()] = "Paraguaya",
    marital_status: Annotated[str, Form()] = "",
    position_category: Annotated[str, Form()] = "",
    work_schedule: Annotated[str, Form()] = "",
    shift: Annotated[str, Form()] = "Diurno",
    weekly_hours: Annotated[int, Form()] = 48,
    daily_hours: Annotated[int, Form()] = 8,
    ips_number: Annotated[str, Form()] = "",
    salary_type: Annotated[str, Form()] = "Mensual",
    email: Annotated[str, Form()] = "",
    phone: Annotated[str, Form()] = "",
    address: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    ips_contributor: Annotated[str | None, Form()] = None,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    if company.status == "Archivada":
        raise HTTPException(409, "No se pueden agregar funcionarios a una empresa archivada.")
    full_name_value = full_name.strip()
    document_number_value = normalize_document_number(document_number)
    position_value = position_name.strip()
    if not full_name_value:
        raise HTTPException(400, "El nombre completo es obligatorio.")
    if len(full_name_value) > 180:
        raise HTTPException(400, "El nombre completo no puede superar los 180 caracteres.")
    if not document_number_value:
        raise HTTPException(400, "La cédula es obligatoria.")
    if len(document_number_value) > 40:
        raise HTTPException(400, "La cédula no puede superar los 40 caracteres.")
    if not position_value:
        raise HTTPException(400, "El cargo es obligatorio.")
    if len(position_value) > 140:
        raise HTTPException(400, "El cargo no puede superar los 140 caracteres.")
    if not 0 <= base_salary <= 2_147_483_647:
        raise HTTPException(400, "El salario base debe estar entre 0 y 2.147.483.647 guaraníes.")
    try:
        employee_code_value = int(str(employee_code).strip()) if str(employee_code).strip() else _next_employee_code(db, company.id)
    except (TypeError, ValueError):
        raise HTTPException(400, "El Código Legajo debe ser numérico.")
    if not 1 <= employee_code_value <= 2_147_483_647:
        raise HTTPException(400, "El Código Legajo debe ser positivo y estar dentro del límite admitido.")
    code_exists = db.scalar(select(Employee.id).where(
        Employee.company_id == company.id, Employee.employee_code == employee_code_value
    ))
    if code_exists:
        raise HTTPException(409, "Ese Código Legajo ya existe dentro de la empresa.")

    branch_id_value = optional_int(branch_id, field="sucursal")
    section_id_value = optional_int(section_id, field="sección")
    birth_date_value = optional_date(birth_date, field="fecha de nacimiento")
    if birth_date_value and (birth_date_value >= admission_date or birth_date_value > date.today()):
        raise HTTPException(400, "La fecha de nacimiento debe ser anterior al ingreso y no puede ser futura.")
    if branch_id_value is not None:
        branch = db.scalar(select(Branch).where(
            Branch.id == branch_id_value, Branch.company_id == company.id
        ))
        if not branch or not branch.active:
            raise HTTPException(400, "La sucursal seleccionada no pertenece a la empresa o está inactiva.")
    if section_id_value is not None:
        section = db.scalar(select(CompanySection).where(
            CompanySection.id == section_id_value, CompanySection.company_id == company.id,
            CompanySection.active.is_(True),
        ))
        if not section:
            raise HTTPException(400, "La sección seleccionada no pertenece a la empresa o está inactiva.")
    if not 1 <= weekly_hours <= 96:
        raise HTTPException(400, "Las horas semanales deben estar entre 1 y 96.")
    if not 1 <= daily_hours <= 24:
        raise HTTPException(400, "Las horas diarias deben estar entre 1 y 24.")
    ips_number_value = re.sub(r"[\s.-]+", "", ips_number.strip())
    if len(ips_number_value) > 80:
        raise HTTPException(400, "El número IPS del funcionario supera el máximo admitido.")
    if ips_number_value and not ips_number_value.isdigit():
        raise HTTPException(400, "El número IPS del funcionario debe contener solamente dígitos.")
    if any(
        normalize_document_number(value) == document_number_value
        for value in db.scalars(select(Employee.document_number).where(Employee.company_id == company.id))
    ):
        return RedirectResponse("/app/employees?duplicate=1", status_code=303)

    employee = Employee(
        company_id=company.id,
        employee_code=employee_code_value,
        branch_id=branch_id_value,
        section_id=section_id_value,
        full_name=full_name_value,
        document_number=document_number_value,
        birth_date=birth_date_value,
        position=position_value,
        admission_date=admission_date,
        contract_type=contract_type.strip() or "Tiempo indefinido",
        payment_frequency=payment_frequency.strip() or "Mensual",
        base_salary=base_salary,
        ips_contributor=str(ips_contributor or "").strip().lower() in {"on", "true", "1", "yes"},
        email=email.strip(),
        phone=phone.strip(),
        address=address.strip(),
        notes=notes.strip(),
        status="Activo",
        updated_at=datetime.now(UTC),
        updated_by=user.email,
    )
    db.add(employee)
    try:
        db.flush()
        profile = EmployeeComplianceProfile(
            employee_id=employee.id,
            nationality=clean_text(nationality, max_length=80) or "Paraguaya",
            marital_status=clean_text(marital_status, max_length=40),
            position_category=clean_text(position_category, max_length=100),
            work_schedule=clean_text(work_schedule, max_length=120),
            shift=clean_text(shift, max_length=60) or "Diurno",
            weekly_hours=int(weekly_hours or 48),
            daily_hours=int(daily_hours or 8),
            ips_number=ips_number_value,
            salary_type=clean_text(salary_type, max_length=40) or payment_frequency.strip() or "Mensual",
        )
        db.add(profile)
    except IntegrityError:
        db.rollback()
        return RedirectResponse("/app/employees?form_error=El+código+o+la+cédula+ya+existe+en+esa+empresa", status_code=303)
    add_employee_event(db, employee, user, "Alta", "Alta de funcionario", f"Cargo: {employee.position}", employee.admission_date, employee.base_salary)
    db.add(SalaryHistory(
        employee_id=employee.id, previous_salary=0, new_salary=employee.base_salary,
        effective_from=employee.admission_date, reason="Salario inicial", created_by=user.email,
    ))
    ensure_compliance_event(
        db, company_id=company_id, employee_id=employee.id, branch_id=employee.branch_id, authority="REOP", event_type="Entrada",
        event_date=employee.admission_date, due_date=None, payload={"employee_id": employee.id},
        created_by=user.email, source_key=f"employee:{employee.id}:entry:reop",
    )
    if employee.ips_contributor:
        ensure_compliance_event(
            db, company_id=company_id, employee_id=employee.id, branch_id=employee.branch_id, authority="REI", event_type="Entrada",
            event_date=employee.admission_date, due_date=None, payload={"employee_id": employee.id},
            created_by=user.email, source_key=f"employee:{employee.id}:entry:rei",
        )
    write_audit(db, user, "crear", "funcionario", str(employee.id), f"Legajo {employee.employee_code} · {employee.full_name}")
    db.commit()
    return RedirectResponse(f"/app/employees/{employee.id}", status_code=303)


@app.post("/app/employees/{employee_id}/edit")
def edit_employee(
    employee_id: int,
    full_name: Annotated[str, Form()],
    position_name: Annotated[str, Form(alias="position")],
    employee_code: Annotated[str | None, Form()] = None,
    document_number: Annotated[str | None, Form()] = None,
    birth_date: Annotated[str | None, Form()] = None,
    admission_date: Annotated[str | None, Form()] = None,
    branch_id: Annotated[str | None, Form()] = None,
    section_id: Annotated[str | None, Form()] = None,
    contract_type: Annotated[str | None, Form()] = None,
    payment_frequency: Annotated[str | None, Form()] = None,
    base_salary_raw: Annotated[str | None, Form(alias="base_salary")] = None,
    nationality: Annotated[str | None, Form()] = None,
    marital_status: Annotated[str | None, Form()] = None,
    position_category: Annotated[str | None, Form()] = None,
    work_schedule: Annotated[str | None, Form()] = None,
    shift: Annotated[str | None, Form()] = None,
    weekly_hours: Annotated[str | None, Form()] = None,
    daily_hours: Annotated[str | None, Form()] = None,
    ips_number: Annotated[str | None, Form()] = None,
    salary_type: Annotated[str | None, Form()] = None,
    ips_contributor: Annotated[str | None, Form()] = None,
    email: Annotated[str | None, Form()] = None,
    phone: Annotated[str | None, Form()] = None,
    address: Annotated[str | None, Form()] = None,
    notes: Annotated[str | None, Form()] = None,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    employee = _employee_for_edit(db, user, employee_id)
    merged = _employee_api_record(db, employee)
    submitted = {
        "full_name": full_name,
        "position": position_name,
        "employee_code": employee_code,
        "document_number": document_number,
        "birth_date": birth_date,
        "admission_date": admission_date,
        "branch_id": branch_id,
        "section_id": section_id,
        "contract_type": contract_type,
        "payment_frequency": payment_frequency,
        "base_salary": base_salary_raw,
        "nationality": nationality,
        "marital_status": marital_status,
        "position_category": position_category,
        "work_schedule": work_schedule,
        "shift": shift,
        "weekly_hours": weekly_hours,
        "daily_hours": daily_hours,
        "ips_number": ips_number,
        "salary_type": salary_type,
        "ips_contributor": ips_contributor,
        "email": email,
        "phone": phone,
        "address": address,
        "notes": notes,
    }
    merged.update({key: value for key, value in submitted.items() if value is not None})
    merged["company_id"] = employee.company_id
    values = _validate_employee_payload(db, merged, existing=employee)
    _check_employee_uniqueness(db, values, exclude_id=employee.id)
    _apply_employee_edit(db, employee, values, user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "El código o la cédula ya está registrado en esa empresa.")
    return RedirectResponse(f"/app/employees/{employee.id}", status_code=303)


# Keep deprecated mutation URLs rejected to prevent bypassing the exit workflow.
@app.post("/app/employees/{employee_id}/status")
def obsolete_employee_status(employee_id: int, user: User = Depends(require_roles("administrador", "contador")), db: Session = Depends(get_db)):
    raise HTTPException(410, "El cambio de estado directo fue retirado. Utilizá Registrar Egreso.")

@app.post("/app/employees/{employee_id}/delete")
def obsolete_employee_delete(employee_id: int, user: User = Depends(require_roles("administrador", "contador")), db: Session = Depends(get_db)):
    raise HTTPException(410, "Esta ruta de eliminación directa fue retirada. Utilizá Eliminar definitivamente desde Acciones, con revisión y confirmación.")

@app.get("/app/calendar", response_class=HTMLResponse)
def calendar_page(
    request: Request, company_id: OptionalQueryId = None, employee_id: OptionalQueryId = None,
    status_filter: str = "", user: User = Depends(require_user), db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request) if company_ids else []
    employees_query = select(Employee).where(Employee.company_id.in_(company_ids)) if company_ids else select(Employee).where(False)
    if company_id and company_id in company_ids:
        employees_query = employees_query.where(Employee.company_id == company_id)
    employees = seed_choices(db, employees_query.order_by(Employee.full_name), Employee, request=request)
    query = select(LaborDeadline).where(LaborDeadline.company_id.in_(company_ids)) if company_ids else select(LaborDeadline).where(False)
    if company_id and company_id in company_ids:
        query = query.where(LaborDeadline.company_id == company_id)
    if employee_id:
        query = query.where(LaborDeadline.employee_id == employee_id)
    if status_filter:
        query = query.where(LaborDeadline.status == status_filter)
    deadlines = list(db.scalars(query.order_by(LaborDeadline.due_date, LaborDeadline.priority)))
    today_value = current_paraguay_date()
    horizon = today_value + timedelta(days=60)
    selected_ids = [company_id] if company_id and company_id in company_ids else company_ids
    automatic_alerts = list(anniversary_alerts(
        db, user.studio_id, today_value, company_ids=selected_ids, employee_id=employee_id,
        calendar=True, extended=user.role in TEAM,
    ))
    vacation_query = (
        select(Vacation.start_date, Vacation.period_year, Vacation.status, Vacation.employee_id, Employee.full_name)
        .join(Employee, Employee.id == Vacation.employee_id)
        .join(Company, Company.id == Employee.company_id)
        .where(Employee.company_id.in_(selected_ids), Employee.status == "Activo", Company.status == "Activa",
               Vacation.start_date.between(today_value, horizon),
               Vacation.status.notin_(("Anulada", "Rechazada", "Cancelada")))
    )
    if employee_id is not None:
        vacation_query = vacation_query.where(Vacation.employee_id == employee_id)
    for vacation in db.execute(vacation_query):
        automatic_alerts.append({
            "date": vacation.start_date, "type": "Vacaciones", "title": vacation.full_name,
            "detail": f"Período {vacation.period_year} · {vacation.status}", "employee_id": vacation.employee_id,
        })
    automatic_alerts.sort(key=lambda item: item["date"])
    overdue_count = sum(item.status == "Pendiente" and item.due_date < today_value for item in deadlines)
    upcoming_count = sum(item.status == "Pendiente" and today_value <= item.due_date <= today_value + timedelta(days=7) for item in deadlines)
    return render(
        request, "calendar.html", db, user, today=today_value, companies=companies, employees=employees, deadlines=deadlines,
        automatic_alerts=automatic_alerts, selected_company=company_id, selected_employee=employee_id,
        status_filter=status_filter, overdue_count=overdue_count, upcoming_count=upcoming_count,
    )


@app.post("/app/calendar")
def create_deadline(
    company_id: Annotated[int, Form()], title: Annotated[str, Form()], due_date: Annotated[date, Form()],
    deadline_type: Annotated[str, Form()] = "General", priority: Annotated[str, Form()] = "Normal",
    employee_id: Annotated[int | None, Form()] = None, notes: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")), db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    employee = db.get(Employee, employee_id) if employee_id else None
    if employee and employee.company_id != company.id:
        raise HTTPException(400, "El funcionario no pertenece a la empresa seleccionada.")
    item = LaborDeadline(
        company_id=company.id, employee_id=employee.id if employee else None, title=title.strip(),
        deadline_type=deadline_type.strip(), due_date=due_date, priority=priority, notes=notes.strip(),
        created_by=user.email,
    )
    db.add(item)
    db.flush()
    if employee:
        add_employee_event(db, employee, user, "Agenda", f"Vencimiento creado: {item.title}", item.notes, item.due_date)
    write_audit(db, user, "crear", "vencimiento", str(item.id), f"{company.legal_name}: {item.title}")
    db.commit()
    return RedirectResponse("/app/calendar", status_code=303)


@app.post("/app/calendar/{deadline_id}/status")
def deadline_status(
    deadline_id: int, status_value: Annotated[str, Form(alias="status")],
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")), db: Session = Depends(get_db),
):
    item = db.get(LaborDeadline, deadline_id)
    if not item or item.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    item.status = status_value
    write_audit(db, user, "actualizar_estado", "vencimiento", str(item.id), status_value)
    db.commit()
    return RedirectResponse("/app/calendar", status_code=303)


@app.post("/app/calendar/send-reminders")
def send_calendar_reminders(
    user: User = Depends(require_roles("administrador")), db: Session = Depends(get_db),
):
    studio = db.get(Studio, user.studio_id)
    company_ids = company_ids_for_user(db, user)
    horizon = date.today() + timedelta(days=7)
    deadlines = list(db.scalars(select(LaborDeadline).where(
        LaborDeadline.company_id.in_(company_ids), LaborDeadline.status == "Pendiente",
        LaborDeadline.due_date <= horizon,
    ).order_by(LaborDeadline.due_date))) if company_ids else []
    recipients = list(db.scalars(select(User).where(
        User.studio_id == user.studio_id, User.active.is_(True), User.role.in_(["administrador", "contador"]),
    )))
    payload = [{
        "date": format_date(item.due_date), "title": item.title, "company": item.company.legal_name,
        "status": "Vencido" if item.due_date < date.today() else "Próximo",
    } for item in deadlines]
    sent = 0
    for recipient in recipients:
        try:
            if send_deadline_summary(recipient.email, studio.name if studio else "el estudio", payload):
                sent += 1
        except Exception:
            continue
    write_audit(db, user, "enviar", "recordatorios_agenda", str(user.studio_id), f"{sent} correos; {len(deadlines)} vencimientos")
    db.commit()
    return RedirectResponse(f"/app/calendar?reminders={sent}", status_code=303)


@app.get("/app/calendar.ics")
def calendar_ics(user: User = Depends(require_user), db: Session = Depends(get_db)):
    company_ids = company_ids_for_user(db, user)
    items = list(db.scalars(select(LaborDeadline).where(LaborDeadline.company_id.in_(company_ids), LaborDeadline.status == "Pendiente").order_by(LaborDeadline.due_date))) if company_ids else []
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Digit Laboral//Agenda Laboral//ES"]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    for item in items:
        lines.extend([
            "BEGIN:VEVENT", f"UID:deadline-{item.id}@digitlaboral", f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{item.due_date.strftime('%Y%m%d')}",
            f"SUMMARY:{item.title.replace(',', '\\,')}",
            f"DESCRIPTION:{(item.notes or item.deadline_type).replace(chr(10), ' ').replace(',', '\\,')}",
            "END:VEVENT",
        ])
    lines.append("END:VCALENDAR")
    return Response("\r\n".join(lines) + "\r\n", media_type="text/calendar", headers={"Content-Disposition": "attachment; filename=agenda_digit_laboral.ics"})



def _parse_optional_form_date(value: str, label: str) -> date | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(400, f"La fecha de {label} no es válida.") from exc


def _parse_optional_form_int(value: str, label: str, minimum: int = 0) -> int | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, f"El campo {label} debe ser un número entero.") from exc
    if parsed < minimum:
        raise HTTPException(400, f"El campo {label} no puede ser menor que {minimum}.")
    if parsed > 2147483647:
        raise HTTPException(400, f"El campo {label} supera el máximo admitido.")
    return parsed


def _create_in_app_notification(
    db: Session,
    background_tasks: BackgroundTasks,
    recipient: User,
    *,
    event_type: str,
    title: str,
    body: str,
    target_url: str,
    request_id: int | None = None,
    dedupe_key: str | None = None,
) -> None:
    if not recipient.active:
        return
    _, delivery, created = create_notification(
        db,
        recipient=recipient,
        event_type=event_type,
        title=title,
        body=body,
        target_url=target_url,
        request_id=request_id,
        dedupe_key=dedupe_key,
    )
    if created and delivery is not None:
        background_tasks.add_task(send_notification_delivery, delivery.id, recipient.studio_id)


def _notify_studio_team(
    db: Session,
    background_tasks: BackgroundTasks,
    company: Company,
    actor: User | None,
    *,
    event_type: str,
    title: str,
    body: str,
    target_url: str,
    request_id: int | None = None,
    only_user_id: int | None = None,
) -> None:
    query = select(User).where(
        User.studio_id == company.studio_id,
        User.active.is_(True),
        User.role.in_(("administrador", "contador", "auxiliar")),
    )
    if only_user_id is not None:
        query = query.where(User.id == only_user_id)
    for recipient in db.scalars(query.order_by(User.id)):
        if actor is not None and recipient.id == actor.id:
            continue
        _create_in_app_notification(
            db, background_tasks, recipient,
            event_type=event_type, title=title, body=body,
            target_url=target_url, request_id=request_id,
        )


def _notify_company_contacts(
    db: Session,
    background_tasks: BackgroundTasks,
    item: CompanyRequest,
    actor: User | None,
    *,
    event_type: str,
    title: str,
    body: str,
    target_url: str,
) -> None:
    company = db.get(Company, item.company_id)
    recipients: dict[int, User] = {}
    if company:
        for recipient in db.scalars(select(User).where(
            User.company_id == item.company_id,
            User.studio_id == company.studio_id,
            User.role == "empresa",
            User.active.is_(True),
        )):
            recipients[recipient.id] = recipient
    if item.requested_by_user_id:
        requester = db.get(User, item.requested_by_user_id)
        if requester and requester.active and requester.role != "empresa":
            recipients[requester.id] = requester
    for recipient in recipients.values():
        if actor is not None and recipient.id == actor.id:
            continue
        _create_in_app_notification(
            db, background_tasks, recipient,
            event_type=event_type, title=title, body=body,
            target_url=target_url, request_id=item.id,
        )


def _notify_request_counterpart(
    db: Session,
    background_tasks: BackgroundTasks,
    item: CompanyRequest,
    actor: User,
    *,
    event_type: str,
    title: str,
    body: str,
    external_visible: bool = True,
) -> None:
    company = db.get(Company, item.company_id)
    if not company:
        return
    target_url = f"/app/requests/{item.id}"
    if actor.role == "empresa" or not external_visible:
        workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
        assigned_id = workflow.assigned_user_id if workflow else None
        _notify_studio_team(
            db, background_tasks, company, actor,
            event_type=event_type, title=title, body=body,
            target_url=target_url, request_id=item.id, only_user_id=assigned_id,
        ) if assigned_id else _notify_studio_team(
            db, background_tasks, company, actor,
            event_type=event_type, title=title, body=body,
            target_url=target_url, request_id=item.id,
        )
    else:
        _notify_company_contacts(
            db, background_tasks, item, actor,
            event_type=event_type, title=title, body=body, target_url=target_url,
        )


def _sync_due_notifications_for_user(
    db: Session, background_tasks: BackgroundTasks, user: User,
) -> None:
    if user.role not in {"administrador", "contador", "auxiliar"}:
        return
    today_value = date.today()
    horizon = today_value + timedelta(days=3)
    company_ids = company_ids_for_user(db, user)
    if not company_ids:
        return
    open_statuses = ("Pendiente", "En revisión", "Falta información", "Procesando", "Aprobada")
    due_rows = list(db.execute(
        select(CompanyRequest, RequestWorkflow, Company)
        .join(RequestWorkflow, RequestWorkflow.request_id == CompanyRequest.id)
        .join(Company, Company.id == CompanyRequest.company_id)
        .where(
            CompanyRequest.company_id.in_(company_ids),
            CompanyRequest.status.in_(open_statuses),
            RequestWorkflow.due_date.is_not(None),
            RequestWorkflow.due_date <= horizon,
        )
        .order_by(RequestWorkflow.due_date, CompanyRequest.id)
    ))
    for item, workflow, company in due_rows:
        if workflow.assigned_user_id and workflow.assigned_user_id != user.id:
            continue
        dedupe_key = f"request-deadline:{item.id}:{workflow.due_date.isoformat()}:{user.id}"
        due_text = workflow.due_date.strftime("%d/%m/%Y")
        is_overdue = workflow.due_date < today_value
        _create_in_app_notification(
            db, background_tasks, user,
            event_type="solicitud_vencimiento",
            title=f"{'Plazo vencido' if is_overdue else 'Solicitud próxima a vencer'} · #{item.id}",
            body=f"El trámite «{item.subject or item.request_type}» de {company.legal_name} "
                 f"{'venció' if is_overdue else 'vence'} el {due_text}.",
            target_url=f"/app/requests/{item.id}", request_id=item.id, dedupe_key=dedupe_key,
        )



@app.post("/internal/cron/notifications")
def run_notification_cron(request: Request):
    """Run periodic notices using the web service's existing database and SMTP settings."""
    expected = settings.notification_cron_token
    authorization = request.headers.get("authorization", "")
    supplied = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    if not expected or not supplied or not hmac.compare_digest(expected, supplied):
        raise HTTPException(401, "Autorización de trabajador inválida.")

    request_notices = create_due_request_notifications()
    certificate_notices = create_due_official_certificate_notifications()
    sync_studio_reminders()
    deliveries = dispatch_notification_outbox()
    return JSONResponse({
        "ok": True,
        "request_notices_created": request_notices,
        "certificate_notices_created": certificate_notices,
        "deliveries": deliveries,
    })


@app.get("/app/notifications", response_class=HTMLResponse)
def notifications_page(
    request: Request,
    background_tasks: BackgroundTasks,
    filter_value: str = "all",
    topic: str = "", q: str = "", page: int = 1, page_size: int = 25,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if user.role == "superadmin":
        return RedirectResponse("/admin", status_code=303)
    # Materialize due-date notices when the recipient opens the inbox. A daily
    # worker can do the same sweep proactively; dedupe keys prevent repeats.
    today = current_paraguay_date()
    alerts = sync_labor_alerts(db, user, today)
    _sync_due_notifications_for_user(db, background_tasks, user)
    db.commit()
    if user.role in TEAM and user.studio_id:
        request.session["labor_reminders"] = f"{user.studio_id}:{user.id}:{today}"
    context = inbox_context(db, user, alerts, today, filter_value=filter_value, topic=topic,
                            q=q, page=page, page_size=page_size)
    return render(request, "notifications.html", db, user, **context)


@app.get("/app/notifications/unread-count")
def notifications_unread_count(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    # Refresh once per local day when the service wakes, off the dashboard request.
    if user.role in TEAM and user.studio_id:
        today = current_paraguay_date()
        marker = f"{user.studio_id}:{user.id}:{today}"
        if request.session.get("labor_reminders") != marker:
            try:
                sync_labor_alerts(db, user, today)
                db.commit()
                request.session["labor_reminders"] = marker
            except Exception:
                db.rollback()
                logger.exception("Could not refresh labor reminders for the bell")
    count = db.scalar(select(func.count(Notification.id)).where(
        *notification_scope(user),
        Notification.read_at.is_(None),
    )) or 0
    return JSONResponse({"count": count})


@app.post("/app/notifications/read-all")
def notifications_read_all(user: User = Depends(require_user), db: Session = Depends(get_db)):
    items = list(db.scalars(select(Notification).where(
        *notification_scope(user),
        Notification.read_at.is_(None),
    )))
    now = datetime.now(UTC)
    for item in items:
        item.read_at = now
    db.commit()
    return RedirectResponse("/app/notifications", status_code=303)


@app.post("/app/notifications/{notification_id}/open")
def notification_open(
    notification_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    item = db.scalar(select(Notification).where(
        Notification.id == notification_id,
        *notification_scope(user),
    ))
    if not item:
        raise HTTPException(404, "Notificación no encontrada.")
    if item.read_at is None:
        item.read_at = datetime.now(UTC)
        db.commit()
    target = item.target_url or "/app/notifications"
    if not target.startswith("/") or target.startswith("//"):
        target = "/app/notifications"
    return RedirectResponse(target, status_code=303)


@app.post("/app/notifications/{notification_id}/read")
def notification_mark_read(
    notification_id: int,
    back: Annotated[str, Form()] = "",
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    item = db.scalar(select(Notification).where(
        Notification.id == notification_id,
        *notification_scope(user),
    ))
    if not item:
        raise HTTPException(404, "Notificación no encontrada.")
    if item.read_at is None:
        item.read_at = datetime.now(UTC)
        db.commit()
    if back.startswith("/app/notifications?") and len(back) <= 2048:
        return RedirectResponse(back, status_code=303)
    return RedirectResponse("/app/notifications", status_code=303)


@app.get("/app/employees/{employee_id}/salary-change", response_class=HTMLResponse)
def employee_salary_change_form(
    employee_id: int,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    employee = db.scalar(select(Employee).join(Company).where(
        Employee.id == employee_id,
        Employee.company_id.in_(company_ids_for_user(db, user)),
        Employee.status != "Archivado",
        Company.status != "Archivada",
    ))
    if employee is None:
        raise HTTPException(404, "Funcionario no encontrado.")
    return _render_employee_salary_change(request, db, user, employee)


def _render_employee_salary_change(
    request: Request, db: Session, user: User, employee: Employee,
    *, amount: str = "", effective_date: str | None = None, error: str = "",
):
    today = current_paraguay_date()
    today_is_in_employment = employee.admission_date <= today and (
        employee.termination_date is None or today <= employee.termination_date
    )
    if effective_date is None:
        effective_date = today.isoformat() if today_is_in_employment else ""
    response = render(
        request, "employee_salary_change.html", db, user, employee=employee,
        current_salary=salary_at(db, employee, today), amount=amount,
        effective_date=effective_date, salary_error=error,
    )
    if error:
        response.status_code = 422
    return response


@app.post("/app/employees/{employee_id}/salary-change")
def save_employee_salary_change(
    employee_id: int,
    request: Request,
    amount_raw: Annotated[str, Form(alias="amount")] = "",
    effective_date_raw: Annotated[str, Form(alias="effective_date")] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    employee = _employee_for_edit(db, user, employee_id)
    if employee.company.status == "Archivada":
        raise HTTPException(404, "Funcionario no encontrado.")
    try:
        amount = _parse_optional_form_int(amount_raw, "salario", 1)
        effective_from = _parse_optional_form_date(effective_date_raw, "fecha de vigencia")
        if amount is None or effective_from is None:
            raise HTTPException(422, "Ingresá el nuevo salario y su fecha de vigencia.")
        if effective_from < employee.admission_date:
            raise HTTPException(422, "La vigencia debe comenzar en la fecha de ingreso o después.")
        if employee.termination_date and effective_from > employee.termination_date:
            raise HTTPException(422, "La vigencia debe comenzar hasta la fecha de egreso.")
    except HTTPException as exc:
        return _render_employee_salary_change(
            request, db, user, employee, amount=amount_raw, effective_date=effective_date_raw, error=exc.detail,
        )

    change = record_salary_change(
        db, employee, amount=amount, effective_from=effective_from, today=current_paraguay_date(),
        reason="Cambio salarial desde el legajo", user_email=user.email,
    )
    if change is not None:
        detail = (
            f"Gs. {format_gs(change.previous_salary)} → Gs. {format_gs(change.new_salary)} "
            f"desde el {effective_from:%d/%m/%Y}."
        )
        add_employee_event(db, employee, user, "Salario", "Cambio salarial guardado", detail, effective_from, amount)
        write_audit(db, user, "cambiar_salario", "funcionario", str(employee.id), detail)
        db.commit()
    return RedirectResponse(f"/app/employees/{employee.id}?salary_saved=1#salary-history", status_code=303)


@app.get("/app/requests", response_class=HTMLResponse)
def requests_page(
    request: Request,
    status_filter: str = "",
    company_id: OptionalQueryId = None,
    request_type: str = "",
    assigned_filter: str = "",
    overdue_only: bool = False,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request) if company_ids else []
    employees = seed_choices(db, select(Employee).where(Employee.company_id.in_(company_ids)).order_by(Employee.full_name), Employee, request=request) if company_ids else []

    allowed_statuses = {"Pendiente", "En revisión", "Falta información", "Procesando", "Aprobada", "Rechazada", "Resuelta", "Aplicada"}
    standard_types = {"Alta de funcionario", "Baja de funcionario", "Cambio salarial", "Vacaciones", "Permiso/licencia", "Documento laboral", "Otra consulta"}
    stored_types = set(db.scalars(
        select(CompanyRequest.request_type)
        .where(CompanyRequest.company_id.in_(company_ids))
        .distinct()
    )) if company_ids else set()
    allowed_types = standard_types | {str(value).strip() for value in stored_types if value and str(value).strip() and len(str(value)) <= 100}
    status_filter = status_filter if status_filter in allowed_statuses else ""
    request_type = request_type if request_type in allowed_types else ""
    if company_id not in company_ids:
        company_id = None
    # The lawyer workspace is assignment-based; query parameters cannot expose the full queue.
    if user.role == "abogado":
        assigned_filter = "mine"
    else:
        assigned_filter = "mine" if assigned_filter == "mine" and user.role != "empresa" else ""
    overdue_only = bool(overdue_only and user.role != "empresa")

    query = select(CompanyRequest).outerjoin(
        RequestWorkflow, RequestWorkflow.request_id == CompanyRequest.id
    ).where(CompanyRequest.company_id.in_(company_ids)) if company_ids else select(CompanyRequest).where(False)
    if company_id:
        query = query.where(CompanyRequest.company_id == company_id)
    if status_filter:
        query = query.where(CompanyRequest.status == status_filter)
    if request_type:
        query = query.where(CompanyRequest.request_type == request_type)
    if assigned_filter == "mine":
        query = query.where(RequestWorkflow.assigned_user_id == user.id)
    if overdue_only:
        query = query.where(
            RequestWorkflow.due_date.is_not(None),
            RequestWorkflow.due_date < date.today(),
            CompanyRequest.status.notin_({"Resuelta", "Rechazada", "Aplicada"}),
        )

    items = list(db.scalars(query.order_by(
        RequestWorkflow.due_date.asc().nullslast(),
        CompanyRequest.created_at.desc(),
    ))) if company_ids else []
    request_ids = [item.id for item in items]
    workflows = list(db.scalars(select(RequestWorkflow).where(RequestWorkflow.request_id.in_(request_ids)))) if request_ids else []
    workflow_by_request = {item.request_id: item for item in workflows}
    pending = sum(item.status not in {"Resuelta", "Rechazada", "Aplicada"} for item in items)
    overdue = sum(
        1 for workflow in workflows
        if workflow.due_date and workflow.due_date < date.today()
        and workflow.request_id in {item.id for item in items}
        and next((item.status for item in items if item.id == workflow.request_id), "") not in {"Resuelta", "Rechazada", "Aplicada"}
    )
    return render(
        request, "requests.html", db, user, items=items, companies=companies, employees=employees,
        workflow_by_request=workflow_by_request, pending=pending, overdue=overdue,
        selected_status=status_filter, selected_company=company_id, selected_type=request_type,
        assigned_filter=assigned_filter, overdue_only=overdue_only, request_types=sorted(allowed_types),
    )


def _vacation_balance(
    db: Session, employee_id: int, period_year: int, *, excluding_request_id: int | None = None,
) -> dict[str, int]:
    """Calculate annual entitlement minus used days and active approved reservations."""
    ledger_rows = list(db.scalars(
        select(Vacation).where(
            Vacation.employee_id == employee_id,
            Vacation.period_year == period_year,
            Vacation.status.notin_(("Rechazada", "Anulada", "Cancelada")),
        ).order_by(Vacation.created_at, Vacation.id)
    ))
    from .vacation_integration import ledger_entitlement
    entitled = ledger_entitlement(ledger_rows)
    used = sum(max(0, int(row.used_days or 0)) for row in ledger_rows)

    reservation_query = select(CompanyRequest).where(
        CompanyRequest.employee_id == employee_id,
        CompanyRequest.period_year == period_year,
        CompanyRequest.status == "Aprobada",
    )
    if excluding_request_id is not None:
        reservation_query = reservation_query.where(CompanyRequest.id != excluding_request_id)
    reservations = list(db.scalars(reservation_query))
    reserved = 0
    for request_item in reservations:
        if request_item.request_type.strip().casefold() != "vacaciones":
            continue
        workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == request_item.id))
        if workflow and workflow.applied:
            continue
        reserved += max(0, int(request_item.requested_days or 0))

    return {
        "entitled_days": entitled,
        "used_days": used,
        "reserved_days": reserved,
        "available_days": entitled - used - reserved,
    }


def _validate_vacation_balance(db: Session, item: CompanyRequest) -> None:
    if (
        not item.employee_id or not item.period_year or not item.requested_days
        or not item.start_date or not item.end_date
    ):
        raise HTTPException(400, "La solicitud de vacaciones necesita funcionario, periodo, días y fechas válidas.")
    balance = _vacation_balance(db, item.employee_id, item.period_year, excluding_request_id=item.id)
    if balance["entitled_days"] <= 0:
        raise HTTPException(409, "No hay saldo anual cargado para ese funcionario y periodo. Registrá primero su derecho de vacaciones.")
    if item.requested_days > balance["available_days"]:
        raise HTTPException(
            409,
            f"Saldo insuficiente: hay {max(0, balance['available_days'])} días disponibles y la solicitud requiere {item.requested_days}.",
        )


@app.get("/app/requests/vacation-balance")
def request_vacation_balance(
    employee_id: int, period_year: int, user: User = Depends(require_user), db: Session = Depends(get_db),
):
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Funcionario no encontrado.")
    if not 1900 <= period_year <= date.today().year + 2:
        raise HTTPException(400, "El año del periodo no es válido.")
    return JSONResponse(_vacation_balance(db, employee_id, period_year))


@app.post("/app/requests")
def add_request(
    background_tasks: BackgroundTasks,
    company_id: Annotated[int, Form()],
    request_type: Annotated[str, Form()],
    detail: Annotated[str, Form()],
    subject: Annotated[str, Form()] = "",
    priority: Annotated[str, Form()] = "Normal",
    employee_id_raw: Annotated[str, Form(alias="employee_id")] = "",
    effective_date_raw: Annotated[str, Form(alias="effective_date")] = "",
    start_date_raw: Annotated[str, Form(alias="start_date")] = "",
    end_date_raw: Annotated[str, Form(alias="end_date")] = "",
    period_year_raw: Annotated[str, Form(alias="period_year")] = "",
    requested_days_raw: Annotated[str, Form(alias="requested_days")] = "",
    entitled_days_raw: Annotated[str, Form(alias="entitled_days")] = "",
    amount_raw: Annotated[str, Form(alias="amount")] = "",
    leave_type_raw: Annotated[str, Form(alias="leave_type")] = "",
    hours_requested_raw: Annotated[str, Form(alias="hours_requested")] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar", "empresa")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    request_type_value = request_type.strip()
    subject_value = subject.strip()
    detail_value = detail.strip()
    priority_value = priority.strip()
    if not request_type_value or len(request_type_value) > 100:
        raise HTTPException(400, "Seleccioná un tipo de solicitud válido.")
    if not detail_value:
        raise HTTPException(400, "La descripción de la solicitud es obligatoria.")
    if len(subject_value) > 180 or len(detail_value) > 10000:
        raise HTTPException(400, "El asunto o el detalle supera el tamaño permitido.")
    if priority_value not in {"Normal", "Alta", "Urgente"}:
        raise HTTPException(400, "La prioridad seleccionada no es válida.")

    employee_id = _parse_optional_form_int(employee_id_raw, "funcionario", 1)
    employee = db.get(Employee, employee_id) if employee_id else None
    if employee_id and (not employee or employee.company_id != company.id):
        raise HTTPException(400, "El funcionario no pertenece a la empresa seleccionada.")
    effective_date = _parse_optional_form_date(effective_date_raw, "fecha efectiva")
    start_date = _parse_optional_form_date(start_date_raw, "fecha inicial")
    end_date = _parse_optional_form_date(end_date_raw, "fecha final")
    period_year = _parse_optional_form_int(period_year_raw, "año del periodo", 1900)
    requested_days = _parse_optional_form_int(requested_days_raw or entitled_days_raw, "días solicitados", 1)
    amount = _parse_optional_form_int(amount_raw, "importe", 0)
    hours_raw = (hours_requested_raw or "").strip()
    hours_requested = None
    if hours_raw:
        try:
            hours_requested = Decimal(hours_raw)
        except Exception as exc:
            raise HTTPException(400, "La cantidad de horas no es válida.") from exc
        if not hours_requested.is_finite() or hours_requested <= 0 or hours_requested > Decimal("744"):
            raise HTTPException(400, "La cantidad de horas debe ser mayor que 0 y no superar 744.")
        rounded_hours = hours_requested.quantize(Decimal("0.01"))
        if hours_requested != rounded_hours:
            raise HTTPException(400, "La cantidad de horas admite como máximo dos decimales.")
        hours_requested = rounded_hours
    if period_year is not None and period_year > date.today().year + 2:
        raise HTTPException(400, "El año del periodo está demasiado lejos.")
    if start_date and end_date and end_date < start_date:
        raise HTTPException(400, "La fecha final no puede ser anterior a la fecha inicial.")

    request_kind = request_type_value.casefold()
    if request_kind == "cambio salarial":
        if not employee or amount is None or amount <= 0 or effective_date is None:
            raise HTTPException(400, "Un cambio salarial requiere funcionario, salario mensual positivo y fecha efectiva.")
    elif request_kind == "vacaciones":
        if not employee or period_year is None or requested_days is None or not start_date or not end_date:
            raise HTTPException(400, "Una solicitud de vacaciones requiere funcionario, periodo, días solicitados y fechas desde/hasta.")
        if requested_days > 365:
            raise HTTPException(400, "Los días solicitados de vacaciones no pueden superar 365.")
        balance = _vacation_balance(db, employee.id, period_year)
        if balance["entitled_days"] <= 0:
            raise HTTPException(409, "No hay saldo anual cargado para ese funcionario y periodo. Registrá primero su derecho de vacaciones.")
        if requested_days > balance["available_days"]:
            raise HTTPException(400, f"Saldo insuficiente: hay {max(0, balance['available_days'])} días disponibles para el periodo solicitado.")
    elif request_kind in {"permiso/licencia", "permiso", "licencia"}:
        if not employee or not leave_type_raw.strip() or not start_date or not end_date:
            raise HTTPException(400, "Un permiso o licencia requiere funcionario, tipo de permiso y fechas desde/hasta.")

    item = CompanyRequest(
        company_id=company.id,
        request_type=request_type_value,
        subject=subject_value,
        detail=detail_value,
        requested_by_user_id=user.id,
        employee_id=employee.id if employee else None,
        effective_date=effective_date,
        start_date=start_date,
        end_date=end_date,
        period_year=period_year,
        requested_days=requested_days,
        amount=amount,
        leave_type=leave_type_raw.strip()[:100],
        hours_requested=hours_requested,
        priority=priority_value,
        status="Pendiente",
    )
    db.add(item)
    db.flush()
    write_audit(db, user, "crear", "solicitud", str(item.id), request_type_value)
    title = f"Nueva solicitud #{item.id}"
    body = f"{company.legal_name} registró {item.request_type.lower()}: {item.subject or item.request_type}."
    if user.role == "empresa":
        _notify_studio_team(
            db, background_tasks, company, user,
            event_type="solicitud_creada", title=title, body=body,
            target_url=f"/app/requests/{item.id}", request_id=item.id,
        )
    else:
        _notify_company_contacts(
            db, background_tasks, item, user,
            event_type="solicitud_creada", title=title,
            body="El estudio registró una nueva gestión para tu empresa.",
            target_url=f"/app/requests/{item.id}",
        )
    db.commit()
    return RedirectResponse(f"/app/requests/{item.id}", status_code=303)


@app.get("/app/requests/{request_id}", response_class=HTMLResponse)
def request_detail_page(
    request_id: int, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db),
):
    item = db.get(CompanyRequest, request_id)
    if not item or item.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Solicitud no encontrada.")
    workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
    if user.role == "abogado" and (not workflow or workflow.assigned_user_id != user.id):
        raise HTTPException(404, "Solicitud no encontrada.")
    comments_query = select(RequestComment).where(RequestComment.request_id == item.id)
    if user.role == "empresa":
        comments_query = comments_query.where(RequestComment.visibility == "Empresa")
    comments = list(db.scalars(comments_query.order_by(RequestComment.created_at)))
    attachments = list(db.scalars(select(RequestAttachment).where(RequestAttachment.request_id == item.id).order_by(RequestAttachment.created_at.desc())))
    users = list(db.scalars(select(User).where(User.studio_id == user.studio_id, User.active.is_(True), User.role != "empresa").order_by(User.full_name))) if user.studio_id else []
    return render(request, "request_detail.html", db, user, item=item, workflow=workflow, comments=comments, attachments=attachments, users=users, today=date.today())


@app.post("/app/requests/{request_id}/comments")
def add_request_comment(
    request_id: int, background_tasks: BackgroundTasks,
    body: Annotated[str, Form()], visibility: Annotated[str, Form()] = "Empresa",
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    item = db.get(CompanyRequest, request_id)
    if not item or item.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if user.role == "abogado":
        workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
        if not workflow or workflow.assigned_user_id != user.id:
            raise HTTPException(404)
    safe_visibility = "Empresa" if user.role == "empresa" else ("Interno" if visibility == "Interno" else "Empresa")
    body_value = body.strip()
    if not body_value:
        raise HTTPException(400, "El comentario no puede estar vacío.")
    if len(body_value) > 10000:
        raise HTTPException(400, "El comentario supera el máximo de 10.000 caracteres.")
    comment = RequestComment(
        request_id=item.id, user_id=user.id, author_name=user.full_name, visibility=safe_visibility, body=body_value,
    )
    db.add(comment)
    db.flush()
    write_audit(db, user, "comentar", "solicitud", str(item.id), safe_visibility)
    if safe_visibility == "Interno":
        company = db.get(Company, item.company_id)
        if company:
            _notify_studio_team(
                db, background_tasks, company, user,
                event_type="nota_interna", title=f"Nueva nota interna · Solicitud #{item.id}",
                body="Se agregó una nota interna al trámite.",
                target_url=f"/app/requests/{item.id}", request_id=item.id,
            )
    else:
        _notify_request_counterpart(
            db, background_tasks, item, user,
            event_type="comentario_solicitud", title=f"Nueva respuesta · Solicitud #{item.id}",
            body="Se agregó un comentario visible en el trámite.",
        )
    db.commit()
    return RedirectResponse(f"/app/requests/{item.id}#conversation", status_code=303)


@app.post("/app/requests/{request_id}/attachments")
async def add_request_attachment(
    request_id: int, background_tasks: BackgroundTasks,
    file: UploadFile = File(), user: User = Depends(require_user), db: Session = Depends(get_db),
):
    item = db.get(CompanyRequest, request_id)
    if not item or item.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if user.role == "abogado":
        workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
        if not workflow or workflow.assigned_user_id != user.id:
            raise HTTPException(404)
    content = await file.read(MAX_UPLOAD_SIZE + 1)
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(413, "El archivo supera el máximo permitido de 10 MB.")
    if not content:
        raise HTTPException(400, "El archivo adjunto está vacío.")
    content_type = (file.content_type or "application/octet-stream").lower()
    if content_type not in ALLOWED_UPLOAD_TYPES:
        raise HTTPException(415, "Tipo de archivo no permitido.")
    if content_type == "application/pdf" and not content.startswith(b"%PDF-"):
        raise HTTPException(415, "El contenido no corresponde a un PDF válido.")
    if content_type == "image/png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(415, "El contenido no corresponde a una imagen PNG válida.")
    if content_type == "image/jpeg" and not content.startswith(b"\xff\xd8\xff"):
        raise HTTPException(415, "El contenido no corresponde a una imagen JPEG válida.")
    if content_type in {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }:
        required_member = "word/document.xml" if content_type.endswith("wordprocessingml.document") else "xl/workbook.xml"
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                is_ooxml = required_member in archive.namelist()
        except (zipfile.BadZipFile, OSError):
            is_ooxml = False
        if not is_ooxml:
            raise HTTPException(415, "El contenido no corresponde a un documento Word o Excel válido.")
    stored_name = f"requests/{item.id}/{uuid.uuid4().hex}_{safe_filename(file.filename or 'archivo')}"
    storage.put(stored_name, content, content_type)
    attachment = RequestAttachment(
        request_id=item.id, stored_name=stored_name, original_name=safe_filename(file.filename or "archivo"),
        content_type=content_type,
        # Render's local filesystem may be ephemeral. PostgreSQL is the fallback for new uploads.
        content_bytes=content if settings.storage_backend == "local" else None,
        uploaded_by=user.email,
    )
    db.add(attachment)
    db.flush()
    write_audit(db, user, "adjuntar", "solicitud", str(item.id), attachment.original_name)
    _notify_request_counterpart(
        db, background_tasks, item, user,
        event_type="adjunto_solicitud", title=f"Nuevo archivo · Solicitud #{item.id}",
        body="Se adjuntó un archivo al trámite.",
    )
    db.commit()
    return RedirectResponse(f"/app/requests/{item.id}#attachments", status_code=303)


@app.get("/app/requests/{request_id}/attachments/{attachment_id}/download")
def download_request_attachment(
    request_id: int, attachment_id: int, user: User = Depends(require_user), db: Session = Depends(get_db),
):
    item = db.get(CompanyRequest, request_id)
    attachment = db.get(RequestAttachment, attachment_id)
    if not item or item.company_id not in company_ids_for_user(db, user) or not attachment or attachment.request_id != item.id:
        raise HTTPException(404)
    if user.role == "abogado":
        workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
        if not workflow or workflow.assigned_user_id != user.id:
            raise HTTPException(404)
    storage_key = attachment.stored_name
    if attachment.content_bytes is not None:
        content = bytes(attachment.content_bytes)
    elif storage.exists(storage_key):
        content = storage.get(storage_key)
    else:
        # Support both the current key layout and the older nested attachment directory.
        legacy_candidates = (
            UPLOAD_DIR / storage_key,
            UPLOAD_DIR / "requests" / str(item.id) / Path(storage_key).name,
        )
        root = UPLOAD_DIR.resolve()
        legacy = next(
            (
                candidate for candidate in legacy_candidates
                if candidate.resolve().is_file()
                and root in candidate.resolve().parents
            ),
            None,
        )
        if legacy is None:
            raise HTTPException(404, "Archivo no encontrado.")
        content = legacy.read_bytes()
    write_audit(db, user, "descargar", "adjunto_solicitud", str(attachment.id), attachment.original_name)
    db.commit()
    return StreamingResponse(io.BytesIO(content), media_type=attachment.content_type, headers={"Content-Disposition": f'attachment; filename="{attachment.original_name}"'})


def _request_for_update(db: Session, user: User, request_id: int) -> CompanyRequest:
    item = db.scalar(select(CompanyRequest).where(
        CompanyRequest.id == request_id,
        CompanyRequest.company_id.in_(company_ids_for_user(db, user)),
    ).with_for_update())
    if item is None:
        raise HTTPException(404, "Solicitud no encontrada.")
    return item


@app.post("/app/requests/{request_id}/status")
def request_status(
    request_id: int,
    background_tasks: BackgroundTasks,
    status_value: Annotated[str, Form(alias="status")],
    response: Annotated[str, Form()] = "",
    assigned_user_id_raw: Annotated[str, Form(alias="assigned_user_id")] = "",
    due_date_raw: Annotated[str, Form(alias="due_date")] = "",
    internal_notes: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar", "abogado")),
    db: Session = Depends(get_db),
):
    item = _request_for_update(db, user, request_id)
    existing_workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
    if user.role == "abogado" and (not existing_workflow or existing_workflow.assigned_user_id != user.id):
        raise HTTPException(404, "Solicitud no encontrada.")
    if existing_workflow and existing_workflow.applied:
        raise HTTPException(409, "Este trámite ya fue aplicado y su historial no puede modificarse.")
    valid_statuses = {"Pendiente", "En revisión", "Falta información", "Procesando", "Aprobada", "Resuelta", "Rechazada"}
    if status_value not in valid_statuses:
        raise HTTPException(400, "Estado inválido.")
    if status_value in {"Aprobada", "Rechazada"} and user.role not in {"administrador", "contador"}:
        raise HTTPException(403, "Solo un administrador o contador puede aprobar o rechazar un trámite.")
    if status_value == "Aprobada" and item.request_type.strip().casefold() == "vacaciones":
        _validate_vacation_balance(db, item)
    if item.request_type.strip().casefold() == "cambio salarial" and status_value == "Resuelta":
        raise HTTPException(409, "Un cambio salarial debe aplicarse desde su acción específica o rechazarse; no se puede cerrar como resuelto sin actualizar el legajo.")
    due_date = _parse_optional_form_date(due_date_raw, "fecha límite")
    requested_assigned_user_id = _parse_optional_form_int(assigned_user_id_raw, "responsable", 1)
    # Lawyers can work assigned cases, not assign or unassign them.
    assigned_user_id = user.id if user.role == "abogado" else requested_assigned_user_id
    company = db.get(Company, item.company_id)
    previous_status = item.status
    previous_response = item.response
    workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
    if not workflow:
        workflow = RequestWorkflow(request_id=item.id)
        db.add(workflow)
        db.flush()
    old_assigned_id = workflow.assigned_user_id
    if assigned_user_id:
        assigned = db.get(User, assigned_user_id)
        if not assigned or not company or assigned.studio_id != company.studio_id or assigned.role == "empresa" or not assigned.active:
            raise HTTPException(400, "Responsable inválido.")
        workflow.assigned_user_id = assigned.id
    else:
        workflow.assigned_user_id = None
    workflow.due_date = due_date
    workflow.internal_notes = internal_notes.strip()
    workflow.decision_notes = response.strip()
    item.status = status_value
    item.response = response.strip()
    now = datetime.now(UTC)
    if status_value in {"Resuelta", "Rechazada", "Aplicada"}:
        item.resolved_at = now
    else:
        item.resolved_at = None
    if status_value == "Aprobada":
        workflow.approved_by_user_id = user.id
        workflow.approved_at = now
    elif previous_status == "Aprobada":
        workflow.approved_by_user_id = None
        workflow.approved_at = None
    if response.strip() and response.strip() != previous_response:
        db.add(RequestComment(
            request_id=item.id, user_id=user.id, author_name=user.full_name,
            visibility="Empresa", body=response.strip(),
        ))
    if company and old_assigned_id != workflow.assigned_user_id and workflow.assigned_user_id:
        assigned = db.get(User, workflow.assigned_user_id)
        if assigned and assigned.id != user.id:
            _create_in_app_notification(
                db, background_tasks, assigned,
                event_type="solicitud_asignada", title=f"Solicitud asignada · #{item.id}",
                body=f"Se te asignó el trámite «{item.subject or item.request_type}».",
                target_url=f"/app/requests/{item.id}", request_id=item.id,
            )
    if previous_status != status_value or (response.strip() and response.strip() != previous_response):
        _notify_request_counterpart(
            db, background_tasks, item, user,
            event_type="estado_solicitud", title=f"Actualización de solicitud #{item.id}",
            body=f"El estado del trámite cambió a «{status_value}».",
        )
    write_audit(db, user, "actualizar_estado", "solicitud", str(item.id), status_value)
    db.commit()
    return RedirectResponse(f"/app/requests/{item.id}", status_code=303)


@app.post("/app/requests/{request_id}/review")
def review_request(
    request_id: int,
    background_tasks: BackgroundTasks,
    status_value: Annotated[str, Form(alias="status")],
    response: Annotated[str, Form()] = "",
    assigned_to: Annotated[str, Form()] = "",
    assigned_user_id_raw: Annotated[str, Form(alias="assigned_user_id")] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = _request_for_update(db, user, request_id)
    if status_value not in {"Aprobada", "Rechazada", "En revisión", "Falta información"}:
        raise HTTPException(400, "La decisión seleccionada no es válida.")
    if status_value == "Aprobada" and item.request_type.strip().casefold() == "vacaciones":
        _validate_vacation_balance(db, item)
    existing_workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
    if existing_workflow and existing_workflow.applied:
        raise HTTPException(409, "Este trámite ya fue aplicado y no admite nuevas decisiones.")
    company = db.get(Company, item.company_id)
    workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
    if not workflow:
        workflow = RequestWorkflow(request_id=item.id)
        db.add(workflow)
        db.flush()
    old_assigned_id = workflow.assigned_user_id
    assigned_id = _parse_optional_form_int(assigned_user_id_raw, "responsable", 1)
    if not assigned_id and assigned_to.strip():
        assigned = db.scalar(select(User).where(
            User.studio_id == user.studio_id,
            User.full_name == assigned_to.strip(),
            User.active.is_(True),
            User.role != "empresa",
        ))
        assigned_id = assigned.id if assigned else None
        if not assigned_id:
            raise HTTPException(400, "No se encontró el responsable indicado.")
    if assigned_id:
        assigned = db.get(User, assigned_id)
        if not company or not assigned or not assigned.active or assigned.studio_id != company.studio_id or assigned.role == "empresa":
            raise HTTPException(400, "Responsable inválido.")
        workflow.assigned_user_id = assigned.id
    if workflow.assigned_user_id and workflow.assigned_user_id != old_assigned_id:
        assigned_user = db.get(User, workflow.assigned_user_id)
        if assigned_user and assigned_user.id != user.id:
            _create_in_app_notification(
                db, background_tasks, assigned_user,
                event_type="solicitud_asignada",
                title=f"Solicitud asignada · #{item.id}",
                body=f"Se te asignó el trámite «{item.subject or item.request_type}».",
                target_url=f"/app/requests/{item.id}", request_id=item.id,
            )
    now = datetime.now(UTC)
    old_status = item.status
    item.status = status_value
    item.response = response.strip()
    workflow.decision_notes = response.strip()
    if status_value == "Aprobada":
        workflow.approved_by_user_id = user.id
        workflow.approved_at = now
    else:
        workflow.approved_by_user_id = None
        workflow.approved_at = None
    item.resolved_at = now if status_value == "Rechazada" else None
    if response.strip():
        db.add(RequestComment(
            request_id=item.id, user_id=user.id, author_name=user.full_name,
            visibility="Empresa", body=response.strip(),
        ))
    _notify_request_counterpart(
        db, background_tasks, item, user,
        event_type="decision_solicitud", title=f"Decisión sobre solicitud #{item.id}",
        body=f"El estudio actualizó la solicitud a «{status_value}».",
    )
    write_audit(db, user, "revisar_solicitud", "solicitud", str(item.id), f"{old_status} → {status_value}")
    db.commit()
    return RedirectResponse(f"/app/requests/{item.id}", status_code=303)


@app.post("/app/requests/{request_id}/apply")
def apply_request(
    request_id: int,
    background_tasks: BackgroundTasks,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = _request_for_update(db, user, request_id)
    workflow = db.scalar(select(RequestWorkflow).where(RequestWorkflow.request_id == item.id))
    # Idempotency check comes first: an already-applied operation remains a success
    # response even though its status is no longer "Aprobada".
    if workflow and workflow.applied:
        return RedirectResponse(f"/app/requests/{item.id}", status_code=303)
    if item.status != "Aprobada" or not workflow or not workflow.approved_at:
        raise HTTPException(409, "El trámite debe estar aprobado antes de aplicarse.")
    request_kind = item.request_type.strip().casefold()
    employee = db.get(
        Employee, item.employee_id, with_for_update=request_kind == "cambio salarial",
    ) if item.employee_id else None
    if not employee or employee.company_id != item.company_id:
        raise HTTPException(400, "La solicitud requiere un funcionario válido de la misma empresa.")

    if request_kind == "cambio salarial":
        if (
            item.amount is None or item.amount <= 0 or item.amount > 2147483647
            or item.effective_date is None
        ):
            raise HTTPException(400, "La solicitud salarial necesita un salario mensual positivo y una fecha efectiva válida.")
        effective_from = item.effective_date
        change = record_salary_change(
            db, employee, amount=item.amount, effective_from=effective_from, today=current_paraguay_date(),
            reason=f"Cambio salarial aprobado mediante solicitud #{item.id}",
            user_email=user.email,
        )
        previous_salary = change.previous_salary if change is not None else item.amount
        add_employee_event(
            db, employee, user, "Salario",
            f"Cambio salarial aplicado por solicitud #{item.id}",
            f"Salario anterior: {previous_salary}; nuevo salario: {item.amount}.",
            effective_from, item.amount,
        )
    elif request_kind == "vacaciones":
        if (
            item.period_year is None or item.requested_days is None or item.requested_days <= 0
            or item.start_date is None or item.end_date is None
        ):
            raise HTTPException(400, "La solicitud de vacaciones necesita periodo, días y fechas válidas.")
        if item.end_date > date.today():
            raise HTTPException(409, "Los días de vacaciones se registran como utilizados solo después de finalizar el periodo aprobado.")
        _validate_vacation_balance(db, item)
        ledger_rows = list(db.scalars(
            select(Vacation).where(
                Vacation.employee_id == employee.id,
                Vacation.period_year == item.period_year,
                Vacation.status.notin_(("Rechazada", "Anulada", "Cancelada")),
            ).order_by(Vacation.created_at, Vacation.id)
        ))
        remaining_to_allocate = item.requested_days
        for ledger in ledger_rows:
            capacity = max(0, int(ledger.entitled_days or 0) - int(ledger.used_days or 0))
            if capacity <= 0:
                continue
            used_now = min(capacity, remaining_to_allocate)
            ledger.used_days = int(ledger.used_days or 0) + used_now
            note = f"Uso confirmado mediante solicitud #{item.id}: {used_now} día(s), {item.start_date:%d/%m/%Y}–{item.end_date:%d/%m/%Y}."
            ledger.notes = f"{ledger.notes.rstrip()}\n{note}".strip()
            remaining_to_allocate -= used_now
            if remaining_to_allocate == 0:
                break
        if remaining_to_allocate:
            raise HTTPException(409, "No se pudo asignar el uso al saldo anual. Revisá los registros de vacaciones del periodo.")
        add_employee_event(
            db, employee, user, "Vacaciones",
            f"Vacaciones utilizadas mediante solicitud #{item.id}",
            f"Se confirmaron {item.requested_days} día(s) de vacaciones del periodo {item.period_year}, del {item.start_date:%d/%m/%Y} al {item.end_date:%d/%m/%Y}.",
            item.end_date, None,
        )
    elif request_kind in {"permiso/licencia", "permiso", "licencia"}:
        if not item.start_date or not item.end_date or not item.leave_type.strip():
            raise HTTPException(400, "El permiso o licencia necesita tipo y fechas válidas.")
        if item.end_date > date.today():
            raise HTTPException(409, "El permiso o licencia se registra en el expediente una vez finalizado el periodo aprobado.")
        hours_text = f" Duración declarada: {item.hours_requested} hora(s)." if item.hours_requested is not None else ""
        add_employee_event(
            db, employee, user, "Permiso",
            f"{item.leave_type} registrado mediante solicitud #{item.id}",
            f"Periodo: {item.start_date:%d/%m/%Y}–{item.end_date:%d/%m/%Y}.{hours_text} Motivo: {item.detail}",
            item.end_date, None,
        )
    else:
        raise HTTPException(400, "La aplicación de este tipo de trámite debe realizarse desde su módulo específico.")
    workflow.applied = True
    workflow.applied_at = datetime.now(UTC)
    item.status = "Aplicada"
    item.resolved_at = workflow.applied_at
    if request_kind == "cambio salarial":
        audit_detail = f"{previous_salary} → {item.amount}"
    elif request_kind == "vacaciones":
        audit_detail = f"{item.requested_days} días utilizados; periodo {item.period_year}"
    else:
        audit_detail = f"{item.leave_type}; {item.start_date:%d/%m/%Y}–{item.end_date:%d/%m/%Y}"
    write_audit(db, user, "aplicar_solicitud", "solicitud", str(item.id), audit_detail)
    applied_message = {
        "cambio salarial": "El cambio salarial aprobado fue aplicado al legajo del funcionario.",
        "vacaciones": f"Se confirmaron {item.requested_days} día(s) de vacaciones como utilizados y se actualizó el saldo del periodo {item.period_year}.",
        "permiso/licencia": "El permiso/licencia aprobado quedó registrado en la línea de tiempo del funcionario.",
        "permiso": "El permiso aprobado quedó registrado en la línea de tiempo del funcionario.",
        "licencia": "La licencia aprobada quedó registrada en la línea de tiempo del funcionario.",
    }.get(request_kind, "El trámite aprobado fue aplicado al expediente laboral.")
    _notify_request_counterpart(
        db, background_tasks, item, user,
        event_type="solicitud_aplicada", title=f"Trámite completado · Solicitud #{item.id}",
        body=applied_message,
    )
    db.commit()
    return RedirectResponse(f"/app/requests/{item.id}", status_code=303)


CALCULATION_MODULES = {
    "salary": {"title": "Salarios", "eyebrow": "CÁLCULO DE SALARIOS", "description": "Ingresá haberes, descuentos y base de IPS para revisar el bruto, el aporte y el neto estimado."},
    "hours": {"title": "Horas y recargos", "eyebrow": "CÁLCULO DE HORAS", "description": "Calculá el valor hora con una jornada y un multiplicador previamente revisados."},
    "aguinaldo": {"title": "Cálculo de aguinaldo", "eyebrow": "AGUINALDO · ARTS. 243/244", "description": "Estimá la doceava parte de las remuneraciones computables del periodo."},
    "vacation": {"title": "Cálculo de vacaciones", "eyebrow": "VACACIONES · ARTS. 218/220", "description": "Estimá la remuneración de vacaciones con base y días revisados."},
    "notice": {"title": "Cálculo de preaviso", "eyebrow": "PREAVISO · ARTS. 87/90/92", "description": "Estimá el importe a partir de la base promedio y los días que correspondan al caso."},
}


def _employee_annual_coverage(db: Session, company: Company, employee: Employee, year: int, today: date):
    """Build coverage from payroll rows and saved monthly salary calculations."""
    period_start, period_end = f"{year:04d}-01", f"{year:04d}-12"
    payroll_rows = db.execute(
        select(Payroll, PayrollLine)
        .join(PayrollLine, PayrollLine.payroll_id == Payroll.id)
        .where(
            Payroll.company_id == company.id,
            PayrollLine.employee_id == employee.id,
            Payroll.period >= period_start,
            Payroll.period <= period_end,
        )
        .order_by(Payroll.period)
    ).all()
    payroll_by_period = {}
    for payroll, line in payroll_rows:
        gross_components = (
            line.base_salary + line.overtime + line.commissions
            + line.bonuses + line.other_income
        )
        amounts_consistent = (
            min(line.base_salary, line.overtime, line.commissions, line.bonuses, line.other_income) >= 0
            and line.gross >= 0
            and line.gross == gross_components
        )
        payroll_by_period[payroll.period] = {
            "status": payroll.status,
            "gross": line.gross,
            "base_salary": line.base_salary,
            "amounts_consistent": amounts_consistent,
        }
    # Informes → Liquidación de Salarios persiste en CalculationRecord, no
    # necesariamente en Payroll/PayrollLine. Consolidar una sola versión por
    # trabajador/mes, priorizando aprobados sobre borradores y sin sumar
    # rectificaciones u otros recibos duplicados.
    from .aguinaldo_salary_evidence import salary_calculation_evidence
    from .salary_data import APPROVED

    saved_records = list(db.scalars(
        select(CalculationRecord).where(
            CalculationRecord.company_id == company.id,
            CalculationRecord.employee_id == employee.id,
            CalculationRecord.calculation_type.in_(("salary", "suite_salary")),
            CalculationRecord.reference_period.like(f"{year:04d}-%"),
            CalculationRecord.status != "Anulado",
        ).order_by(CalculationRecord.created_at.desc(), CalculationRecord.id.desc())
    ))
    saved_salary_periods = {str(item.reference_period) for item in saved_records if item.reference_period}
    salary_calculations_by_period = {}
    for saved_record in saved_records:
        period = str(saved_record.reference_period or "")
        if not period:
            continue
        candidate = salary_calculation_evidence(saved_record)
        current = salary_calculations_by_period.get(period)
        if current is None or (candidate["status"] in APPROVED and current["status"] not in APPROVED):
            salary_calculations_by_period[period] = candidate
    return build_annual_coverage(
        year=year,
        admission_date=employee.admission_date,
        termination_date=employee.termination_date,
        payroll_by_period=payroll_by_period,
        saved_salary_periods=saved_salary_periods,
        salary_calculations_by_period=salary_calculations_by_period,
        today=today,
    )


@app.get("/app/calculations/periodos", response_class=HTMLResponse)
def calculation_period_coverage(
    request: Request,
    company_id: int | None = None,
    employee_id: int | None = None,
    year: int | None = None,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    """Show monthly record coverage without treating missing data as zero."""
    today = current_paraguay_date()
    target_year = year or today.year
    if target_year < 1900 or target_year > today.year:
        raise HTTPException(422, "Seleccioná un año entre 1900 y el año actual.")
    company_ids = company_ids_for_user(db, user)
    company_id, employee_id = default_labor_context(
        request, db, user, company_ids, company_id, employee_id
    )
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request) if company_ids else []
    employees = seed_choices(db, select(Employee).where(Employee.company_id.in_(company_ids)).order_by(Employee.full_name), Employee, request=request) if company_ids else []
    selected_company = None
    selected_employee = None
    coverage = None
    if employee_id:
        selected_employee = db.get(Employee, employee_id)
        if not selected_employee or selected_employee.company_id not in company_ids:
            raise HTTPException(404, "Funcionario no encontrado en tu espacio de trabajo.")
        if company_id and selected_employee.company_id != company_id:
            raise HTTPException(400, "El funcionario no pertenece a la empresa seleccionada.")
        company_id = selected_employee.company_id
    if company_id:
        selected_company = company_allowed(db, user, company_id)
    if selected_employee and selected_company:
        coverage = _employee_annual_coverage(db, selected_company, selected_employee, target_year, today)
    return render(
        request,
        "period_coverage.html",
        db,
        user,
        companies=companies,
        employees=employees,
        selected_company=company_id,
        selected_employee=employee_id,
        selected_company_name=selected_company.legal_name if selected_company else "",
        selected_employee_name=selected_employee.full_name if selected_employee else "",
        year=target_year,
        today=today,
        coverage=coverage,
        format_gs=format_gs,
    )


@app.get("/api/calculations/preaviso-proposal")
def notice_proposal_api(
    company_id: int, employee_id: int, reference_date: str,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    from .notice_service import NoticeError, notice_proposal, reference_date_from
    company = company_allowed(db, user, company_id)
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id != company.id:
        raise HTTPException(404, "Funcionario no encontrado en la empresa seleccionada.")
    try:
        proposal = notice_proposal(db, employee, reference_date_from({"reference_date": reference_date}))
    except NoticeError as exc:
        raise HTTPException(422, str(exc)) from None
    return JSONResponse(proposal, headers={"Cache-Control": "no-store"})


@app.get("/app/calculations", response_class=HTMLResponse)
def calculations_page(
    request: Request,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    tipo: str | None = None,
    reuse_history: bool = False,
    year: int | None = None,
    reference_date: str | None = None,
    reference_period: str | None = None,
    history_page: int = 1,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    if tipo and tipo not in CALCULATION_MODULES:
        raise HTTPException(404, "Calculadora no encontrada.")
    if tipo == "salary":
        # Un único cálculo completo: conservar enlaces DOS/anteriores y
        # reutilizar el motor profesional con sus documentos y auditoría.
        destination = "/app/liquidaciones?tipo=salary"
        if company_id is not None:
            destination += f"&company_id={company_id}"
        if employee_id is not None:
            destination += f"&employee_id={employee_id}"
        if reference_period:
            destination += "&month=" + quote(reference_period, safe="")
        return RedirectResponse(destination, status_code=303)
    company_ids = company_ids_for_user(db, user)
    company_id, employee_id = default_labor_context(
        request, db, user, company_ids, company_id, employee_id
    )
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request, selected_ids=[company_id]) if company_ids else []
    # Preaviso también consulta antecedentes DOS de personas ya desvinculadas.
    # Otros cálculos conservan exclusivamente el selector de funcionarios activos.
    employees_query = (
        select(Employee).where(Employee.company_id.in_(company_ids))
        if tipo == "notice" and company_ids
        else select(Employee).where(Employee.company_id.in_(company_ids), Employee.status == "Activo")
        if company_ids else select(Employee).where(False)
    )
    employees = seed_choices(db, employees_query.order_by(Employee.full_name), Employee, request=request, selected_ids=[employee_id])
    trace_filters = history_filter_params(request.query_params)
    # The calculation index only renders module cards, not the history table.
    unified_calculations = calculation_history_page(
        db, company_ids, tipo=tipo, company_id=company_id,
        employee_id=employee_id, page=history_page, page_size=40, **trace_filters,
    ) if tipo else {"page": 1, "pages": 1, "rows": [], "total": 0}
    history_filters = {key: value for key, value in {
        "tipo": tipo, "company_id": company_id, "employee_id": employee_id,
        "reference_date": reference_date if tipo == "notice" else None,
    }.items() if value is not None}
    history_filters.update(trace_filters)
    history_previous_query = urlencode({**history_filters, "history_page": unified_calculations["page"] - 1})
    history_next_query = urlencode({**history_filters, "history_page": unified_calculations["page"] + 1})
    prefill_total_remunerations = 0
    prefill_notes = ""
    period_reuse_warning = ""
    prefill_year = year or current_paraguay_date().year
    if reuse_history and tipo == "aguinaldo" and company_id and employee_id:
        if prefill_year < 1900 or prefill_year > current_paraguay_date().year:
            raise HTTPException(422, "El año de reutilización debe estar entre 1900 y el año actual.")
        company = company_allowed(db, user, company_id)
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id != company.id:
            raise HTTPException(404, "Funcionario no encontrado en la empresa seleccionada.")
        coverage = _employee_annual_coverage(db, company, employee, prefill_year, current_paraguay_date())
        prefill_total_remunerations = coverage["suggested_total"]
        period_reuse_warning = coverage["coverage_note"] + " " + coverage["legal_note"]
        prefill_notes = (
            f"Propuesta desde historial de nóminas {prefill_year}: suma bruta de nóminas cerradas y consistentes "
            f"Gs. {format_gs(prefill_total_remunerations)}; cobertura {coverage['closed_count']}/"
            f"{coverage['expected_count']} periodos esperados. Revisar conceptos computables, ajustes y anticipos."
        )
    selected_employee_record = db.get(Employee, employee_id) if employee_id else None
    if selected_employee_record and (
        selected_employee_record.company_id not in company_ids
        or (company_id and selected_employee_record.company_id != company_id)
    ):
        raise HTTPException(404, "Funcionario no encontrado en la empresa seleccionada.")
    historical_vacation_overview = (
        historical_vacation_summary(db, selected_employee_record.id)
        if tipo == "vacation" and selected_employee_record else None
    )
    historical_notice_overview = (
        notice_history_summary(db, selected_employee_record.id)
        if tipo == "notice" and selected_employee_record else None
    )
    minimum_salary = get_parameter(db, "minimum_monthly_salary_general", 0)
    calculation_salary_default = (
        salary_at(db, selected_employee_record, current_paraguay_date())
        if selected_employee_record else int(minimum_salary or 0)
    )
    notice_data, notice_error = None, ""
    notice_reference = current_paraguay_date()
    if tipo == "notice":
        from .notice_service import NoticeError, notice_proposal, notice_results, reference_date_from
        try:
            if reference_date or reference_period:
                notice_reference = reference_date_from({"reference_date": reference_date, "reference_period": reference_period})
            notice_data = notice_proposal(db, selected_employee_record, notice_reference)
            notice_data["initial_results"] = notice_results(Decimal(calculation_salary_default), notice_data["days"], notice_data["rule"]["legal_basis"])
        except NoticeError as exc:
            notice_error = str(exc)
    return render(
        request,
        "calculations.html",
        db,
        user,
        companies=companies,
        employees=employees,
        unified_calculations=unified_calculations,
        history_previous_query=history_previous_query,
        history_next_query=history_next_query,
        selected_company=company_id,
        selected_employee=employee_id,
        ips_rate=get_parameter(db, "ips_employee_rate_general", 9),
        minimum_salary=minimum_salary,
        calculation_salary_default=calculation_salary_default,
        notice_proposal=notice_data,
        notice_error=notice_error,
        notice_reference=notice_reference,
        hourly_reference=get_parameter(db, "minimum_hourly_wage_general", 0),
        calculation_labels={key: calculation_label(key) for key in ("salary", "hours", "aguinaldo", "vacation", "notice")},
        active_calculation_type=tipo or "",
        calculation_module=CALCULATION_MODULES.get(tipo),
        prefill_total_remunerations=prefill_total_remunerations,
        prefill_notes=prefill_notes,
        period_reuse_warning=period_reuse_warning,
        prefill_year=prefill_year,
        historical_vacation_overview=historical_vacation_overview,
        historical_notice_overview=historical_notice_overview,
        notice_selected_non_active=bool(
            tipo == "notice" and selected_employee_record
            and selected_employee_record.status != "Activo"
        ),
    )


@app.post("/app/calculations")
def save_calculation(
    request: Request,
    calculation_type: Annotated[str, Form()],
    company_id: Annotated[int, Form()],
    employee_id: Annotated[int | None, Form()] = None,
    reference_period: Annotated[str, Form()] = "",
    gross: Annotated[int, Form()] = 0,
    other_income: Annotated[int, Form()] = 0,
    other_discount: Annotated[int, Form()] = 0,
    ips_base: Annotated[int | None, Form()] = None,
    apply_ips: Annotated[str | None, Form()] = None,
    salary: Annotated[int, Form()] = 0,
    monthly_hours: Annotated[float, Form()] = 240,
    hours_quantity: Annotated[float, Form()] = 0,
    multiplier: Annotated[float, Form()] = 1,
    total_remunerations: Annotated[int, Form()] = 0,
    days: Annotated[float, Form()] = 0,
    notes: Annotated[str, Form()] = "",
    days_worked: Annotated[int | None, Form()] = None,
    hours_worked: Annotated[Decimal | None, Form()] = None,
    payment_method: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    employee = db.get(Employee, employee_id) if employee_id else None
    if employee and employee.company_id != company.id:
        raise HTTPException(400, "El funcionario no pertenece a la empresa seleccionada.")
    if employee:
        current_salary = salary_at(db, employee, current_paraguay_date())
        salary = salary or current_salary
        gross = gross or current_salary
    minimum_scale = None
    minimum_salary_for_calc = None
    if calculation_type == "vacation":
        minimum_scale = minimum_wage_for_period(reference_period.strip(), "general_day")
        if minimum_scale.get("amount") is None:
            raise HTTPException(
                422,
                "No hay una escala general histórica disponible para ese mes. Seleccioná un período con mínimo publicado; si corresponde una escala especial, usá el motor profesional y documentá la base.",
            )
        minimum_salary_for_calc = int(minimum_scale["amount"])
    inputs, results, amount = calculate_values(
        calculation_type=calculation_type,
        ips_rate=get_parameter(db, "ips_employee_rate_general", 9),
        gross=gross,
        other_income=other_income,
        other_discount=other_discount,
        ips_base=ips_base,
        apply_ips=apply_ips == "on",
        salary=salary,
        monthly_hours=monthly_hours,
        hours_quantity=hours_quantity,
        multiplier=multiplier,
        total_remunerations=total_remunerations,
        days=days,
        reference_period=reference_period,
        minimum_salary=minimum_salary_for_calc,
    )
    if minimum_scale is not None:
        inputs.update({
            "minimum_wage_category": "general_day",
            "minimum_wage_label": minimum_scale.get("label"),
            "minimum_wage_rule": minimum_scale.get("rule_label"),
            "minimum_wage_source": minimum_scale.get("source"),
            "minimum_wage_effective_from": (
                minimum_scale["effective_from"].isoformat()
                if minimum_scale.get("effective_from") else None
            ),
        })
    if calculation_type == "salary":
        if days_worked is not None:
            if not (0 <= days_worked <= 31):
                raise HTTPException(422, "Días trabajados fuera del rango 0-31.")
            inputs["days_worked"] = days_worked
        if hours_worked is not None:
            if not hours_worked.is_finite() or not Decimal("0") <= hours_worked <= Decimal("744"):
                raise HTTPException(422, "Horas ordinarias reales fuera del rango 0-744.")
            inputs["hours_worked"] = str(hours_worked)
        if payment_method.strip():
            inputs["payment_method"] = clean_text(payment_method, max_length=100)
    item = CalculationRecord(
        company_id=company.id,
        employee_id=employee.id if employee else None,
        calculation_type=calculation_type,
        reference_period=reference_period.strip()[:20],
        input_json=json.dumps(inputs, ensure_ascii=False, separators=(",", ":")),
        result_json=json.dumps(results, ensure_ascii=False, separators=(",", ":")),
        amount=amount,
        status="Revisar",
        source="Cálculo automático",
        notes=notes.strip(),
        created_by=user.email,
    )
    db.add(item)
    db.flush()
    write_audit(db, user, "guardar", "calculo", str(item.id), f"{calculation_label(calculation_type)} · Gs. {format_gs(amount)}")
    db.commit()
    return RedirectResponse(f"/app/calculations?tipo={quote(calculation_type)}&saved={item.id}&company_id={company.id}" + (f"&employee_id={employee.id}" if employee else ""), status_code=303)


def _revalidate_calculation_before_approval(item: CalculationRecord, db: Session) -> None:
    """Recompute persisted inputs before an accounting calculation is approved."""
    try:
        saved_inputs = json.loads(item.input_json or "{}")
        saved_results = json.loads(item.result_json or "{}")
        if not isinstance(saved_inputs, dict) or not isinstance(saved_results, dict):
            raise ValueError("Entradas y resultados deben ser objetos")
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(409, "El cálculo guardado no contiene entradas y resultados válidos. Volvé a calcularlo.") from exc

    # Only professional snapshots carry the kind and dates required by this
    # validator. Historical schemas retain their original exact-replay checks.
    if item.source == "Centro laboral" and saved_inputs.get("kind") in {"salary", "settlement", "vacation", "notice"} and item.employee_id and item.status not in {"Aprobado", "Validado"}:
        from .employment_period_service import validate_professional_period
        worker = db.get(Employee, item.employee_id)
        if worker and worker.company_id == item.company_id:
            try:
                link = validate_professional_period(db, worker, saved_inputs)
                from .employment_period_service import periods_for_employee
                all_periods = periods_for_employee(db,worker.id)
                effective = [p for p in all_periods if p.status in {"Vigente","Cerrado"}]
                if len(effective)>1 and (link is None or str(saved_inputs.get("employment_period_id"))!=str(link.id)
                        or saved_results.get("employment_period_id")!=link.id):
                    raise ValueError("El cálculo no conserva el vínculo laboral verificado; volvé a calcularlo.")
                if saved_inputs.get("kind")=="salary" and link:
                    from .partial_month_salary import verify_partial_salary
                    from .same_month_rehire import needs_partial_evidence, mixed_month_context
                    first=date.fromisoformat(saved_inputs["month"]+"-01")
                    last=first.replace(day=calendar.monthrange(first.year,first.month)[1])
                    if mixed_month_context(all_periods,first,last):
                        # Serialize approvals for the same employee; different
                        # approved links are independent, but never duplicate one.
                        db.scalar(select(Employee).where(Employee.id==worker.id).with_for_update())
                        from .salary_data import salary_query, object_json, APPROVED
                        for other in db.scalars(salary_query(worker.company_id,saved_inputs["month"],worker.id)):
                            if other.id==item.id or other.status not in APPROVED:
                                continue
                            identity=object_json(other.result_json).get("employment_period_id")
                            if identity is None or identity==link.id:
                                raise ValueError("Ya existe un recibo aprobado de este tramo o sin vínculo identificado; requiere conciliación.")
                    if needs_partial_evidence(all_periods,link,first,last):
                        partial_evidence=verify_partial_salary(link,first,last,saved_inputs)
                        if partial_evidence and (saved_results.get("partial_link_provenance")!=partial_evidence
                                or saved_results.get("employment_period_id")!=link.id):
                            raise ValueError("El respaldo de días del vínculo parcial no coincide.")
            except (ValueError, TypeError) as exc:
                raise HTTPException(409, str(exc)) from exc

    if item.calculation_type == "notice" and "notice_automation_version" in saved_inputs:
        from .notice_service import NoticeError, verify_notice_snapshot
        try:
            verify_notice_snapshot(db, item, saved_inputs, saved_results)
        except NoticeError as exc:
            raise HTTPException(409, str(exc)) from None
        return

    if item.calculation_type == "suite_salary" and item.status not in {"Aprobado", "Validado"}:
        rei_review = saved_results.get("rei_pdf_review_pending")
        if rei_review:
            if rei_review.get("monthly_proposed"):
                from .payroll_calendar import monthly_salary_type, monthly_profile_candidate
                employee = db.get(Employee,item.employee_id)
                profile = db.scalar(select(EmployeeComplianceProfile).where(
                    EmployeeComplianceProfile.employee_id==item.employee_id))
                if (not employee or not monthly_profile_candidate(employee,profile)
                        or not (monthly_salary_type(employee.payment_frequency)
                            or monthly_salary_type(getattr(profile,"salary_type",None)))):
                    raise HTTPException(409,"Confirmá la modalidad mensual en el legajo antes de aprobar.")
            if rei_review.get("reposo_pending"):
                raise HTTPException(409,"Conciliá los reposos existentes y recalculá el borrador antes de aprobar.")
        from .salary_data import verify_attendance_inheritance
        from .labor_calculator import CalculationError
        try:
            verify_attendance_inheritance(db, db.get(Employee, item.employee_id), saved_inputs)
            from .salary_novelties import verify_advance_proposal
            advance_proposal = verify_advance_proposal(db, item.company_id, item.employee_id, saved_inputs, lock=True)
            from .vacation_payment_offset import salary_offsets
            worker=db.get(Employee,item.employee_id)
            if saved_results.get("vacation_separate_pending"):
                raise CalculationError("Este borrador separa vacaciones todavía pendientes de conciliación. Confirmá el pago e IPS y volvé a calcular antes de aprobar.","days_paid")
            if worker:
                db.scalar(select(Employee).where(Employee.id==worker.id).with_for_update())
                rows=salary_offsets(db,worker,saved_inputs.get("month",""))
                if rows:
                    from .vacation_payment_offset import salary_proration_state
                    from .salary_novelties import salary_novelties
                    verified_days = None
                    if saved_inputs.get("novelties_applied") == "on":
                        novelties = salary_novelties(db,item.company_id,item.employee_id,
                            saved_inputs.get("month",""),saved_inputs.get("pay_basis") or "monthly")
                        if (novelties.get("can_apply_paid_days") and
                                saved_inputs.get("novelties_fingerprint")==novelties.get("fingerprint")):
                            verified_days=novelties.get("suggested_paid_days")
                    if salary_proration_state(saved_inputs,sum(r["amount"] for r in rows),
                            verified_absence_days=verified_days) in {"already_prorated","review"}:
                        raise CalculationError("El salario proporcional puede duplicar la imputación de vacaciones. Recalculá y conciliá antes de aprobar.","days_paid")
                if rows or saved_results.get("vacation_payment_provenance"):
                    if (rows!=saved_results.get("vacation_payment_provenance",[])
                            or sum(r["amount"] for r in rows)!=int(saved_inputs.get("vacation_paid_offset",0))
                            or sum(r.get("ips_withheld",0) for r in rows)!=int(saved_inputs.get("vacation_ips_withheld",0))):
                        raise CalculationError("El pago vacacional cambió; volvé a calcular.","advances")
                    from .salary_data import salary_query, APPROVED
                    if any(other.id!=item.id and other.status in APPROVED for other in db.scalars(salary_query(item.company_id,item.reference_period,item.employee_id))):
                        raise CalculationError("Ya existe un salario aprobado del mes; conciliá antes de imputar vacaciones.","advances")
                    if db.scalar(select(PayrollLine.id).join(Payroll).where(Payroll.company_id==item.company_id,Payroll.period==item.reference_period,PayrollLine.employee_id==item.employee_id,Payroll.status=="Cerrada")):
                        raise CalculationError("El período ya tiene una nómina cerrada; conciliá el pago.","advances")
            if advance_proposal is not None and db.scalar(select(PayrollLine.id).join(Payroll).where(Payroll.company_id==item.company_id,Payroll.period==item.reference_period,Payroll.status=="Cerrada",PayrollLine.employee_id==item.employee_id)):
                raise CalculationError("Existe nómina cerrada del período; no se reaplican anticipos.","advances")
            if advance_proposal is not None and saved_results.get("advance_provenance") != advance_proposal:
                raise CalculationError("La evidencia de anticipos no coincide con el cálculo guardado.", "advances")
        except (CalculationError,ValueError,TypeError) as exc:
            raise HTTPException(409, str(exc)) from None
        if item.source == "Centro laboral":
            from .salary_novelties import salary_novelties
            try:
                reposo_current = salary_novelties(db,item.company_id,item.employee_id,
                    saved_inputs.get("month",""),saved_inputs.get("pay_basis") or "monthly")
            except ValueError as exc:
                raise HTTPException(409,str(exc)) from None
            from .salary_reconciliation import validate_exception
            try:
                validate_exception(db, worker, saved_inputs, saved_results, reposo_current)
            except (ValueError, ArithmeticError, TypeError, KeyError, AttributeError) as exc:
                raise HTTPException(409, str(exc)) from None
            if reposo_current.get("reposo_present") and reposo_current["can_apply_paid_days"] and (
                    saved_inputs.get("novelties_applied") != "on" or
                    saved_inputs.get("novelties_fingerprint") != reposo_current["fingerprint"] or
                    str(saved_inputs.get("days_paid")) != str(reposo_current["suggested_paid_days"])):
                raise HTTPException(409,"Los días del reposo cambiaron o no fueron aplicados. Volvé a calcular.")
        if saved_inputs.get("auto_novelties_checked") == "on":
            from .salary_novelties import salary_novelties
            try:
                current = salary_novelties(db,item.company_id,item.employee_id,saved_inputs.get("month",""),saved_inputs.get("pay_basis") or "monthly")
            except ValueError as exc:
                raise HTTPException(409,str(exc)) from None
            if current["can_apply_paid_days"] and saved_inputs.get("novelties_applied") != "on" and saved_inputs.get("novelties_attendance_confirmed") != "on":
                raise HTTPException(409,"Hay nuevas ausencias sin goce aprobadas. Volvé a calcular antes de aprobar.")
            if current["advance_proposal"]["can_auto_apply"] and saved_inputs.get("advances_confirmed") != "on":
                raise HTTPException(409,"Hay nuevos anticipos entregados. Volvé a calcular antes de aprobar.")
        if saved_inputs.get("novelties_applied") == "on" or saved_inputs.get("novelties_attendance_confirmed") == "on":
            from .salary_novelties import salary_novelties
            employee = db.get(Employee, item.employee_id)
            if not employee or employee.company_id != item.company_id:
                raise HTTPException(409, "No se pudo validar la titularidad del cálculo salarial.")
            try:
                proposal = salary_novelties(
                    db, item.company_id, item.employee_id, saved_inputs.get("month", ""),
                    saved_inputs.get("pay_basis") or "monthly",
                )
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            if proposal["fingerprint"] != saved_inputs.get("novelties_fingerprint"):
                raise HTTPException(409, "Las novedades o la asistencia cambiaron desde la liquidación. Rectificá el cálculo antes de aprobar.")
            if saved_inputs.get("novelties_applied") == "on" and (
                not proposal["can_apply_paid_days"]
                or str(proposal["suggested_paid_days"]) != str(saved_inputs.get("days_paid"))
            ):
                raise HTTPException(409, "Los días remunerados ya no coinciden con los movimientos aprobados.")
            if saved_inputs.get("novelties_attendance_confirmed") == "on":
                try:
                    unchanged_hours = (
                        Decimal(proposal["observed_ordinary_hours"])
                        == Decimal(str(saved_inputs.get("hours_worked") or "0"))
                    )
                except (ValueError, ArithmeticError):
                    unchanged_hours = False
                if (not proposal["can_apply_attendance"]
                    or str(proposal["observed_worked_days"]) != str(saved_inputs.get("days_worked"))
                    or not unchanged_hours):
                    raise HTTPException(409, "Los días u horas trabajados cambiaron antes de aprobar el cálculo.")

    if item.source == "Importación Excel REOP":
        from .reop_salary_ingest import validate_imported_reop_salary_for_approval
        try:
            validate_imported_reop_salary_for_approval(db, item, saved_inputs, saved_results)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return

    legacy_general_sources = {"Cálculo automático", "Calculadora", "Calculadora v2.4"}
    if (item.source or "").strip() in legacy_general_sources:
        # Los registros históricos con fuentes conocidas (incluida la variante
        # exacta "Calculadora v2.4") solo se aprueban si el motor general
        # reproduce todos sus resultados e importe, sin alterar el snapshot.
        if (item.source or "").strip() in {"Calculadora", "Calculadora v2.4"} and item.calculation_type not in {
            "salary", "hours", "aguinaldo", "vacation", "notice",
        }:
            raise HTTPException(
                409,
                "El cálculo histórico tiene un tipo que la calculadora general no puede reproducir. "
                "Se mantiene sin aprobar; revisá sus datos originales.",
            )
        # Older snapshots omitted the IPS rate from inputs. Prefer the rate
        # saved in their result rather than silently using a potentially newer
        # configuration. Every persisted result field and the main amount must
        # still reproduce exactly; this is not a bypass of approval validation.
        legacy_inputs = "ips_rate" not in saved_inputs
        if legacy_inputs:
            historic_rate = saved_results.get("ips_rate")
            if historic_rate is None:
                historic_rate = get_parameter(db, "ips_employee_rate_general", 9)
            saved_inputs["ips_rate"] = historic_rate
        try:
            _inputs, current_results, current_amount = calculate_values(
                calculation_type=item.calculation_type,
                ips_rate=saved_inputs["ips_rate"],
                gross=saved_inputs.get("gross", 0),
                other_income=saved_inputs.get("other_income", 0),
                other_discount=saved_inputs.get("other_discount", 0),
                ips_base=saved_inputs.get("ips_base"),
                apply_ips=saved_inputs.get("apply_ips", True),
                salary=saved_inputs.get("salary", 0),
                monthly_hours=saved_inputs.get("monthly_hours", 240),
                hours_quantity=saved_inputs.get("hours_quantity", 0),
                multiplier=saved_inputs.get("multiplier", 1),
                total_remunerations=saved_inputs.get("total_remunerations", 0),
                days=saved_inputs.get("days", 0),
                reference_period=saved_inputs.get("reference_period", ""),
                minimum_salary=saved_inputs.get("minimum_salary"),
            )
        except HTTPException as exc:
            raise HTTPException(409, "Las entradas del cálculo guardado ya no superan las validaciones actuales. Recalculá antes de aprobar.") from exc
        # Calculadora v2.4 guardaba la tasa IPS en input_json, pero no
        # repetía el campo ips_rate dentro de result_json (cinco campos
        # salariales históricos). La versión actual sí lo incorpora.
        # Se permiten EXCLUSIVAMENTE esos dos esquemas conocidos: nunca se
        # omite verificar un concepto económico ni se toleran campos
        # inesperados. La compatibilidad no altera registros históricos.
        historic_salary_schema = {
            "gross_computable", "ips_base", "ips_employee", "discounts", "net",
        }
        is_v24_salary = (
            (item.source or "").strip() == "Calculadora v2.4"
            and item.calculation_type == "salary"
        )
        compatible_v24_schema = (
            is_v24_salary
            and set(saved_results) == historic_salary_schema
            and set(current_results) == historic_salary_schema | {"ips_rate"}
        )
        if compatible_v24_schema:
            results_match = all(
                current_results[key] == saved_results[key]
                for key in historic_salary_schema
            )
        else:
            results_match = (
                all(key in current_results and current_results[key] == value
                    for key, value in saved_results.items())
                if legacy_inputs else current_results == saved_results
            )
        if not results_match or current_amount != item.amount:
            raise HTTPException(
                409,
                "El importe o algún concepto guardado no coincide con la fórmula reproducida. "
                "No se aprobó; revisá o recreá el cálculo.",
            )
        return

    if item.source == "Centro laboral":
        from .labor_calculator import CalculationError as ProfessionalCalculationError, calculate as professional_calculate
        try:
            if saved_inputs.get("average_origin") == "payroll":
                from .payroll_average import verify_average_selection
                proposal = verify_average_selection(db, db.get(Employee, item.employee_id), saved_inputs)
                recorded = saved_results.get("average_provenance")
                keys = ("employee_id", "company_id", "admission_date", "window_start", "window_end",
                        "salary_type", "periods", "average_salary", "fingerprint")
                if not isinstance(recorded, dict) or any(recorded.get(key) != proposal.get(key) for key in keys):
                    raise ValueError("El respaldo del promedio no coincide con sus fuentes.")
            from .payroll_annual import SNAPSHOT_KEYS, annotate_annual, verify_annual_selection
            annual = verify_annual_selection(db, db.get(Employee, item.employee_id), saved_inputs)
            if annual:
                recorded = saved_results.get("annual_provenance")
                if not isinstance(recorded, dict) or any(recorded.get(key) != annual.get(key) for key in SNAPSHOT_KEYS):
                    raise ValueError("El respaldo de la remuneración anual no coincide con sus fuentes.")
            from .settlement_evidence import verify_judicial_document
            judicial = verify_judicial_document(db, db.get(Employee, item.employee_id), saved_inputs)
            if judicial and saved_results.get("judicial_provenance") != judicial:
                raise ValueError("El respaldo judicial adjunto cambió.")
            from .settlement_vacation_balance import verify_selection
            vacation = verify_selection(db,db.get(Employee,item.employee_id),saved_inputs)
            if vacation and saved_results.get("vacation_provenance")!={k:vacation[k] for k in ("rows","simple","double","fingerprint")}:
                raise ValueError("El respaldo vacacional cambió.")
            recognized_start = None
            if saved_results.get("seniority_provenance") is not None:
                from .recognized_seniority import verify_monetary_seniority
                from .employment_period_service import periods_for_employee, validate_professional_period
                worker = db.get(Employee,item.employee_id)
                if not worker or worker.company_id!=item.company_id or saved_inputs.get("kind")!="settlement":
                    raise ValueError("La antigüedad reconocida no corresponde al cálculo.")
                link = validate_professional_period(db,worker,saved_inputs)
                if not link:
                    raise ValueError("Falta vínculo de antigüedad reconocida.")
                evidence = verify_monetary_seniority(db,worker,link,periods_for_employee(db,worker.id),saved_inputs)
                if not evidence or evidence!=saved_results["seniority_provenance"]:
                    raise ValueError("La evidencia de antigüedad o pagos previos cambió.")
                recognized_start=date.fromisoformat(evidence["recognized_start"])
            elif item.status not in {"Aprobado","Validado"} and saved_inputs.get("kind")=="settlement" and saved_inputs.get("seniority_reviewed")=="on":
                raise ValueError("Falta respaldo de la antigüedad reconocida en el resultado; volvé a calcular.")
            current = annotate_annual(professional_calculate(saved_inputs, judicial_evidence_verified=judicial is not None, recognized_start=recognized_start), annual)
        except (ProfessionalCalculationError, ValueError, TypeError) as exc:
            raise HTTPException(409, "No se pudo volver a validar la liquidación con sus entradas guardadas.") from exc
        if saved_inputs.get("kind") == "settlement" and current.get("partial"):
            raise HTTPException(
                409,
                "La liquidación sigue siendo un subtotal parcial. Resolvé el régimen y los conceptos pendientes y volvé a calcular antes de aprobar.",
            )
        keys = ("gross", "discounts", "net", "employer_contribution", "employer_cost", "earnings", "deductions")
        if any(current.get(key) != saved_results.get(key) for key in keys if key in current):
            raise HTTPException(
                409,
                "La liquidación guardada difiere del resultado reproducido por el motor profesional. Revisala y guardala nuevamente antes de aprobar.",
            )
        if current.get("net") != item.amount:
            raise HTTPException(409, "El monto principal no coincide con el neto reproducido. Volvé a calcular antes de aprobar.")
        return

    raise HTTPException(409, "Este cálculo tiene un origen histórico no reconocido por la validación (" + (item.source or "Sin origen") + "). Se conserva sin cambios; verificá los datos originales y recreá una versión si no puede reproducirse.")


def _delete_calculation_operational(db: Session, user: User, item: CalculationRecord, reason: str) -> None:
    """Retira un cálculo de uso operativo sin destruirlo ni perder su auditoría."""
    reason = clean_text(reason or "", max_length=500).strip()
    if len(reason) < 8:
        raise HTTPException(422, "Indicá un motivo de eliminación de al menos ocho caracteres.")
    if item.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "No se encontró el cálculo en tus empresas.")
    if item.status == "Anulado":
        raise HTTPException(409, "Esta carga ya fue eliminada. Consultá el historial de eliminaciones.")
    if db.scalar(select(FinalSettlement.id).where(FinalSettlement.calculation_record_id == item.id)):
        raise HTTPException(409, "El cálculo está vinculado a una liquidación final. Debés resolver primero su procedimiento.")
    batches = list(db.scalars(select(IntegrationBatch).where(
        IntegrationBatch.calculation_record_id == item.id,
    )))
    if any(
        batch.submitted_at is not None or batch.external_reference
        or batch.receipt_bytes is not None or batch.receipt_storage_key
        or batch.status not in {"Generado", "Rechazado", "Observado", "Cancelado"}
        for batch in batches
    ):
        raise HTTPException(
            409,
            "Existen presentaciones, validaciones o comprobantes REOP/REI vinculados. "
            "Regularizá esas referencias antes de eliminar la carga interna.",
        )
    prior_status = item.status
    item.status = "Anulado"  # Estado interno histórico: excluido de los cálculos vigentes.
    write_audit(
        db, user, "eliminar", "calculo", str(item.id),
        f"Eliminación lógica | estado anterior: {prior_status} | tipo: {item.calculation_type} "
        f"| período: {item.reference_period} | motivo: {reason}. "
        "Se conservan el registro y su procedencia para auditoría.",
    )


@app.post("/app/calculations/{calculation_id}/delete")
def delete_calculation_from_workspace(
    calculation_id: int,
    reason: Annotated[str, Form()],
    return_to: Annotated[str, Form()] = "trace",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = db.get(CalculationRecord, calculation_id)
    if not item:
        raise HTTPException(404, "Cálculo no encontrado.")
    _delete_calculation_operational(db, user, item, reason)
    db.commit()
    if return_to == "report" and item.calculation_type in {"salary", "suite_salary"}:
        url = "/app/reports/liquidaciones-salarios?deleted=1"
    elif return_to == "trace" and item.source == "Centro laboral":
        kind = "salary" if item.calculation_type == "suite_salary" and (
            json_dict(item.input_json).get("kind") == "salary"
        ) else "settlement"
        url = f"/app/liquidaciones?tipo={kind}&deleted=1#labor-history"
    else:
        url = "/app/calculations?deleted=1"
    return RedirectResponse(url, status_code=303)


def next_salary_url(item: CalculationRecord) -> str:
    """Start a fresh salary for the same company and period, without copying a worker."""
    if item.calculation_type not in {"salary", "suite_salary"} or not item.employee_id:
        return ""
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", item.reference_period or ""):
        return ""
    return "/app/liquidaciones?" + urlencode({
        "tipo": "salary", "company_id": item.company_id,
        "month": item.reference_period, "fast": "1",
    })


@app.post("/app/calculations/{calculation_id}/status")
def calculation_status(
    calculation_id: int,
    status_value: Annotated[str, Form(alias="status")],
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
    return_to: Annotated[str, Form()] = "",
    request: Request = None,
):
    item = db.scalar(select(CalculationRecord).where(CalculationRecord.id==calculation_id).with_for_update())
    if not item or item.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if db.scalar(select(FinalSettlement.id).where(FinalSettlement.calculation_record_id == item.id)):
        raise HTTPException(409, "La liquidación final vinculada solo se aprueba desde su procedimiento.")
    if status_value not in {"Revisar", "Aprobado"}:
        raise HTTPException(400, "Estado inválido.")
    if item.status in {"Anulado", "Rectificado"}:
        raise HTTPException(409, "Una liquidación anulada o sustituida no puede volver a aprobarse.")
    replaced_origin = None
    if status_value == "Aprobado":
        _revalidate_calculation_before_approval(item, db)
        if item.calculation_type == "suite_salary" and item.source == "Centro laboral":
            from .salary_data import official_salary_period_submitted, SALARY_TYPES
            stored_inputs = json_dict(item.input_json)
            try:
                old_id = int(stored_inputs.get("rectifies_record_id") or 0)
            except (ValueError, TypeError):
                raise HTTPException(409, "El enlace al cálculo original es inválido.") from None
            if old_id:
                origin = db.scalar(select(CalculationRecord).where(CalculationRecord.id==old_id).with_for_update())
                if (
                    not origin or origin.id == item.id
                    or origin.company_id != item.company_id
                    or origin.employee_id != item.employee_id
                    or origin.calculation_type != "suite_salary"
                    or origin.source != "Centro laboral"
                ):
                    raise HTTPException(409, "La rectificación no coincide con la empresa y funcionario originales.")
                from .salary_data import validate_rectification_scope
                if item.status not in {"Aprobado","Validado"}:
                    try:
                        saved_result = json_dict(item.result_json)
                        external_evidence=validate_rectification_scope(db,origin,item.reference_period,
                            stored_inputs,saved_result)
                        if external_evidence:
                            if external_evidence!=saved_result.get("external_rectification_provenance"):
                                raise ValueError("La evidencia externa cambió; recreá el borrador.")
                            replaced_origin=origin
                        elif saved_result.get("external_rectification_provenance"):
                            raise ValueError("No se pudo verificar la evidencia externa guardada.")
                    except ValueError as exc:
                        raise HTTPException(409,str(exc)) from None
                if origin.reference_period != item.reference_period:
                    if origin.status in {"Anulado", "Rectificado"}:
                        raise HTTPException(409, "La liquidación del mes original ya fue anulada o sustituida.")
                    if official_salary_period_submitted(db, origin.company_id, origin.reference_period):
                        raise HTTPException(
                            409, "Ya existe presentación oficial de este mes en REOP/REI. "
                            "La rectificación interna no puede sustituirla sin realizar el trámite ante el organismo.",
                        )
                    conflict = db.scalar(select(CalculationRecord.id).where(
                        CalculationRecord.company_id == item.company_id,
                        CalculationRecord.employee_id == item.employee_id,
                        CalculationRecord.reference_period == item.reference_period,
                        CalculationRecord.calculation_type.in_(SALARY_TYPES),
                        CalculationRecord.status.in_(("Aprobado", "Validado")),
                        CalculationRecord.id != item.id,
                    ).limit(1))
                    if conflict is not None:
                        raise HTTPException(409, "El mes de destino ya tiene otra liquidación aprobada de este funcionario.")
                    replaced_origin = origin
    if status_value=="Revisar" and item.status in {"Aprobado","Validado"} and json_dict(item.result_json).get("external_rectification_provenance"):
        raise HTTPException(409,"Una sustitución externa aprobada no puede volver a revisión.")
    item.status = status_value
    write_audit(db, user, "actualizar_estado", "calculo", str(item.id), status_value)
    if replaced_origin is not None:
        # Only after the replacement passed all approval checks. Preserve
        # every original amount, input and document for the audit trail.
        replaced_origin.status = "Rectificado"
        write_audit(
            db, user, "sustituir_periodo", "calculo", str(replaced_origin.id),
            f"Mes corregido: {replaced_origin.reference_period} → {item.reference_period}; "
            f"nueva liquidación aprobada #{item.id}. Original conservado para auditoría.",
        )
    db.commit()
    target = f"/app/calculations?tipo={quote(item.calculation_type)}" if item.calculation_type in CALCULATION_MODULES else "/app/calculations"
    if item.calculation_type in {"salary", "suite_salary"} and item.employee_id:
        target = f"/app/reports/liquidaciones-salarios/{item.id}"
    elif item.calculation_type == "suite_salary" and item.source == "Centro laboral":
        target = f"/app/liquidaciones/{item.id}"
    # This explicit action is only evaluated after successful approval and commit.
    if return_to == "salary-next" and status_value == "Aprobado":
        continuation = next_salary_url(item)
        if continuation:
            return RedirectResponse(continuation, status_code=303)
    # Keep the normal approval path, including audit and rectification checks.
    # Only an explicitly scoped, same-company/period export return is accepted.
    if return_to and len(return_to) <= 3000 and status_value == "Aprobado" and item.calculation_type in {"salary", "suite_salary"}:
        from urllib.parse import urlsplit
        try:
            requested = urlsplit(return_to)
            values = parse_qs(requested.query, keep_blank_values=True)
        except ValueError:
            requested, values = None, {}
        if (requested and not requested.scheme and not requested.netloc
                and requested.path == "/app/compliance/salary-import"
                and values.get("company_id") == [str(item.company_id)]
                and values.get("period") == [item.reference_period]):
            allowed = {"company_id", "period", "authority", "source_type", "employee_id",
                       "payment_code", "other_category", "rei_category", "name_order",
                       "only_missing", "missing_patronal"}
            query = {key: vals[0] for key, vals in values.items() if key in allowed and len(vals) == 1}
            query["approved_id"] = str(item.id)
            target = requested.path + "?" + urlencode(query) + "#aprobaciones-exportacion"
            if request is not None and "application/json" in request.headers.get("accept", ""):
                return JSONResponse({"approved": True, "redirect": target})
    return RedirectResponse(target, status_code=303)


@app.get("/app/calculations/{calculation_id}/certificate")
def calculation_to_certificate(
    calculation_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    item = db.get(CalculationRecord, calculation_id)
    if not item or item.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    # Los salarios se consultan en el detalle de liquidación, nunca en un
    # certificado de trabajo, independientemente de su origen (REOP o cálculo).
    if item.calculation_type in {"salary", "suite_salary"}:
        return RedirectResponse(f"/app/reports/liquidaciones-salarios/{item.id}", status_code=303)
    if item.source == "Centro laboral":
        return RedirectResponse(f"/app/liquidaciones/{item.id}", status_code=303)
    document_type = {
        "aguinaldo": "aguinaldo_anual",
        "vacation": "usufructo_vacaciones",
        "notice": "notificacion_preaviso",
        "salary": "certificado_trabajo_a",
        "hours": "constancia",
    }.get(item.calculation_type, "certificado_trabajo_a")
    query = f"calculation_id={item.id}&company_id={item.company_id}&document_type={document_type}"
    if item.employee_id:
        query += f"&employee_id={item.employee_id}"
    return RedirectResponse(f"/app/certificates?{query}", status_code=303)


@app.get("/api/certificates/preaviso-calculations")
def preaviso_calculations_api(
    company_id: int,
    employee_id: int,
    reference_period: str = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar", "abogado")),
    db: Session = Depends(get_db),
):
    """Return the latest saved Preaviso calculation per period for one authorized employee."""
    company_ids = company_ids_for_user(db, user)
    if company_id not in company_ids:
        raise HTTPException(404, "Empresa no encontrada.")
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id != company_id:
        raise HTTPException(404, "Funcionario no encontrado en la empresa seleccionada.")

    query = (
        select(CalculationRecord)
        .where(
            CalculationRecord.company_id == company_id,
            CalculationRecord.employee_id == employee_id,
            CalculationRecord.calculation_type == "notice",
            CalculationRecord.source != "Centro laboral",
        )
        .order_by(CalculationRecord.created_at.desc(), CalculationRecord.id.desc())
        .limit(100)
    )
    rows = list(db.scalars(query))
    seen_periods: set[str] = set()
    items: list[dict[str, object]] = []
    selected_period = reference_period.strip()
    for item in rows:
        period = (item.reference_period or "").strip()
        if not period:
            continue
        if selected_period and period != selected_period:
            continue
        if period in seen_periods:
            continue
        # The latest record controls this period. If it was annulled, do not revive an older version.
        seen_periods.add(period)
        if (item.status or "").strip().casefold() == "anulado":
            continue
        inputs = json_dict(item.input_json)
        results = json_dict(item.result_json)
        try:
            days_value = float(results.get("days", inputs.get("days", 0)) or 0)
        except (TypeError, ValueError):
            days_value = 0
        try:
            salary_value = int(float(inputs.get("monthly_average_base", inputs.get("salary", 0)) or 0))
        except (TypeError, ValueError):
            salary_value = 0
        try:
            daily_value = int(float(results.get("daily_value", 0) or 0))
        except (TypeError, ValueError):
            daily_value = 0
        if salary_value <= 0 and days_value > 0 and int(item.amount or 0) > 0:
            salary_value = max(0, round((int(item.amount or 0) * 30) / days_value))
        items.append({
            "id": item.id,
            "reference_period": period,
            "status": item.status or "Revisar",
            "amount": int(item.amount or 0),
            "salary": max(0, salary_value),
            "days": max(0, days_value),
            "daily_value": max(0, daily_value),
            "notes": (item.notes or "").strip(),
            "created_at": item.created_at.isoformat() if item.created_at else "",
            **saved_notice_dates(inputs),
        })

    return JSONResponse(
        {"calculations": items},
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/api/certificates/autofill")
def certificate_autofill(
    company_id: int,
    employee_id: int,
    issue_date: date | None = None,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar", "abogado")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id != company.id:
        raise HTTPException(404, "Funcionario no encontrado en la empresa seleccionada.")
    return JSONResponse(
        certificate_dossier_data(db, company, employee, issue_date or date.today()),
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/app/certificates", response_class=HTMLResponse)
def certificates_page(
    request: Request,
    calculation_id: OptionalQueryId = None,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    document_type: str = "",
    edit_id: OptionalQueryId = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    editing_contract = None
    editing_metadata: dict[str, Any] = {}
    if edit_id:
        editing_contract = db.get(GeneratedCertificate, edit_id)
        if not editing_contract or editing_contract.company_id not in company_ids:
            raise HTTPException(404, "Contrato no encontrado.")
        if editing_contract.document_type != "contrato_trabajo":
            raise HTTPException(400, "La edición por versiones está habilitada para Contrato Individual de Trabajo.")
        company_id = editing_contract.company_id
        employee_id = editing_contract.employee_id
        document_type = editing_contract.document_type
        editing_metadata = decode_metadata(editing_contract.observations)
    elif not calculation_id:
        company_id, employee_id = default_labor_context(
            request, db, user, company_ids, company_id, employee_id
        )
    generated = list(
        db.scalars(
            select(GeneratedCertificate)
            .where(GeneratedCertificate.company_id.in_(company_ids))
            .where(~GeneratedCertificate.document_type.like("mtess_%"))
            .order_by(GeneratedCertificate.created_at.desc())
            .limit(30)
        )
    ) if company_ids else []
    selected_calculation = db.get(CalculationRecord, calculation_id) if calculation_id else None
    if calculation_id and (not selected_calculation or selected_calculation.company_id not in company_ids):
        raise HTTPException(404)
    if selected_calculation:
        company_id = selected_calculation.company_id
        employee_id = selected_calculation.employee_id
    selected_company = db.get(Company, company_id) if company_id in company_ids else None
    selected_employee = db.get(Employee, employee_id) if employee_id else None
    if company_id and not selected_company:
        raise HTTPException(404, "Empresa no encontrada.")
    if employee_id and (not selected_employee or selected_employee.company_id not in company_ids):
        raise HTTPException(404, "Funcionario no encontrado.")
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request, selected_ids=[selected_company.id if selected_company else None])
    employees = seed_choices(db, select(Employee).where(Employee.company_id.in_(company_ids)).order_by(Employee.full_name), Employee, request=request, selected_ids=[selected_employee.id if selected_employee else None])
    vacation_by_employee: dict[int, Vacation] = {}
    employee_ids = [employee.id for employee in employees]
    if employee_ids:
        latest_vacation_records = db.scalars(
            select(Vacation).where(Vacation.employee_id.in_(employee_ids))
            .order_by(Vacation.created_at.desc())
        )
        for vacation_record in latest_vacation_records:
            vacation_by_employee.setdefault(vacation_record.employee_id, vacation_record)
    selected_vacation = None
    if selected_employee:
        if selected_company and selected_employee.company_id != selected_company.id:
            raise HTTPException(404, "Funcionario no encontrado en la empresa seleccionada.")
        selected_company = selected_company or selected_employee.company
        selected_vacation = vacation_by_employee.get(selected_employee.id)
    calculation_inputs = json_dict(selected_calculation.input_json) if selected_calculation else {}
    calculation_results = json_dict(selected_calculation.result_json) if selected_calculation else {}
    branding = get_or_create_branding(db, selected_company) if selected_company else None
    if selected_company:
        db.commit()
    page = render(
        request,
        "certificates.html",
        db,
        user,
        companies=companies,
        employees=employees,
        generated=generated,
        generated_metadata={item.id: decode_metadata(item.observations) for item in generated},
        editing_contract=editing_contract,
        editing_metadata=editing_metadata,
        certificate_autofill_data=certificate_dossier_data(
            db, selected_company, selected_employee, editing_contract.issue_date if editing_contract else date.today()
        ) if selected_company and selected_employee else None,
        certificate_types=CERTIFICATE_TYPES,
        signature_modes={key: document_signature_mode(key) for key in CERTIFICATE_TYPES},
        receipt_modes={key: document_receipt_mode(key) for key in CERTIFICATE_TYPES},
        selected_calculation=selected_calculation,
        selected_company=selected_company,
        selected_employee=selected_employee,
        selected_vacation=selected_vacation,
        vacation_by_employee=vacation_by_employee,
        selected_document_type=(
            editing_contract.document_type if editing_contract
            else document_type if document_type in CERTIFICATE_TYPES else ""
        ),
        calculation_inputs=calculation_inputs,
        calculation_results=calculation_results,
        branding=branding,
        official_certificate_types=OFFICIAL_CERTIFICATE_TYPES,
    )
    # La pantalla del generador debe consultar HTML y JavaScript frescos tras cada despliegue.
    page.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    page.headers["Pragma"] = "no-cache"
    page.headers["Expires"] = "0"
    return page


@app.post("/app/certificates")
def create_certificate(
    request: Request,
    company_id: Annotated[int, Form()],
    employee_id: Annotated[int, Form()],
    document_type: Annotated[str, Form()],
    city: Annotated[str, Form()] = "Ciudad del Este",
    issue_date: Annotated[date, Form()] = date.today(),
    position: Annotated[str, Form()] = "",
    admission_date: Annotated[str, Form()] = "",
    salary: Annotated[int, Form()] = 0,
    dossier_submission: Annotated[str, Form()] = "",
    employee_name: Annotated[str | None, Form(max_length=220)] = None,
    employee_document: Annotated[str | None, Form(max_length=60)] = None,
    employee_address: Annotated[str | None, Form(max_length=240)] = None,
    employee_section: Annotated[str | None, Form(max_length=140)] = None,
    employee_profession: Annotated[str | None, Form(max_length=160)] = None,
    observations: Annotated[str, Form()] = "",
    document_number: Annotated[str, Form()] = "",
    period_start: Annotated[str, Form()] = "",
    period_end: Annotated[str, Form()] = "",
    amount: Annotated[int, Form()] = 0,
    effective_date: Annotated[str, Form()] = "",
    leave_start: Annotated[str, Form()] = "",
    leave_end: Annotated[str, Form()] = "",
    nationality: Annotated[str, Form()] = "paraguaya",
    civil_status: Annotated[str, Form()] = "",
    recipient: Annotated[str, Form()] = "Encargado/a de Recursos Humanos",
    include_salary: Annotated[str, Form()] = "on",
    last_period_salary_amount: Annotated[str, Form()] = "",
    contract_modality: Annotated[str, Form()] = "",
    contract_end_date: Annotated[str, Form()] = "",
    contract_cause: Annotated[str, Form()] = "",
    contract_worker_age: Annotated[str, Form()] = "",
    contract_worker_gender: Annotated[str, Form()] = "",
    contract_worker_civil_status: Annotated[str, Form()] = "",
    contract_worker_nationality: Annotated[str, Form()] = "",
    contract_benefits: Annotated[str, Form()] = "",
    contract_payment_method: Annotated[str, Form()] = "",
    contract_additional_terms: Annotated[str, Form()] = "",
    contract_text: Annotated[str, Form()] = "",
    contract_text_stale: Annotated[str, Form()] = "",
    contract_parent_id: Annotated[str, Form()] = "",
    contract_signature_acknowledged: Annotated[str, Form()] = "",
    contract_simplified_submission: Annotated[str, Form()] = "",
    contract_confirm_payment_frequency: Annotated[str, Form()] = "",
    contract_confirm_weekly_rest: Annotated[str, Form()] = "",
    contract_confirm_payment_method: Annotated[str, Form()] = "",
    previous_contract_number: Annotated[str, Form()] = "",
    workplace: Annotated[str, Form()] = "",
    job_functions: Annotated[str, Form()] = "",
    work_schedule: Annotated[str, Form()] = "",
    weekly_rest: Annotated[str, Form()] = "",
    payment_frequency: Annotated[str, Form()] = "",
    probation_period: Annotated[str, Form()] = "",
    payment_date: Annotated[str, Form()] = "",
    payment_method: Annotated[str, Form()] = "",
    days_worked: Annotated[str, Form()] = "",
    hours_worked: Annotated[str, Form()] = "",
    units_worked: Annotated[str, Form()] = "",
    salary_basic_amount: Annotated[str, Form()] = "",
    night_surcharge_amount: Annotated[str, Form()] = "0",
    overtime_day_amount: Annotated[str, Form()] = "0",
    overtime_night_amount: Annotated[str, Form()] = "0",
    holiday_amount: Annotated[str, Form()] = "0",
    vacation_pay_amount: Annotated[str, Form()] = "0",
    family_allowance_amount: Annotated[str, Form()] = "0",
    commission_amount: Annotated[str, Form()] = "0",
    gratification_amount: Annotated[str, Form()] = "0",
    prize_amount: Annotated[str, Form()] = "0",
    bonus_amount: Annotated[str, Form()] = "0",
    other_income_amount: Annotated[str, Form()] = "0",
    other_income_description: Annotated[str, Form()] = "",
    ips_deduction_amount: Annotated[str, Form()] = "0",
    advance_deduction_amount: Annotated[str, Form()] = "0",
    authorized_deduction_amount: Annotated[str, Form()] = "0",
    authority_deduction_amount: Annotated[str, Form()] = "0",
    other_deduction_amount: Annotated[str, Form()] = "0",
    other_deduction_description: Annotated[str, Form()] = "",
    vacation_period_year: Annotated[str, Form()] = "",
    vacation_request_date: Annotated[str, Form()] = "",
    vacation_notice_date: Annotated[str, Form()] = "",
    vacation_days: Annotated[str, Form()] = "",
    vacation_amount: Annotated[str, Form()] = "0",
    vacation_payment_date: Annotated[str, Form()] = "",
    leave_type: Annotated[str, Form()] = "",
    leave_quantity: Annotated[str, Form()] = "",
    leave_unit: Annotated[str, Form()] = "",
    paid_leave: Annotated[str, Form()] = "",
    compensation_method: Annotated[str, Form()] = "",
    birth_event_date: Annotated[str, Form()] = "",
    termination_reason: Annotated[str, Form()] = "",
    last_worked_date: Annotated[str, Form()] = "",
    notice_start_date: Annotated[str, Form()] = "",
    notice_days: Annotated[str, Form()] = "",
    notice_reference_period: Annotated[str, Form()] = "",
    incident_date: Annotated[str, Form()] = "",
    incident_details: Annotated[str, Form()] = "",
    disciplinary_action: Annotated[str, Form()] = "Amonestación escrita",
    sanction_start_date: Annotated[str, Form()] = "",
    sanction_end_date: Annotated[str, Form()] = "",
    previous_salary: Annotated[str, Form()] = "0",
    settlement_salary_due: Annotated[str, Form()] = "0",
    settlement_notice_amount: Annotated[str, Form()] = "0",
    settlement_indemnity_amount: Annotated[str, Form()] = "0",
    settlement_vacation_amount: Annotated[str, Form()] = "0",
    settlement_bonus_amount: Annotated[str, Form()] = "0",
    settlement_other_income_amount: Annotated[str, Form()] = "0",
    settlement_other_income_description: Annotated[str, Form()] = "",
    settlement_ips_deduction: Annotated[str, Form()] = "0",
    settlement_other_deduction: Annotated[str, Form()] = "0",
    settlement_other_deduction_description: Annotated[str, Form()] = "",
    calculation_id: Annotated[str, Form()] = "",
    intent: Annotated[str, Form()] = "save",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar", "abogado")),
    db: Session = Depends(get_db),
):
    if document_type not in CERTIFICATE_TYPES:
        raise HTTPException(400, "Tipo de documento inválido.")
    if intent == "generate_contract" and document_type != "contrato_trabajo":
        raise HTTPException(400, "Seleccioná Contrato de Trabajo para generar el texto completo.")
    if intent in {"approve", "signed"} and document_type != "contrato_trabajo":
        raise HTTPException(400, "Los estados Aprobado y Firmado están disponibles para Contrato Individual de Trabajo.")
    if intent == "signed" and contract_signature_acknowledged.strip().lower() not in {"on", "true", "1", "yes"}:
        raise HTTPException(400, "Para registrar Firmado, confirmá que se recibió la firma del documento.")
    # Progressive contract UI: suggested terms are never accepted without consent.
    # Legacy Jinja/API submissions remain compatible until all consumers migrate.
    if document_type == "contrato_trabajo" and contract_simplified_submission == "1" and intent not in {"preview", "generate_contract"}:
        confirmed = {"Frecuencia de pago": contract_confirm_payment_frequency,
                     "Descanso semanal": contract_confirm_weekly_rest,
                     "Forma de pago": contract_confirm_payment_method}
        unconfirmed = [label for label, value in confirmed.items()
                       if value.strip().lower() not in {"on", "1", "true", "yes"}]
        if unconfirmed:
            raise HTTPException(400, "Confirmá expresamente estas condiciones antes de emitir: " + ", ".join(unconfirmed) + ".")
    if document_type == "contrato_trabajo" and len(contract_text) > 90000:
        raise HTTPException(400, "El texto del contrato supera el límite permitido de 90.000 caracteres.")
    if document_type == "contrato_trabajo" and contract_text_stale == "1" and intent not in {"preview", "generate_contract"}:
        raise HTTPException(400, "Actualizá el texto del contrato después de cambiar sus datos: volvé a generarlo o revisá y editá su texto.")
    if contract_worker_age.strip():
        if not contract_worker_age.strip().isdigit() or not 0 <= int(contract_worker_age.strip()) <= 120:
            raise HTTPException(400, "La edad debe ser un número entre 0 y 120.")

    # Los controles HTML de fecha envían "" cuando están vacíos. Normalizarlos
    # antes de cualquier validación evita rechazos Pydantic de campos opcionales.
    admission_date = optional_date(admission_date, field="fecha de ingreso")
    period_start = optional_date(period_start, field="inicio del período")
    period_end = optional_date(period_end, field="fin del período")
    effective_date = optional_date(effective_date, field="fecha efectiva")
    leave_start = optional_date(leave_start, field="inicio del permiso")
    leave_end = optional_date(leave_end, field="fin del permiso")
    contract_end_date = optional_date(contract_end_date, field="fin del contrato")
    payment_date = optional_date(payment_date, field="fecha de pago")
    vacation_request_date = optional_date(vacation_request_date, field="solicitud de vacaciones")
    vacation_notice_date = optional_date(vacation_notice_date, field="comunicación de vacaciones")
    vacation_payment_date = optional_date(vacation_payment_date, field="pago de vacaciones")
    birth_event_date = optional_date(birth_event_date, field="fecha del hecho generador")
    last_worked_date = optional_date(last_worked_date, field="último día trabajado")
    notice_start_date = optional_date(notice_start_date, field="inicio del preaviso")
    incident_date = optional_date(incident_date, field="fecha del hecho")
    sanction_start_date = optional_date(sanction_start_date, field="inicio de la medida")
    sanction_end_date = optional_date(sanction_end_date, field="fin de la medida")
    calculation_id = optional_int(calculation_id, field="identificador de cálculo")
    contract_parent_id = optional_int(contract_parent_id, field="versión de contrato anterior")

    def nonnegative_amount(raw: str | int | None, label: str) -> int:
        value = str(raw if raw is not None else "").strip().replace(" ", "")
        if not value:
            return 0
        if not value.isdigit():
            raise HTTPException(400, f"El campo «{label}» debe contener un importe entero en guaraníes, sin separadores.")
        return int(value)

    field_amounts = {
        "salary_basic_amount": nonnegative_amount(salary_basic_amount, "Salario básico del período"),
        "last_period_salary_amount": nonnegative_amount(last_period_salary_amount, "Salario del último período de pago"),
        "night_surcharge_amount": nonnegative_amount(night_surcharge_amount, "Recargo nocturno"),
        "overtime_day_amount": nonnegative_amount(overtime_day_amount, "Horas extras diurnas"),
        "overtime_night_amount": nonnegative_amount(overtime_night_amount, "Horas extras nocturnas"),
        "holiday_amount": nonnegative_amount(holiday_amount, "Feriados trabajados"),
        "vacation_pay_amount": nonnegative_amount(vacation_pay_amount, "Vacaciones pagadas"),
        "family_allowance_amount": nonnegative_amount(family_allowance_amount, "Asignación familiar"),
        "commission_amount": nonnegative_amount(commission_amount, "Comisiones"),
        "gratification_amount": nonnegative_amount(gratification_amount, "Gratificaciones"),
        "prize_amount": nonnegative_amount(prize_amount, "Premios"),
        "bonus_amount": nonnegative_amount(bonus_amount, "Bonificaciones"),
        "other_income_amount": nonnegative_amount(other_income_amount, "Otros ingresos"),
        "ips_deduction_amount": nonnegative_amount(ips_deduction_amount, "Descuento IPS"),
        "advance_deduction_amount": nonnegative_amount(advance_deduction_amount, "Anticipo salarial"),
        "authorized_deduction_amount": nonnegative_amount(authorized_deduction_amount, "Descuento autorizado"),
        "authority_deduction_amount": nonnegative_amount(authority_deduction_amount, "Descuento por orden competente"),
        "other_deduction_amount": nonnegative_amount(other_deduction_amount, "Otros descuentos"),
        "vacation_amount": nonnegative_amount(vacation_amount, "Pago de vacaciones"),
        "previous_salary": nonnegative_amount(previous_salary, "Salario anterior"),
        "settlement_salary_due": nonnegative_amount(settlement_salary_due, "Salarios pendientes"),
        "settlement_notice_amount": nonnegative_amount(settlement_notice_amount, "Importe de preaviso"),
        "settlement_indemnity_amount": nonnegative_amount(settlement_indemnity_amount, "Indemnización"),
        "settlement_vacation_amount": nonnegative_amount(settlement_vacation_amount, "Vacaciones pendientes"),
        "settlement_bonus_amount": nonnegative_amount(settlement_bonus_amount, "Aguinaldo de liquidación"),
        "settlement_other_income_amount": nonnegative_amount(settlement_other_income_amount, "Otros haberes de liquidación"),
        "settlement_ips_deduction": nonnegative_amount(settlement_ips_deduction, "Descuento de liquidación"),
        "settlement_other_deduction": nonnegative_amount(settlement_other_deduction, "Otros descuentos de liquidación"),
    }

    contract_types = {
        "contrato_trabajo", "contrato_tiempo_parcial", "contrato_mipymes_plazo_determinado",
        "contrato_mipymes_80", "adenda_prorroga_contrato",
    }
    default_modality = {
        "contrato_trabajo": "indefinido",
        "contrato_tiempo_parcial": "tiempo_parcial",
        "contrato_mipymes_plazo_determinado": "mipyme_plazo_fijo",
        "contrato_mipymes_80": "mipyme_80",
        "adenda_prorroga_contrato": "prorroga",
    }.get(document_type, "")
    contract_modality_value = contract_modality.strip() or default_modality
    company = company_allowed(db, user, company_id)
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id != company.id:
        raise HTTPException(400, "El funcionario no pertenece a la empresa seleccionada.")
    dossier = certificate_dossier_data(db, company, employee, issue_date)
    suggestions = dossier["fields"]
    # New forms submit explicit document values, including deliberately cleared
    # fields. Legacy callers can still request defaults by omitting a field.
    use_defaults = dossier_submission != "1"
    def document_text(value: str | None, key: str) -> str:
        return (suggestions[key] if value is None and use_defaults else value or "").strip()

    employee_name_value = document_text(employee_name, "employee_name")
    employee_document_value = document_text(employee_document, "employee_document")
    employee_address_value = document_text(employee_address, "employee_address")
    employee_section_value = document_text(employee_section, "employee_section")
    employee_profession_value = document_text(employee_profession, "employee_profession")
    if use_defaults:
        position = position or suggestions["position"]
        salary = salary or int(suggestions["salary"] or 0)
        admission_date = admission_date or employee.admission_date
        contract_worker_age = contract_worker_age or suggestions["contract_worker_age"]
        contract_worker_gender = contract_worker_gender or suggestions["contract_worker_gender"]
        contract_worker_civil_status = contract_worker_civil_status or suggestions["contract_worker_civil_status"]
        contract_worker_nationality = contract_worker_nationality or suggestions["contract_worker_nationality"]
        workplace = workplace or suggestions["workplace"]
        work_schedule = work_schedule or suggestions["work_schedule"]
        payment_frequency = payment_frequency or suggestions["payment_frequency"]
        contract_modality = contract_modality or suggestions["contract_modality"] or default_modality
    contract_modality_value = contract_modality.strip() or default_modality
    document_fields = {
        **suggestions, "employee_name": employee_name_value, "employee_document": employee_document_value,
        "employee_address": employee_address_value, "employee_section": employee_section_value,
        "employee_profession": employee_profession_value, "position": position.strip(),
        "salary": str(salary), "admission_date": admission_date.isoformat() if admission_date else "",
        "contract_worker_age": contract_worker_age.strip(), "contract_worker_gender": contract_worker_gender.strip(),
        "contract_worker_civil_status": contract_worker_civil_status.strip(),
        "contract_worker_nationality": contract_worker_nationality.strip(),
        "contract_modality": contract_modality.strip() or (default_modality if use_defaults else ""),
        "workplace": workplace.strip(), "job_functions": job_functions.strip(),
        "work_schedule": work_schedule.strip(), "weekly_rest": weekly_rest.strip(),
        "payment_frequency": payment_frequency.strip(), "contract_payment_method": contract_payment_method.strip(),
    }
    missing_document_fields = missing_contract_fields(document_fields, company)
    if document_type == "contrato_trabajo" and intent != "preview" and missing_document_fields:
        raise HTTPException(400, "Faltan datos obligatorios: " + ", ".join(missing_document_fields.values()) + ". Completalos en el formulario o en el legajo del funcionario / empresa.")
    if document_type == "contrato_trabajo" and intent != "preview" and contract_modality_value not in {
        "indefinido", "plazo_fijo", "tiempo_parcial", "mipyme_plazo_fijo", "mipyme_80", "prorroga",
    }:
        raise HTTPException(400, "Seleccioná una modalidad de contrato válida.")
    if document_type in contract_types and intent != "preview":
        if not workplace.strip() or not job_functions.strip() or not work_schedule.strip():
            raise HTTPException(400, "Para emitir un contrato, completá el lugar de trabajo, las funciones y la jornada/horario.")
        if document_type in {"contrato_mipymes_plazo_determinado", "contrato_mipymes_80", "adenda_prorroga_contrato"}:
            if not contract_end_date or not contract_cause.strip():
                raise HTTPException(400, "Este modelo requiere fecha de finalización y una causa/condición específica documentada.")
        if document_type == "adenda_prorroga_contrato" and not previous_contract_number.strip():
            raise HTTPException(400, "La adenda requiere identificar el contrato anterior que se prorroga.")
        if document_type == "contrato_trabajo" and contract_modality_value in {"plazo_fijo", "mipyme_plazo_fijo", "mipyme_80", "prorroga"}:
            if not contract_end_date or not contract_cause.strip():
                raise HTTPException(400, "Para un contrato a plazo determinado, indicá fecha final y causa documentada.")

    if document_type == "recibo_salario" and (not period_start or not period_end):
        raise HTTPException(400, "El recibo de salario requiere el período de liquidación desde/hasta.")
    if document_type == "recibo_salario" and period_end < period_start:
        raise HTTPException(400, "El fin del período de liquidación no puede ser anterior al inicio.")
    contract_parent = db.get(GeneratedCertificate, contract_parent_id) if contract_parent_id else None
    if contract_parent_id and (
        not contract_parent
        or contract_parent.company_id != company.id
        or contract_parent.employee_id != employee.id
        or contract_parent.document_type != "contrato_trabajo"
        or document_type != "contrato_trabajo"
    ):
        raise HTTPException(400, "La versión anterior no pertenece al mismo contrato, empresa y funcionario.")
    calculation = db.get(CalculationRecord, calculation_id) if calculation_id else None
    if calculation and (calculation.company_id != company.id or calculation.company_id not in company_ids_for_user(db, user)):
        raise HTTPException(400, "El cálculo vinculado no corresponde a la empresa seleccionada.")
    if calculation and calculation.employee_id and calculation.employee_id != employee.id:
        raise HTTPException(400, "El cálculo vinculado corresponde a otro funcionario.")
    calc_inputs = json_dict(calculation.input_json) if calculation else {}
    calc_results = json_dict(calculation.result_json) if calculation else {}
    notice_date_source = "Fechas revisadas en el formulario"
    if document_type == "notificacion_preaviso":
        if not calculation and intent != "preview":
            raise HTTPException(400, "No hay registro para imprimir. Guardá primero el cálculo de Preaviso para ese funcionario y período.")
        try:
            saved_days = float(calc_results.get("days", calc_inputs.get("days", 0)) or 0)
        except (ValueError, TypeError):
            saved_days = 0.0
        date_inputs = dict(calc_inputs)
        if notice_start_date:
            date_inputs["notice_start_date"] = notice_start_date.isoformat()
        defaults = notice_date_defaults(date_inputs, issue_date, saved_days)
        if not notice_start_date:
            notice_start_date = date.fromisoformat(defaults["notice_start_date"])
        if not effective_date and defaults["effective_date"]:
            effective_date = date.fromisoformat(defaults["effective_date"])
            notice_date_source = defaults["date_source"]
        if effective_date and effective_date > notice_start_date:
            notice_days = str((effective_date-notice_start_date).days)
        elif intent != "preview":
            raise HTTPException(400, "La fecha efectiva de terminación debe ser posterior al inicio del preaviso.")
        if intent != "preview" and (not employee_name_value or not company.legal_name.strip()):
            raise HTTPException(400, "Completá el nombre del funcionario y la razón social de la empresa.")
    if document_type == "notificacion_preaviso" and intent != "preview":
        if not calculation:
            raise HTTPException(400, "No hay registro para imprimir. Guardá primero el cálculo de Preaviso para ese funcionario y período.")
        if calculation.calculation_type != "notice":
            raise HTTPException(400, "El documento debe vincularse a un cálculo del módulo Cálculo → Preaviso.")
        if calculation.employee_id != employee.id:
            raise HTTPException(400, "El cálculo de Preaviso no corresponde al funcionario seleccionado.")
        if not notice_reference_period.strip() or calculation.reference_period != notice_reference_period.strip():
            raise HTTPException(400, "Seleccioná el período que corresponde al cálculo de Preaviso vinculado.")
        if (calculation.status or "").strip().casefold() == "anulado":
            raise HTTPException(400, "El cálculo de Preaviso está anulado y no se puede utilizar para emitir la notificación.")
        latest_for_period = db.scalar(
            select(CalculationRecord)
            .where(
                CalculationRecord.company_id == company.id,
                CalculationRecord.employee_id == employee.id,
                CalculationRecord.calculation_type == "notice",
                CalculationRecord.reference_period == notice_reference_period.strip(),
                CalculationRecord.source != "Centro laboral",
            )
            .order_by(CalculationRecord.created_at.desc(), CalculationRecord.id.desc())
            .limit(1)
        )
        if not latest_for_period or latest_for_period.id != calculation.id or (latest_for_period.status or "").strip().casefold() == "anulado":
            raise HTTPException(400, "El cálculo seleccionado ya no es el registro vigente de ese período. Volvé a buscar los cálculos.")
        try:
            source_notice_days = float(calc_results.get("days", calc_inputs.get("days", 0)) or 0)
        except (TypeError, ValueError):
            source_notice_days = 0
        if source_notice_days <= 0:
            raise HTTPException(400, "El cálculo vinculado no tiene un plazo de preaviso válido. Revisá y guardá nuevamente el cálculo.")
    position_value = position.strip()
    admission_value = admission_date
    if document_type in {"certificado_trabajo_a", "certificado_trabajo_b", "constancia"} and not effective_date:
        if (employee.status or "").strip().lower() not in {"activo", "active"} and employee.termination_date:
            effective_date = employee.termination_date
    if document_type in {"certificado_trabajo_a", "certificado_trabajo_b", "constancia"} and effective_date and field_amounts["last_period_salary_amount"] <= 0 and intent != "preview":
        raise HTTPException(400, "Para un certificado al término de la relación, consigná el salario efectivamente devengado en el último período de pago, según nómina o recibo.")
    salary_value = max(0, salary)
    if calculation:
        if document_type in {"aguinaldo_anual", "aguinaldo_proporcional", "usufructo_vacaciones", "notificacion_preaviso"}:
            amount = amount or calculation.amount
        if document_type.startswith("aguinaldo") and not period_start:
            year = int(calculation.reference_period[:4]) if calculation.reference_period[:4].isdigit() else issue_date.year
            period_start, period_end = date(year, 1, 1), date(year, 12, 31)
        if document_type in {"solicitud_vacacion", "usufructo_vacaciones"} and not observations:
            observations = f"Cálculo vinculado N.º {calculation.id}: {calc_results.get('days', calc_inputs.get('days', 0))} días, total estimado Gs. {format_gs(calculation.amount)}."
    if not calculation and document_type in {"aguinaldo_anual", "aguinaldo_proporcional"}:
        latest_aguinaldo = db.scalar(
            select(Aguinaldo).where(Aguinaldo.employee_id == employee.id).order_by(Aguinaldo.year.desc(), Aguinaldo.created_at.desc())
        )
        if latest_aguinaldo:
            amount = amount or latest_aguinaldo.calculated_amount
            period_start = period_start or date(latest_aguinaldo.year, 1, 1)
            period_end = period_end or date(latest_aguinaldo.year, 12, 31)
            observations = observations or f"Importe tomado del registro de aguinaldo {latest_aguinaldo.year}, estado {latest_aguinaldo.status}."
    if not calculation and document_type in {"solicitud_vacacion", "notificacion_vacaciones", "usufructo_vacaciones", "recibo_vacaciones"}:
        latest_vacation = db.scalar(
            select(Vacation).where(Vacation.employee_id == employee.id).order_by(Vacation.created_at.desc())
        )
        if latest_vacation:
            # A new vacation request must not inherit dates/year/days from a prior record.
            # For documents tied to an existing vacation period, reuse dates and year only;
            # used_days is historical consumption, not the number being requested or notified.
            if document_type != "solicitud_vacacion":
                leave_start = leave_start or latest_vacation.start_date
                leave_end = leave_end or latest_vacation.end_date
                vacation_period_year = vacation_period_year or str(latest_vacation.period_year)
                if not observations:
                    observations = f"Periodo {latest_vacation.period_year}: {latest_vacation.used_days} de {latest_vacation.entitled_days} días registrados, estado {latest_vacation.status}."
    if document_type in {"solicitud_vacacion", "notificacion_vacaciones", "usufructo_vacaciones", "recibo_vacaciones"}:
        if not leave_start or not leave_end:
            raise HTTPException(400, "Completá las fechas de inicio y término del período de vacaciones.")
        if leave_end < leave_start:
            raise HTTPException(400, "La fecha final de vacaciones no puede ser anterior a la fecha inicial.")
        if intent != "preview":
            year_text = str(vacation_period_year or "").strip()
            if not year_text.isdigit() or len(year_text) != 4 or not 1900 <= int(year_text) <= 9999:
                raise HTTPException(400, "Indicá un año válido para el período de vacaciones.")
            days_text = str(vacation_days or "").strip()
            if not days_text.isdigit() or not 1 <= int(days_text) <= 366:
                raise HTTPException(400, "Indicá una cantidad entera de días de vacaciones entre 1 y 366.")
            vacation_period_year = str(int(year_text))
            vacation_days = str(int(days_text))
    if document_type in {"aguinaldo_anual", "aguinaldo_proporcional"} and amount <= 0:
        raise HTTPException(400, "El recibo de aguinaldo requiere un cálculo o importe registrado.")
    # Evitar confundir un recibo con una cifra única: calcular subtotales a partir
    # de los conceptos detallados del modelo oficial y dejar visible cada componente.
    receipt_income_total = sum(field_amounts[key] for key in (
        "salary_basic_amount", "night_surcharge_amount", "overtime_day_amount", "overtime_night_amount",
        "holiday_amount", "vacation_pay_amount", "family_allowance_amount", "commission_amount",
        "gratification_amount", "prize_amount", "bonus_amount", "other_income_amount",
    ))
    receipt_deductions_total = sum(field_amounts[key] for key in (
        "ips_deduction_amount", "advance_deduction_amount", "authorized_deduction_amount",
        "authority_deduction_amount", "other_deduction_amount",
    ))
    if document_type == "recibo_salario" and not field_amounts["salary_basic_amount"]:
        field_amounts["salary_basic_amount"] = salary_value
        receipt_income_total += salary_value
    if document_type == "recibo_salario" and receipt_income_total - receipt_deductions_total < 0:
        raise HTTPException(400, "Los descuentos del recibo no pueden superar el total de haberes.")
    if document_type == "recibo_salario":
        amount = receipt_income_total - receipt_deductions_total

    contract_types = {
        "contrato_trabajo", "contrato_tiempo_parcial", "contrato_mipymes_plazo_determinado",
        "contrato_mipymes_80", "adenda_prorroga_contrato",
    }
    default_modality = {
        "contrato_trabajo": "indefinido",
        "contrato_tiempo_parcial": "tiempo_parcial",
        "contrato_mipymes_plazo_determinado": "mipyme_plazo_fijo",
        "contrato_mipymes_80": "mipyme_80",
        "adenda_prorroga_contrato": "prorroga",
    }.get(document_type, "")
    contract_modality_value = contract_modality.strip() or default_modality
    branding = get_or_create_branding(db, company) if intent not in {"preview", "generate_contract"} else None
    document_number_value = document_number.strip() or (
        "Vista previa" if intent in {"preview", "generate_contract"} else next_document_number(db, company, document_type, branding)
    )
    metadata = {
        "notes": observations.strip(),
        "document_number": document_number_value,
        "period_start": period_start.isoformat() if period_start else "",
        "period_end": period_end.isoformat() if period_end else "",
        "amount": max(0, amount or salary_value),
        "effective_date": effective_date.isoformat() if effective_date else "",
        "leave_start": leave_start.isoformat() if leave_start else "",
        "leave_end": leave_end.isoformat() if leave_end else "",
        "nationality": nationality.strip(),
        "civil_status": civil_status.strip(),
        "recipient": recipient.strip(),
        "include_salary": include_salary.strip().lower() in {"on", "true", "1", "yes"},
        "last_period_salary_amount": field_amounts["last_period_salary_amount"],
        "contract_modality": contract_modality_value,
        "contract_end_date": contract_end_date.isoformat() if contract_end_date else "",
        "contract_cause": contract_cause.strip(),
        "contract_worker_age": contract_worker_age.strip(),
        "contract_worker_gender": contract_worker_gender.strip(),
        "contract_worker_civil_status": contract_worker_civil_status.strip(),
        "contract_worker_nationality": contract_worker_nationality.strip(),
        "contract_benefits": contract_benefits.strip(),
        "contract_payment_method": contract_payment_method.strip(),
        "contract_additional_terms": contract_additional_terms.strip(),
        "previous_contract_number": previous_contract_number.strip(),
        "workplace": workplace.strip(),
        "job_functions": job_functions.strip(),
        "work_schedule": work_schedule.strip(),
        "weekly_rest": weekly_rest.strip(),
        "payment_frequency": payment_frequency.strip(),
        "probation_period": probation_period.strip(),
        "payment_date": (vacation_payment_date or payment_date).isoformat() if (vacation_payment_date or payment_date) else "",
        "payment_method": payment_method.strip(),
        "days_worked": str(days_worked).strip(),
        "hours_worked": str(hours_worked).strip(),
        "units_worked": units_worked.strip(),
        **field_amounts,
        "other_income_description": other_income_description.strip(),
        "other_deduction_description": other_deduction_description.strip(),
        "vacation_period_year": vacation_period_year.strip(),
        "vacation_request_date": vacation_request_date.isoformat() if vacation_request_date else "",
        "vacation_notice_date": vacation_notice_date.isoformat() if vacation_notice_date else "",
        "vacation_days": vacation_days.strip(),
        "vacation_amount": field_amounts["vacation_amount"],
        "leave_type": leave_type.strip(),
        "leave_quantity": leave_quantity.strip(),
        "leave_unit": leave_unit.strip(),
        "paid_leave": paid_leave.strip(),
        "compensation_method": compensation_method.strip(),
        "birth_event_date": birth_event_date.isoformat() if birth_event_date else "",
        "termination_reason": termination_reason.strip(),
        "last_worked_date": last_worked_date.isoformat() if last_worked_date else "",
        "notice_start_date": notice_start_date.isoformat() if notice_start_date else "",
        "notice_days": notice_days.strip(),
        "incident_date": incident_date.isoformat() if incident_date else "",
        "incident_details": incident_details.strip(),
        "disciplinary_action": disciplinary_action.strip(),
        "sanction_start_date": sanction_start_date.isoformat() if sanction_start_date else "",
        "sanction_end_date": sanction_end_date.isoformat() if sanction_end_date else "",
        "previous_salary": field_amounts["previous_salary"],
        "settlement_salary_due": field_amounts["settlement_salary_due"],
        "settlement_notice_amount": field_amounts["settlement_notice_amount"],
        "settlement_indemnity_amount": field_amounts["settlement_indemnity_amount"],
        "settlement_vacation_amount": field_amounts["settlement_vacation_amount"],
        "settlement_bonus_amount": field_amounts["settlement_bonus_amount"],
        "settlement_other_income_amount": field_amounts["settlement_other_income_amount"],
        "settlement_other_income_description": settlement_other_income_description.strip(),
        "settlement_ips_deduction": field_amounts["settlement_ips_deduction"],
        "settlement_other_deduction": field_amounts["settlement_other_deduction"],
        "settlement_other_deduction_description": settlement_other_deduction_description.strip(),
        "contract_type": employee.contract_type,
        "employee_address": employee_address_value,
        "employee_section": employee_section_value,
        "employee_profession": employee_profession_value,
        "autofill_sources": {key: source for key, source in dossier["sources"].items() if str(document_fields.get(key, "")) == suggestions.get(key)},
        "employee_phone": employee.phone or "",
        "employee_email": employee.email or "",
        "employee_birth_date": employee.birth_date.isoformat() if employee.birth_date else "",
        "calculation_id": calculation.id if calculation else None,
        "calculation_type": calculation.calculation_type if calculation else "",
        "calculation_results": calc_results,
        "notice_reference_period": notice_reference_period.strip(),
        "notice_template_version": "1" if document_type == "notificacion_preaviso" else "",
        "notice_date_source": notice_date_source if document_type == "notificacion_preaviso" else "",
        "notice_calculation_amount": int(calculation.amount or 0) if calculation and document_type == "notificacion_preaviso" else 0,
        "notice_calculation_salary": int(calc_inputs.get("salary", 0) or 0) if calculation and document_type == "notificacion_preaviso" else 0,
        "notice_calculation_days": calc_results.get("days", calc_inputs.get("days", 0)) if calculation and document_type == "notificacion_preaviso" else 0,
    }
    document_status = (
        "Aprobado" if intent == "approve"
        else "Firmado" if intent == "signed"
        else "Emitido" if intent in {"print", "docx", "pdf"}
        else "Borrador"
    )
    if document_type == "contrato_trabajo":
        version_number = 1
        root_contract_id = None
        if contract_parent:
            parent_metadata = decode_metadata(contract_parent.observations)
            try:
                root_contract_id = int(parent_metadata.get("contract_root_id") or contract_parent.id)
            except (TypeError, ValueError):
                root_contract_id = contract_parent.id
            previous_versions = []
            existing_contracts = list(db.scalars(
                select(GeneratedCertificate).where(
                    GeneratedCertificate.company_id == company.id,
                    GeneratedCertificate.employee_id == employee.id,
                    GeneratedCertificate.document_type == "contrato_trabajo",
                )
            ))
            for previous in existing_contracts:
                previous_metadata = decode_metadata(previous.observations)
                try:
                    previous_root = int(previous_metadata.get("contract_root_id") or previous.id)
                    previous_version = max(1, int(previous_metadata.get("contract_version") or 1))
                except (TypeError, ValueError):
                    previous_root, previous_version = previous.id, 1
                if previous_root == root_contract_id:
                    previous_versions.append(previous_version)
            version_number = max(previous_versions or [1]) + 1
        metadata.update({
            "contract_version": version_number,
            "contract_parent_id": contract_parent.id if contract_parent else None,
            "contract_root_id": root_contract_id,
            "contract_state": document_status,
        })
    # Las sugerencias del formulario simplificado no deben figurar como pactadas
    # ni siquiera en una vista previa mientras no se haya marcado su confirmación.
    if document_type == "contrato_trabajo" and contract_simplified_submission == "1" and intent == "preview":
        if contract_confirm_payment_frequency.strip().lower() not in {"on", "1", "true", "yes"}:
            metadata["payment_frequency"] = "sin confirmar"
        if contract_confirm_weekly_rest.strip().lower() not in {"on", "1", "true", "yes"}:
            metadata["weekly_rest"] = "sin confirmar"
        if contract_confirm_payment_method.strip().lower() not in {"on", "1", "true", "yes"}:
            metadata["contract_payment_method"] = "sin confirmar"
    title, body = build_document_body(
        document_type,
        company_name=company.legal_name,
        employee_name=employee_name_value,
        employee_document=employee_document_value,
        position=position_value,
        admission_date=admission_value,
        salary=salary_value,
        issue_date=issue_date,
        city=city.strip() or company.city or "Ciudad del Este",
        metadata=metadata,
        company_ruc=company.ruc or "",
        company_address=company.address or "",
        company_phone=company.phone or "",
        company_email=company.email or "",
        legal_representative=company.legal_representative or "",
        employee_address=employee_address_value,
        employee_phone=employee.phone or "",
        employee_email=employee.email or "",
        employee_birth_date=employee.birth_date,
    )
    if document_type == "contrato_trabajo" and contract_text.strip() and intent != "generate_contract":
        body = contract_text.replace("\x00", "").strip()
    if document_type == "contrato_trabajo" and intent != "preview" and has_pending_marker(body):
        raise HTTPException(400, "El texto del contrato todavía contiene datos pendientes. Completalos o volvé a generar el contrato con los datos revisados.")

    if intent in {"preview", "generate_contract"}:
        return JSONResponse(
            {"title": title, "body": body, "document_type": document_type,
             "missing_fields": missing_document_fields if document_type == "contrato_trabajo" else {}},
            headers={"Cache-Control": "no-store, max-age=0"},
        )

    metadata["issuer_snapshot"] = certificate_issuer_snapshot(company, document_type)
    item = GeneratedCertificate(
        company_id=company.id,
        employee_id=employee.id,
        document_type=document_type,
        title=title,
        city=city.strip() or company.city or "Ciudad del Este",
        issue_date=issue_date,
        company_name_snapshot=company.legal_name,
        employee_name_snapshot=employee_name_value,
        employee_document_snapshot=employee_document_value,
        position_snapshot=position_value,
        admission_date_snapshot=admission_value,
        salary_snapshot=salary_value,
        observations=encode_metadata(**metadata),
        body=body,
        status=document_status,
        created_by=user.email,
    )
    db.add(item)
    db.flush()
    if document_type == "contrato_trabajo" and not metadata.get("contract_root_id"):
        metadata["contract_root_id"] = item.id
        item.observations = encode_metadata(**metadata)
    audit_action = "aprobar" if intent == "approve" else "registrar_firma_recibida" if intent == "signed" else "generar"
    write_audit(db, user, audit_action, "documento_laboral", str(item.id), title)
    db.commit()

    if intent == "print":
        return RedirectResponse(f"/app/certificates/{item.id}/print", status_code=303)
    if intent == "docx":
        return RedirectResponse(f"/app/certificates/{item.id}/download.docx", status_code=303)
    if intent == "pdf":
        return RedirectResponse(f"/app/certificates/{item.id}/download.pdf", status_code=303)
    return RedirectResponse(f"/app/certificates?created={item.id}", status_code=303)


def get_allowed_certificate(certificate_id: int, user: User, db: Session) -> GeneratedCertificate:
    item = db.get(GeneratedCertificate, certificate_id)
    if not item or item.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Documento no encontrado.")
    return item


@app.get("/app/certificates/{certificate_id}/print", response_class=HTMLResponse)
def print_certificate(certificate_id: int, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    item = get_allowed_certificate(certificate_id, user, db)
    metadata = decode_metadata(item.observations)
    detail_table = document_detail_table_data(item.document_type, metadata, item.salary_snapshot)
    from base64 import b64encode
    from .receipt_brand import EMPLOYER_DOCUMENTS
    mark = export_data_from_certificate(item).logo_bytes if item.document_type in EMPLOYER_DOCUMENTS else None
    return render(
        request, "certificate_print.html", db, user,
        receipt_mark=b64encode(mark).decode("ascii") if mark else "",
        certificate=item, metadata=metadata, detail_table=detail_table,
        issuer=certificate_issuer_data(item),
        display_body=contract_body_for_display(item.document_type, item.body),
        signature_mode=document_signature_mode(item.document_type),
        receipt_mode=document_receipt_mode(item.document_type),
        notice_letter=is_notice_letter(item.document_type, metadata),
    )


@app.get("/app/certificates/{certificate_id}/download.docx")
def download_certificate_docx(certificate_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    item = get_allowed_certificate(certificate_id, user, db)
    payload = build_docx_bytes(export_data_from_certificate(item))
    filename = safe_download_name(item.title, item.employee_name_snapshot, "docx")
    write_audit(db, user, "descargar", "documento_word", str(item.id), filename)
    db.commit()
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/app/certificates/{certificate_id}/download.pdf")
def download_certificate_pdf(certificate_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    item = get_allowed_certificate(certificate_id, user, db)
    payload = build_pdf_bytes(export_data_from_certificate(item))
    filename = safe_download_name(item.title, item.employee_name_snapshot, "pdf")
    write_audit(db, user, "descargar", "documento_pdf", str(item.id), filename)
    db.commit()
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )



def get_allowed_official_certificate(record_id: int, user: User, db: Session) -> OfficialCertificateRecord:
    item = db.get(OfficialCertificateRecord, record_id)
    if not item or item.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Registro de certificado oficial no encontrado.")
    return item


@app.get("/app/certificates/official")
def official_certificates_page():
    """Legacy path: keep users in the internal labor-document generator."""
    return RedirectResponse("/app/certificates", status_code=303)

@app.post("/app/certificates/official")
def create_official_certificate_record(
    background_tasks: BackgroundTasks,
    company_id: Annotated[int, Form()],
    certificate_type: Annotated[str, Form()],
    employee_id: Annotated[int | None, Form()] = None,
    request_date: Annotated[date | None, Form()] = None,
    notes: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    info = OFFICIAL_CERTIFICATE_TYPES.get(certificate_type)
    if not info:
        raise HTTPException(400, "Tipo de certificado oficial inválido.")
    company = company_allowed(db, user, company_id)
    employee = None
    if employee_id:
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id != company.id:
            raise HTTPException(400, "El funcionario no pertenece a la empresa seleccionada.")
    if info.get("scope") == "persona" and not employee:
        raise HTTPException(400, "Seleccioná el funcionario relacionado con este certificado personal.")
    item = OfficialCertificateRecord(
        company_id=company.id,
        employee_id=employee.id if employee else None,
        institution=info["institution"],
        certificate_type=certificate_type,
        status="Pendiente",
        request_date=request_date or date.today(),
        notes=notes.strip()[:5000],
        created_by=user.email,
        updated_by=user.email,
    )
    db.add(item)
    db.flush()
    write_audit(
        db, user, "crear", "certificado_oficial", str(item.id),
        f"{info['institution']} / {info['label']} / {company.legal_name}",
    )
    _notify_studio_team(
        db, background_tasks, company, user,
        event_type="certificado_oficial_creado",
        title=f"Seguimiento de certificado oficial creado · {info['label']}",
        body=f"Se registró el seguimiento de {info['label']} para {company.legal_name}.",
        target_url="/app/certificates/official",
    )
    db.commit()
    return RedirectResponse(f"/app/certificates/official?created={item.id}", status_code=303)


@app.post("/app/certificates/official/{record_id}/update")
async def update_official_certificate_record(
    record_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    status_value: Annotated[str, Form(alias="status")],
    issue_date: Annotated[date | None, Form()] = None,
    expiry_date: Annotated[date | None, Form()] = None,
    official_number: Annotated[str, Form()] = "",
    result_status: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    file: UploadFile | None = File(default=None),
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    if status_value not in OFFICIAL_CERTIFICATE_STATUSES:
        raise HTTPException(400, "Estado de certificado inválido.")
    item = get_allowed_official_certificate(record_id, user, db)
    company = company_allowed(db, user, item.company_id)
    info = OFFICIAL_CERTIFICATE_TYPES.get(item.certificate_type, {})
    if not info:
        raise HTTPException(400, "El tipo de certificado no existe en el catálogo.")
    if result_status not in OFFICIAL_CERTIFICATE_RESULTS:
        raise HTTPException(400, "Resultado del certificado inválido.")
    if info.get("has_result"):
        if result_status not in {"", "CUMPLE", "NO CUMPLE"}:
            raise HTTPException(400, "Resultado inválido para el Certificado Laboral del MTESS.")
        if status_value == "Emitido" and not result_status:
            raise HTTPException(400, "Registrá el resultado exacto indicado en el Certificado Laboral oficial.")
    elif result_status not in {"", "No aplica"}:
        raise HTTPException(400, "Este documento no utiliza un resultado CUMPLE/NO CUMPLE.")
    else:
        result_status = ""

    existing_document = db.get(Document, item.document_id) if item.document_id else None
    if existing_document and existing_document.company_id != item.company_id:
        raise HTTPException(409, "El archivo vinculado no corresponde a la empresa.")
    if (
        status_value == "Emitido"
        and item.certificate_type == "ips_certificado_cumplimiento"
        and not (expiry_date or item.expiry_date)
    ):
        raise HTTPException(400, "Para el Certificado de Cumplimiento IPS ingresá el vencimiento indicado por el IPS (próximo pago).")

    uploaded = file is not None and bool(file.filename)
    if uploaded:
        payload = await file.read(MAX_UPLOAD_SIZE + 1)
        if len(payload) > MAX_UPLOAD_SIZE:
            raise HTTPException(413, "El archivo supera el límite de tamaño permitido.")
        if not payload:
            raise HTTPException(400, "El archivo está vacío.")
        if payload.startswith(b"%PDF-"):
            content_type = "application/pdf"
            extension = ".pdf"
        elif payload.startswith(b"\x89PNG\r\n\x1a\n"):
            content_type = "image/png"
            extension = ".png"
        elif payload.startswith(b"\xff\xd8\xff"):
            content_type = "image/jpeg"
            extension = ".jpg"
        else:
            raise HTTPException(400, "Adjuntá un PDF o una imagen PNG/JPG válida del original oficial.")
        original_name = safe_filename(file.filename or f"certificado-oficial{extension}")
        if not original_name.lower().endswith(extension):
            original_name = f"{Path(original_name).stem}{extension}"
        stored_name = f"documents/{company.id}/{uuid.uuid4().hex}_{original_name}"
        storage.put(stored_name, payload, content_type)
        document = Document(
            company_id=company.id,
            employee_id=item.employee_id,
            category="Certificado oficial",
            title=f"{info.get('label', 'Certificado oficial')} · {company.legal_name}",
            stored_name=stored_name,
            original_name=original_name,
            content_type=content_type,
            content_bytes=payload if settings.storage_backend == "local" else None,
            uploaded_by=user.email,
        )
        db.add(document)
        db.flush()
        item.document_id = document.id

    if status_value == "Emitido":
        if not uploaded and not existing_document:
            raise HTTPException(400, "Adjuntá el original emitido por MTESS/IPS antes de marcarlo como Emitido.")
        if not uploaded and (not existing_document or existing_document.company_id != item.company_id):
            raise HTTPException(400, "El archivo original vinculado no está disponible para esta empresa.")
        if not uploaded and not storage.exists(existing_document.stored_name):
            raise HTTPException(400, "El archivo original no está disponible en el almacenamiento. Volvé a adjuntarlo antes de confirmar la emisión.")
        issue_date = issue_date or item.issue_date or date.today()
        fixed_expiry = default_expiry_date(item.certificate_type, issue_date)
        expiry_date = fixed_expiry if fixed_expiry else (expiry_date or item.expiry_date)
        if expiry_date and expiry_date < issue_date:
            raise HTTPException(400, "La fecha de vencimiento no puede ser anterior a la fecha de emisión.")
    else:
        issue_date = issue_date or item.issue_date
        expiry_date = expiry_date or item.expiry_date

    previous_status = item.status
    item.status = status_value
    item.issue_date = issue_date
    item.expiry_date = expiry_date
    item.official_number = official_number.strip()[:120]
    item.result_status = result_status
    item.notes = notes.strip()[:5000]
    item.updated_by = user.email
    item.updated_at = datetime.now(UTC)
    audit_detail = (
        f"{info.get('label', item.certificate_type)}; estado={previous_status} → {item.status}; "
        f"emisión={item.issue_date.isoformat() if item.issue_date else 'sin registrar'}; "
        f"vencimiento={item.expiry_date.isoformat() if item.expiry_date else 'sin registrar'}; "
        f"número={item.official_number or 'sin registrar'}; resultado={item.result_status or 'sin registrar'}; "
        f"original_document_id={item.document_id or 'sin adjuntar'}"
    )
    write_audit(db, user, "actualizar", "certificado_oficial", str(item.id), audit_detail)
    if previous_status != item.status:
        _notify_studio_team(
            db, background_tasks, company, user,
            event_type="certificado_oficial_estado",
            title=f"Estado de certificado actualizado · {info.get('label', item.certificate_type)}",
            body=f"El seguimiento de {info.get('label', item.certificate_type)} para {company.legal_name} cambió de {previous_status} a {item.status}.",
            target_url="/app/certificates/official",
        )
    db.commit()
    return RedirectResponse(f"/app/certificates/official?updated={item.id}", status_code=303)


def _csv_safe_cell(value):
    """Prevent spreadsheet formula execution when text exports are opened in Excel/LibreOffice."""
    if not isinstance(value, str):
        return value
    trimmed = value.lstrip(" \t\r\n")
    if value.startswith(("\t", "\r", "\n")) or (trimmed and trimmed[0] in {"=", "+", "-", "@"}):
        return "'" + value
    return value


@app.get("/app/reports", response_class=HTMLResponse)
def reports_page(
    request: Request,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    company_id, employee_id = default_labor_context(
        request, db, user, company_ids, company_id, employee_id
    )
    # The catalog renders metadata only. Do not fetch salaries, certificates or
    # payroll records until the user opens a report.
    return render(
        request,
        "reports.html",
        db,
        user,
        selected_company=company_id,
        selected_employee=employee_id,
        report_groups=[
            {
                "title": group["title"],
                "reports": [
                    spec for spec in group["reports"]
                    if spec.key not in _REPORT_SENSITIVE_KEYS or user.role in {"administrador", "contador", "auxiliar"}
                ],
            }
            for group in REPORT_GROUPS
            if any(spec.key not in _REPORT_SENSITIVE_KEYS or user.role in {"administrador", "contador", "auxiliar"} for spec in group["reports"])
        ],
        report_count=sum(
            1 for spec in REPORTS.values()
            if spec.key not in _REPORT_SENSITIVE_KEYS or user.role in {"administrador", "contador", "auxiliar"}
        ),
    )


@app.get("/app/reports/export.csv")
def reports_export_csv(
    company_id: int,
    employee_id: OptionalQueryId = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    query = select(CalculationRecord).where(CalculationRecord.company_id == company.id)
    if employee_id:
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id != company.id:
            raise HTTPException(404)
        query = query.where(CalculationRecord.employee_id == employee.id)
    items = list(db.scalars(query.order_by(CalculationRecord.created_at.desc())))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Fecha", "Empresa", "Funcionario", "Tipo", "Periodo", "Monto", "Estado", "Origen", "Creado por"])
    for item in items:
        writer.writerow([_csv_safe_cell(value) for value in [
            item.created_at.strftime("%d/%m/%Y %H:%M"),
            company.legal_name,
            item.employee.full_name if item.employee else "",
            calculation_label(item.calculation_type),
            item.reference_period,
            item.amount,
            item.status,
            item.source,
            item.created_by,
        ]])
    filename = safe_download_name(f"Informe de cálculos {company.legal_name}", "", "csv")
    return StreamingResponse(
        iter(["\ufeff" + output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/app/reports/employees/{employee_id}.pdf")
def employee_integral_report(
    employee_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    company = employee.company
    calculations = list(db.scalars(select(CalculationRecord).where(CalculationRecord.employee_id == employee.id).order_by(CalculationRecord.created_at.desc())))
    certificates = list(db.scalars(select(GeneratedCertificate).where(GeneratedCertificate.employee_id == employee.id).order_by(GeneratedCertificate.created_at.desc())))
    vacations = list(db.scalars(select(Vacation).where(Vacation.employee_id == employee.id).order_by(Vacation.period_year.desc())))
    aguinaldos = list(db.scalars(select(Aguinaldo).where(Aguinaldo.employee_id == employee.id).order_by(Aguinaldo.year.desc())))
    historical_notice_overview = notice_history_summary(db, employee.id)
    historical_notice_rows = notice_history_page(
        db, company_ids_for_user(db, user), company_id=employee.company_id,
        employee_id=employee.id, page=1, page_size=12
    )["rows"]
    historical_vacation_overview = historical_vacation_summary(db, employee.id)
    historical_vacation_rows = historical_vacation_page(
        db, company_ids_for_user(db, user), company_id=employee.company_id,
        employee_id=employee.id, page=1, page_size=12
    )["rows"]
    branding = get_or_create_branding(db, company)
    db.commit()
    payload = build_employee_report_pdf(
        company=company,
        employee=employee,
        current_salary=salary_at(db, employee, current_paraguay_date()),
        calculations=calculations,
        certificates=certificates,
        vacations=vacations,
        aguinaldos=aguinaldos,
        branding=branding,
        historical_vacations=historical_vacation_rows,
        historical_vacation_count=historical_vacation_overview["count"],
        historical_notices=historical_notice_rows,
        historical_notice_count=historical_notice_overview["count"],
    )
    filename = safe_download_name("Informe integral", employee.full_name, "pdf")
    write_audit(db, user, "descargar", "informe_integral", str(employee.id), filename)
    db.commit()
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )




# Shared, tenant-scoped report catalog, query API and export endpoints.
_REPORT_SENSITIVE_KEYS = {"listado-examen-medico"}
_REPORT_EXPORT_LIMIT = 25000


def _validate_report_scope(report_key: str, company_id: int | None, employee_id: int | None, user: User, db: Session):
    spec = get_report(report_key)
    if spec is None:
        raise HTTPException(404, "El submódulo de informe no existe.")
    if spec.key in _REPORT_SENSITIVE_KEYS and user.role not in {"administrador", "contador", "auxiliar"}:
        raise HTTPException(403, "Tu perfil no está autorizado para consultar exámenes médicos.")
    allowed_company_ids = company_ids_for_user(db, user)
    if company_id is not None and company_id not in allowed_company_ids:
        raise HTTPException(404, "La empresa no está disponible para este usuario.")
    if employee_id is not None:
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id not in allowed_company_ids:
            raise HTTPException(404, "El funcionario no está disponible para este usuario.")
        if company_id is not None and employee.company_id != company_id:
            raise HTTPException(404, "El funcionario no pertenece a la empresa seleccionada.")
    return spec, allowed_company_ids


def _report_query_parameters(q, company_id, employee_id, status_filter, year, period, page, page_size, sort):
    params = {}
    for key, value in (
        ("q", q), ("company_id", company_id), ("employee_id", employee_id),
        ("status", status_filter), ("year", year), ("period", period),
        ("page_size", page_size), ("sort", sort),
    ):
        if value not in (None, ""):
            params[key] = value
    if page not in (None, 1):
        params["page"] = page
    return params


def _all_report_export_rows(db, spec, company_ids, company_id, employee_id, q, status_filter, year, period, sort):
    result = fetch_report(db, spec, company_ids, company_id, employee_id, q, status_filter, year, period,
                          1, 100, sort, export_limit=_REPORT_EXPORT_LIMIT)
    if result.get("export_limit_exceeded"):
        raise HTTPException(422, f"El informe contiene más de {_REPORT_EXPORT_LIMIT:,} registros. Filtrá por empresa, período o año para exportarlo completo.".replace(",", "."))
    return result["records"], len(result["records"])


def _report_export_response(report_key, output_format, company_id, employee_id, q, status_filter, year, period, sort, user, db, *, preview=False):
    spec, allowed_company_ids = _validate_report_scope(report_key, company_id, employee_id, user, db)
    fmt = (output_format or "xlsx").strip().lower()
    if fmt not in {"xlsx", "pdf", "csv"}:
        raise HTTPException(400, "Formato no admitido. Usá xlsx, pdf o csv.")
    rows, total = _all_report_export_rows(
        db, spec, allowed_company_ids, company_id, employee_id, q, status_filter, year, period, sort
    )
    company_name = db.get(Company, company_id).legal_name if company_id is not None else "Todas las autorizadas"
    employee_name = db.get(Employee, employee_id).full_name if employee_id is not None else "Todos"
    metadata = {"Emitido": current_paraguay_date().strftime("%d/%m/%Y"), "Empresa": company_name,
                "Funcionario": employee_name, "Estado": status_filter or "Todos",
                "Año": year or "Todos", "Período": period or "Todos", "Búsqueda": q or "Sin filtro"}
    if fmt == "xlsx":
        payload = make_xlsx(spec, rows, metadata=metadata)
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif fmt == "pdf":
        payload = make_pdf(spec, rows, company_name, metadata=metadata)
        media_type = "application/pdf"
    else:
        output = io.StringIO()
        writer = csv.writer(output)
        columns = report_columns(spec)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([_csv_safe_cell(row.get(column, "")) for column in columns])
        payload = ("\ufeff" + output.getvalue()).encode("utf-8")
        media_type = "text/csv; charset=utf-8"
    filename = safe_download_name(f"Informe {spec.label}", "", fmt)
    write_audit(db, user, "descargar", "informe_laboral", spec.key, f"formato={fmt}; filas={len(rows)}; total={total}")
    db.commit()
    disposition = "inline" if preview and fmt == "pdf" else "attachment"
    headers = {"Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename)}",
               "X-Report-Total-Available": str(total), "Cache-Control": "private, no-store"}
    return Response(content=payload, media_type=media_type, headers=headers)


@app.get("/api/reports/catalog")
def reports_catalog_api(user: User = Depends(require_user), db: Session = Depends(get_db)):
    groups = []
    for group in REPORT_GROUPS:
        visible = [
            {
                "key": spec.key,
                "label": spec.label,
                "group": spec.group,
                "description": spec.description,
                "note": spec.note,
                "endpoint": f"/api/reports/{spec.key}",
                "export_endpoint": f"/api/reports/{spec.key}/export",
            }
            for spec in group["reports"]
            if spec.key not in _REPORT_SENSITIVE_KEYS or user.role in {"administrador", "contador", "auxiliar"}
        ]
        if visible:
            groups.append({"title": group["title"], "reports": visible})
    return {"version": APP_VERSION, "total": sum(len(group["reports"]) for group in groups), "groups": groups}


@app.get("/api/reports/{report_key}")
def report_data_api(
    report_key: str,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    q: str = "",
    status: str = "",
    year: int | None = None,
    period: str = "",
    page: int = 1,
    page_size: int = 25,
    sort: str = "",
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    spec, allowed_company_ids = _validate_report_scope(report_key, company_id, employee_id, user, db)
    if year is not None and (year < 1900 or year > 2100):
        raise HTTPException(400, "El año debe estar entre 1900 y 2100.")
    result = fetch_report(
        db, spec, allowed_company_ids, company_id, employee_id, q, status, year, period, page, page_size, sort
    )
    return {
        "report": {"key": spec.key, "label": spec.label, "group": spec.group, "description": spec.description, "note": spec.note},
        **result,
    }


@app.get("/api/reports/{report_key}/export")
def report_data_api_export(
    report_key: str,
    format: str = "xlsx",
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    q: str = "",
    status: str = "",
    year: int | None = None,
    period: str = "",
    sort: str = "",
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if year is not None and (year < 1900 or year > 2100):
        raise HTTPException(400, "El año debe estar entre 1900 y 2100.")
    return _report_export_response(
        report_key, format, company_id, employee_id, q, status, year, period, sort, user, db
    )


@app.get("/app/reports/{report_key}/export")
def report_page_export(
    report_key: str,
    format: str = "xlsx",
    preview: bool = False,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    q: str = "",
    status: str = "",
    year: int | None = None,
    period: str = "",
    sort: str = "",
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if year is not None and (year < 1900 or year > 2100):
        raise HTTPException(400, "El año debe estar entre 1900 y 2100.")
    return _report_export_response(
        report_key, format, company_id, employee_id, q, status, year, period, sort, user, db, preview=preview
    )




@app.get("/app/payrolls/{payroll_id}/documentacion.zip")
def payroll_company_documents(
    payroll_id: int,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar", "empresa")),
    db: Session = Depends(get_db),
):
    """Internal employer package, all employees, never a REOP/REI export."""
    from .calculator_routes import payroll_result
    from .liquidation_export import build_liquidation_pdf
    payroll = db.get(Payroll, payroll_id)
    if not payroll or payroll.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if payroll.status != "Cerrada":
        raise HTTPException(409, "Cerrá la nómina antes de descargar el paquete empresarial definitivo.")
    lines = list(db.scalars(select(PayrollLine).join(Employee, Employee.id == PayrollLine.employee_id)
        .where(PayrollLine.payroll_id == payroll.id, Employee.company_id == payroll.company_id)
        .options(selectinload(PayrollLine.employee)).order_by(PayrollLine.id)))
    if not lines or len(lines) > 500:
        raise HTTPException(422, "Para descargar el paquete se requieren entre 1 y 500 funcionarios.")
    details = {item.payroll_line_id: item for item in db.scalars(select(PayrollComplianceDetail).where(
        PayrollComplianceDetail.payroll_line_id.in_([line.id for line in lines])))}
    from .mixed_payroll_draft import is_mixed_line
    if any(is_mixed_line(line) for line in lines):
        raise HTTPException(409, "La nómina contiene tramos consolidados; descargá los recibos originales por vínculo y los informes por separado.")
    receipts = [(line.id, payroll_result(payroll, line, details.get(line.id))) for line in lines]
    keys = ("planilla-de-pago", "orden-pago-salarial", "costo-laboral-mensual", "asistencia-nomina")
    metadata = {"Empresa": payroll.company.legal_name, "Período": payroll.period, "Estado": payroll.status,
                "Funcionario": "Todos (IPS Sí y No)", "Emitido": current_paraguay_date().strftime("%d/%m/%Y")}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for key in keys:
            spec = get_report(key)
            rows, count = _all_report_export_rows(db, spec, [payroll.company_id], payroll.company_id,
                                                  None, "", "Cerrada", None, payroll.period, "employee")
            if count != len(lines):
                raise HTTPException(409, "El informe no coincide con el conjunto de la nómina.")
            archive.writestr(key + ".xlsx", make_xlsx(spec, rows, metadata=metadata))
            archive.writestr(key + ".pdf", make_pdf(spec, rows, payroll.company.legal_name, metadata=metadata))
        from .receipt_brand import company_logo
        logo = company_logo(payroll.company)
        for line_id, result in receipts:
            archive.writestr(f"recibos/recibo-{line_id}.pdf", build_liquidation_pdf(result, logo=logo))
        archive.writestr("LEEME.txt", "Documentación interna de nómina cerrada. Incluye todos los funcionarios. No acredita pago, firma ni presentación oficial. Los aportes faltantes se dejan sin dato. REOP y REI se preparan por separado con sus propios filtros.")
    write_audit(db, user, "descargar", "documentacion_nomina", str(payroll.id), f"funcionarios={len(lines)}")
    db.commit()
    return Response(output.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="documentacion-nomina-{payroll.id}-{payroll.period}.zip"',
        "Cache-Control": "private, no-store"})


# Submódulo dedicado de recibos internos de liquidación salarial.
_SALARY_REPORT_TYPES = ("salary", "suite_salary")


def _salary_report_record(db: Session, user: User, calculation_id: int):
    from .salary_report_service import SALARY_CALCULATION_TYPES

    item = db.get(CalculationRecord, calculation_id)
    if (
        not item
        or item.company_id not in company_ids_for_user(db, user)
        or item.calculation_type not in SALARY_CALCULATION_TYPES
        or not item.employee_id
    ):
        raise HTTPException(404, "Liquidación de salario no encontrada.")
    employee = db.get(Employee, item.employee_id)
    company = db.get(Company, item.company_id)
    if not employee or not company or employee.company_id != company.id:
        raise HTTPException(404, "La liquidación no tiene un funcionario válido asociado.")
    return item, company, employee


@app.get("/app/reports/liquidaciones-salarios", response_class=HTMLResponse)
def salary_settlements_report_page(
    request: Request,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    period: str = "",
    status: str = "",
    q: str = "",
    page: int = 1,
    page_size: int = 100,
    sort: str = "period",
    direction: str = "desc",
    history_all: str = "",
    source: str = "all",
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    from .salary_report_service import SALARY_CALCULATION_TYPES
    from .unified_labor_history import _superseded_salary_record_ids

    allowed_ids = company_ids_for_user(db, user)
    company_id, employee_id = default_labor_context(request, db, user, allowed_ids, company_id, employee_id)
    period = clean_text(period, max_length=7)
    if period:
        if not re.fullmatch(r"\d{4}-\d{2}", period):
            raise HTTPException(422, "El período debe tener formato AAAA-MM.")
        try:
            date.fromisoformat(period + "-01")
        except ValueError as exc:
            raise HTTPException(422, "Seleccioná un mes válido.") from exc
    status = clean_text(status, max_length=30)
    q = clean_text(q, max_length=120)

    companies = seed_choices(db, select(Company).where(Company.id.in_(allowed_ids)).order_by(Company.legal_name), Company, request=request) if allowed_ids else []
    employees_query = (
        select(Employee).where(Employee.company_id.in_(allowed_ids)).order_by(Employee.full_name)
        if allowed_ids else select(Employee).where(False)
    )
    if company_id:
        employees_query = employees_query.where(Employee.company_id == company_id)
    employees = seed_choices(db, employees_query, Employee, request=request)

    # El mismo informe combina liquidaciones nuevas con MOV históricos.
    # Los antecedentes MOV no generan recibos ni cálculos aprobados.
    from .salary_report_unified import salary_report_unified

    show_superseded = history_all == "1"
    superseded_ids = (
        _superseded_salary_record_ids(db, tuple(allowed_ids), company_id, employee_id)
        if not show_superseded else set()
    )
    if source not in {"all", "current", "historical"}:
        raise HTTPException(422, "Origen salarial inválido.")
    if sort not in {"date", "company", "employee", "period", "status", "amount"}:
        sort = "period"
    direction = "asc" if direction == "asc" else "desc"
    try:
        total, items = salary_report_unified(
            db, allowed_ids, SALARY_CALCULATION_TYPES,
            company_id=company_id, employee_id=employee_id,
            period=period, status=status, q=q, source=source,
            superseded_ids=superseded_ids, sort=sort, direction=direction,
            page=page, page_size=page_size,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    pager = Pagination("/app/reports/liquidaciones-salarios", total, page, page_size, {
        "company_id": company_id, "employee_id": employee_id, "q": q, "period": period,
        "status": status, "sort": sort, "direction": direction,
        "source": source if source != "all" else None,
        "history_all": "1" if show_superseded else None,
    })
    from urllib.parse import urlencode
    toggle_fields = {
        key: value for key, value in request.query_params.items()
        if key not in {"history_all", "page"}
    }
    if not show_superseded:
        toggle_fields["history_all"] = "1"
    history_toggle_query = urlencode(toggle_fields)
    page, page_size, pages = pager.page, pager.page_size, pager.pages
    return render(
        request, "salary_settlement_index.html", db, user,
        companies=companies, employees=employees, items=items, total=total, page=page, pages=pages,
        page_size=page_size, selected_company=company_id, selected_employee=employee_id,
        filters={"period": period, "status": status, "q": q, "sort": sort, "direction": direction, "source": source},
        show_superseded=show_superseded, history_toggle_query=history_toggle_query,
        pager=pager,
    )

@app.get("/app/reports/liquidaciones-salarios/recibos.zip")
def salary_settlement_company_zip(
    company_id: int,
    period: str,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Download all operational salary receipts for an authorized company/month."""
    from .salary_report_service import build_salary_report_model, build_salary_report_pdf
    from .unified_labor_history import _superseded_salary_record_ids
    import unicodedata

    if company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Empresa no encontrada.")
    if not re.fullmatch(r"\d{4}-\d{2}", period):
        raise HTTPException(422, "Seleccioná un mes válido.")
    try:
        date.fromisoformat(period + "-01")
    except ValueError as exc:
        raise HTTPException(422, "Seleccioná un mes válido.") from exc
    company = db.get(Company, company_id)
    if not company:
        raise HTTPException(404, "Empresa no encontrada.")
    superseded = _superseded_salary_record_ids(db, (company_id,), company_id, None)
    query = (
        select(CalculationRecord, Employee)
        .join(Employee, Employee.id == CalculationRecord.employee_id)
        .where(CalculationRecord.company_id == company_id,
               Employee.company_id == company_id,
               CalculationRecord.calculation_type.in_(_SALARY_REPORT_TYPES),
               CalculationRecord.reference_period == period,
               CalculationRecord.status.in_(("Borrador", "Revisar", "En Revisión", "Aprobado", "Validado")))
        .order_by(Employee.full_name, Employee.id, CalculationRecord.id)
    )
    if superseded:
        query = query.where(CalculationRecord.id.not_in(superseded))
    records = list(db.execute(query.limit(501)))
    if not records:
        raise HTTPException(404, "No hay liquidaciones operativas para esta empresa y mes.")
    if len(records) > 500:
        raise HTTPException(422, "El ZIP admite hasta 500 recibos por empresa y mes.")

    def slug(value):
        ascii_name = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
        return re.sub(r"[^A-Za-z0-9]+", "-", ascii_name).strip("-")[:90] or "sin-nombre"

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as bundle:
        for item, employee in records:
            model = build_salary_report_model(db, item, company, employee)
            from .reop_receipt_qr import attach_reop_qr
            attach_reop_qr(db, company, item, model, storage)
            payload = build_salary_report_pdf(model)
            if not payload.startswith(b"%PDF"):
                raise HTTPException(500, "No se pudo generar un recibo válido. No se descargó un ZIP parcial.")
            name = f"{slug(employee.full_name)}-{model['code']}.pdf"
            bundle.writestr(name, payload)
            ruc_trace = (f" · RUC original {model['original_employer_ruc']} · RUC impreso {model['employer_ruc']}"
                         if model.get("employer_ruc_corrected") else "")
            write_audit(db, user, "reimpresion_pdf_liquidacion_salario", "liquidacion_salario", str(item.id),
                        f"ZIP mensual · período {period} · neto Gs. {format_gs(model['net'])}" + ruc_trace)
    write_audit(db, user, "descargar_zip", "liquidacion_salario_empresa", str(company_id),
                f"Período {period} · recibos={len(records)}")
    db.commit()
    return Response(output.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="Liquidaciones-{slug(company.legal_name)}-{period}.zip"',
        "Cache-Control": "private, no-store",
    })


@app.get("/app/reports/liquidaciones-salarios/{calculation_id}", response_class=HTMLResponse)
def salary_settlement_report_detail(
    request: Request,
    calculation_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    from .salary_report_service import build_salary_report_model, salary_report_history
    from .reop_salary_service import (
        REOP_COMMUNICATIONS_URL,
        REOP_FORMS_URL,
        build_reop_salary_payload,
    )

    item, company, employee = _salary_report_record(db, user, calculation_id)
    model = build_salary_report_model(db, item, company, employee)
    history = salary_report_history(db, item)
    audit_events = list(db.scalars(
        select(AuditLog).where(
            AuditLog.studio_id == user.studio_id,
            AuditLog.entity == "liquidacion_salario",
            AuditLog.entity_id == str(item.id),
        ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(20)
    )) if user.studio_id else []
    reop_default_payload = build_reop_salary_payload(db, item, company, employee, model)
    reop_batches = list(db.scalars(
        select(IntegrationBatch)
        .where(
            IntegrationBatch.company_id == company.id,
            IntegrationBatch.calculation_record_id == item.id,
            IntegrationBatch.authority == "REOP",
        )
        .order_by(IntegrationBatch.created_at.desc(), IntegrationBatch.id.desc())
        .limit(20)
    ))
    reop_receipt_available = {}
    for batch in reop_batches:
        try:
            reop_receipt_available[batch.id] = bool(
                batch.receipt_bytes is not None
                or (batch.receipt_storage_key and storage.exists(batch.receipt_storage_key))
            )
        except Exception:
            reop_receipt_available[batch.id] = batch.receipt_bytes is not None
    return render(
        request, "salary_settlement_detail.html", db, user,
        item=item, model=model, history=history, audit_events=audit_events,
        salary_next_url=next_salary_url(item),
        reop_batches=reop_batches,
        reop_receipt_available=reop_receipt_available,
        reop_default_payload=reop_default_payload,
        reop_communications_url=REOP_COMMUNICATIONS_URL,
        reop_forms_url=REOP_FORMS_URL,
        reop_can_manage=user.role in {"administrador", "contador"},
        integration_batch_transitions={key: sorted(value) for key, value in INTEGRATION_BATCH_STATUS_TRANSITIONS.items()},
        reop_direct_enabled=settings.reop_direct_enabled,
        auto_print=request.query_params.get("imprimir") == "1",
    )


@app.post("/app/reports/liquidaciones-salarios/{calculation_id}/reop/prepare")
def prepare_reop_salary_submission(
    calculation_id: int,
    payment_date: Annotated[str, Form()] = "",
    payment_method: Annotated[str, Form()] = "",
    days_worked: Annotated[str, Form()] = "",
    hours_worked: Annotated[str, Form()] = "",
    pieces_or_tasks: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Prepare a traceable handoff packet; this route does not transmit data to MTESS."""
    import hashlib
    from .salary_report_service import build_salary_report_model
    from .reop_salary_service import (
        XLSX_MIME,
        build_reop_salary_handoff_workbook,
        build_reop_salary_payload,
        validate_reop_profile_readiness,
        validate_reop_salary_payload,
    )

    item, company, employee = _salary_report_record(db, user, calculation_id)
    from .employment_period_service import periods_for_employee,payroll_period_intersections
    try:
        first=date.fromisoformat(item.reference_period+"-01")
        last=first.replace(day=calendar.monthrange(first.year,first.month)[1])
        if len(payroll_period_intersections(periods_for_employee(db,employee.id),first,last))>1:
            raise ValueError("El mes contiene varios vínculos; requiere comunicación oficial conciliada por tramo.")
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc
    if (item.status or "").strip() not in {"Aprobado", "Validado"}:
        raise HTTPException(409, "Solo se puede preparar una comunicación REOP a partir de un cálculo aprobado o validado.")
    if json_dict(item.result_json).get("external_rectification_provenance"):
        raise HTTPException(409,"Este recibo sustituye una declaración rectificada externamente. No se debe presentar de nuevo por este flujo.")
    model = build_salary_report_model(db, item, company, employee)
    if not model.get("can_reprint"):
        raise HTTPException(409, "No se puede preparar una comunicación a partir de un cálculo anulado.")

    latest = db.scalar(
        select(IntegrationBatch)
        .where(
            IntegrationBatch.company_id == company.id,
            IntegrationBatch.calculation_record_id == item.id,
            IntegrationBatch.authority == "REOP",
        )
        .order_by(IntegrationBatch.created_at.desc(), IntegrationBatch.id.desc())
        .limit(1)
    )
    if latest and latest.status in {"Validado", "Presentado", "Aceptado"}:
        raise HTTPException(409, f"El intento REOP #{latest.id} está en estado {latest.status}. Continuá ese flujo antes de crear otro.")
    if latest and latest.status == "Generado" and not (latest.error_message or "").strip():
        raise HTTPException(409, f"Ya existe un intento REOP #{latest.id} listo para validar.")

    payload = build_reop_salary_payload(
        db, item, company, employee, model,
        payment_date=payment_date,
        payment_method=payment_method,
        days_worked=days_worked,
        hours_worked=hours_worked,
        pieces_or_tasks=pieces_or_tasks,
    )
    payload["profile_validation_errors"] = validate_reop_profile_readiness(db, company, employee)
    errors = validate_reop_salary_payload(payload)
    content = build_reop_salary_handoff_workbook(payload)
    batch = IntegrationBatch(
        studio_id=company.studio_id,
        company_id=company.id,
        calculation_record_id=item.id,
        payload_json=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        authority="REOP",
        batch_type="Liquidación salarial individual",
        period=str(payload.get("period") or item.reference_period or ""),
        status="Generado",
        file_sha256=hashlib.sha256(content).hexdigest(),
        item_count=1,
        error_message="\n".join(errors),
        created_by=user.email,
    )
    db.add(batch)
    db.flush()
    safe_ruc = re.sub(r"[^A-Za-z0-9_-]+", "-", company.ruc or str(company.id)).strip("-") or str(company.id)
    period_tag = re.sub(r"[^0-9-]", "", str(payload.get("period") or "sin-periodo")) or "sin-periodo"
    batch.file_name = safe_filename(
        f"reop_preparacion_salario_{safe_ruc}_{period_tag}_calc-{item.id}_lote-{batch.id}.xlsx"
    )
    if settings.storage_backend == "s3":
        key = f"integrations/{company.id}/reop-salary/batch-{batch.id}.xlsx"
        storage.put(key, content, XLSX_MIME)
        batch.storage_key = key
        batch.file_bytes = None
    else:
        # The database copy survives ephemeral local disks in hosted environments.
        batch.file_bytes = content
        batch.storage_key = ""
    write_audit(
        db, user, "preparar", "lote_integracion", str(batch.id),
        f"REOP · cálculo #{item.id} · período {payload.get('period') or ''} · SHA-256 {batch.file_sha256}",
    )
    db.commit()
    flag = "&reop_validation_error=1" if errors else ""
    return RedirectResponse(
        f"/app/reports/liquidaciones-salarios/{item.id}?reop_batch={batch.id}{flag}",
        status_code=303,
    )


@app.post("/app/reports/liquidaciones-salarios/{calculation_id}/reop/{batch_id}/validate")
def validate_reop_salary_submission(
    calculation_id: int,
    batch_id: int,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Apply local preflight validation and approval; never claims MTESS acceptance."""
    from .reop_salary_service import validate_reop_profile_readiness, validate_reop_salary_payload

    item, company, employee = _salary_report_record(db, user, calculation_id)
    batch = db.get(IntegrationBatch, batch_id)
    if (
        not batch
        or batch.company_id != company.id
        or batch.calculation_record_id != item.id
        or batch.authority != "REOP"
    ):
        raise HTTPException(404, "No se encontró el intento REOP para este cálculo.")
    if batch.status != "Generado":
        raise HTTPException(409, f"Solo se puede validar un intento en estado Generado; estado actual: {batch.status}.")
    try:
        payload = json.loads(batch.payload_json or "{}")
    except (json.JSONDecodeError, TypeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    from .reop_salary_service import check_salary_evidence
    errors = list(dict.fromkeys([
        *validate_reop_salary_payload(payload),
        *validate_reop_profile_readiness(db, company, employee),
        *check_salary_evidence(db, item, employee, payload),
    ]))
    if errors:
        batch.error_message = "\n".join(errors)
        write_audit(
            db, user, "validacion_bloqueada", "lote_integracion", str(batch.id),
            f"REOP · cálculo #{item.id} · {len(errors)} validaciones pendientes",
        )
        db.commit()
        return RedirectResponse(
            f"/app/reports/liquidaciones-salarios/{item.id}?reop_batch={batch.id}&reop_validation_error=1",
            status_code=303,
        )
    if settings.compliance_dual_approval and batch.created_by == user.email:
        raise HTTPException(409, "La política de doble aprobación exige que valide otro usuario autorizado.")
    batch.status = "Validado"
    batch.approved_by = user.email
    batch.error_message = ""
    write_audit(
        db, user, "validar", "lote_integracion", str(batch.id),
        f"REOP · validación local aprobada para cálculo #{item.id}; pendiente de presentación en el portal oficial.",
    )
    db.commit()
    return RedirectResponse(
        f"/app/reports/liquidaciones-salarios/{item.id}?reop_batch={batch.id}",
        status_code=303,
    )


@app.post("/app/reports/liquidaciones-salarios/{calculation_id}/reimprimir")
def salary_settlement_reprint(
    calculation_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    from .salary_report_service import build_salary_report_model

    item, company, employee = _salary_report_record(db, user, calculation_id)
    model = build_salary_report_model(db, item, company, employee)
    if not model["can_reprint"]:
        raise HTTPException(409, "No se puede reimprimir un cálculo anulado.")
    write_audit(
        db, user, "reimpresion_liquidacion_salario", "liquidacion_salario", str(item.id),
        f"Impresión HTML · período {model['period']} · neto Gs. {format_gs(model['net'])}",
    )
    db.commit()
    return RedirectResponse(f"/app/reports/liquidaciones-salarios/{item.id}?imprimir=1", status_code=303)


@app.post("/app/reports/liquidaciones-salarios/{calculation_id}/datos-recibo")
def save_salary_receipt_details(
    calculation_id: int,
    period_start: Annotated[date, Form()],
    period_end: Annotated[date, Form()],
    days_worked: Annotated[int, Form()],
    hours_worked: Annotated[Decimal, Form()],
    payment_method: Annotated[str, Form()] = "",
    payment_date: Annotated[str, Form()] = "",
    pieces_or_tasks: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Anexo declarativo auditable: no recalcula ni modifica los haberes."""
    from .salary_data import calculation_fingerprint

    item, company, employee = _salary_report_record(db, user, calculation_id)
    if item.status == "Anulado":
        raise HTTPException(409, "Un cálculo anulado solo admite consulta histórica. Creá o rectificá uno vigente.")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(item.reference_period or "")):
        raise HTTPException(422, "Período salarial inválido.")
    from calendar import monthrange
    year, month = map(int, item.reference_period.split("-"))
    first, last = date(year, month, 1), date(year, month, monthrange(year, month)[1])
    if not first <= period_start <= period_end <= last:
        raise HTTPException(422, "Las fechas deben corresponder al período liquidado.")
    if not 0 <= days_worked <= 31 or not Decimal("0") <= hours_worked <= Decimal("744"):
        raise HTTPException(422, "Días u horas efectivas fuera de rango.")
    method = clean_text(payment_method, max_length=100)
    if not method or method not in {"Efectivo", "Cheque", "Banco", "Transferencia", "Giro", "Otro documentado"}:
        raise HTTPException(422, "Indicá una forma de pago válida.")
    try:
        paid_on = date.fromisoformat(payment_date) if payment_date.strip() else None
    except ValueError:
        raise HTTPException(422, "Fecha real de pago inválida.") from None
    if paid_on and paid_on < period_start:
        raise HTTPException(422, "La fecha del pago no puede ser anterior al período liquidado sin una justificación documental.")
    try:
        pieces = int(pieces_or_tasks) if pieces_or_tasks.strip() else None
    except ValueError:
        raise HTTPException(422, "Cantidad de piezas o tareas inválida.") from None
    if pieces is not None and not 0 <= pieces <= 100000000:
        raise HTTPException(422, "Cantidad de piezas o tareas fuera de rango.")
    detail = db.scalar(select(SalaryImportDetail).where(
        SalaryImportDetail.company_id == company.id,
        SalaryImportDetail.calculation_record_id == item.id,
    ))
    if detail is None:
        detail = SalaryImportDetail(company_id=company.id, calculation_record_id=item.id)
        db.add(detail)
    detail.source_sha256 = calculation_fingerprint(item)
    detail.period_start, detail.period_end = period_start, period_end
    detail.days_worked, detail.hours_worked = days_worked, hours_worked
    detail.payment_method = method
    detail.payment_date, detail.pieces_or_tasks = paid_on, pieces
    detail.updated_by = user.email
    write_audit(
        db, user, "datos_recibo_salarial", "liquidacion_salario", str(item.id),
        f"Anexo {period_start} a {period_end}; jornadas {days_worked}; horas {hours_worked}; "
        f"medio {method}; fecha de pago {paid_on or 'pendiente'}; piezas {pieces if pieces is not None else 'pendiente'}",
    )
    db.commit()
    return RedirectResponse(
        f"/app/reports/liquidaciones-salarios/{item.id}?datos_guardados=1",
        status_code=303,
    )


@app.get("/app/reports/liquidaciones-salarios/{calculation_id}/pdf")
def salary_settlement_report_pdf(
    calculation_id: int,
    vista: bool = False,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    from .salary_report_service import build_salary_report_model, build_salary_report_pdf

    item, company, employee = _salary_report_record(db, user, calculation_id)
    model = build_salary_report_model(db, item, company, employee)
    from .reop_receipt_qr import attach_reop_qr
    attach_reop_qr(db, company, item, model, storage)
    # Se usa el MISMO PDF para vista previa y descarga. La vista previa es
    # una consulta interna, no una reimpresión: no debe registrar una descarga.
    payload = build_salary_report_pdf(model)
    if not payload.startswith(b"%PDF"):
        raise HTTPException(500, "No se pudo generar un archivo PDF válido.")
    if not vista:
        ruc_trace = (f" · RUC original {model['original_employer_ruc']} · RUC impreso {model['employer_ruc']}"
                     if model.get("employer_ruc_corrected") else "")
        write_audit(
            db, user,
            "descarga_pdf_anulado" if model["is_annulled"] else "reimpresion_pdf_liquidacion_salario",
            "liquidacion_salario", str(item.id),
            f"{'Copia anulada' if model['is_annulled'] else 'PDF'} · período {model['period']} · neto Gs. {format_gs(model['net'])}" + ruc_trace,
        )
        db.commit()
    filename = f"digit-laboral-{model['code']}{'-ANULADO' if model['is_annulled'] else ''}.pdf"
    disposition = "inline" if vista else "attachment"
    return Response(
        content=payload, media_type="application/pdf",
        headers={
            "Content-Disposition": f'{disposition}; filename="{filename}"',
            "Cache-Control": "private, no-store",
        },
    )




@app.get("/app/import/historical-review", response_class=HTMLResponse)
def historical_import_review(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Resumen verificable por estudio; las filas rechazadas no sobreviven al cierre del lote."""
    source_types = (
        ("mov", "importacion_historica_mov", "Movimientos salariales MOV"),
        ("liq", "importacion_historica_liq", "Liquidaciones antiguas LIQ"),
    )
    summaries = []
    for source, entity, title in source_types:
        log = db.scalar(
            select(AuditLog).where(
                AuditLog.studio_id == user.studio_id,
                AuditLog.entity == entity,
                AuditLog.action == "importar",
            ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(1)
        )
        info = {"source": source, "title": title, "date": None, "detail": "",
                "imported": None, "already": None, "rejected": None,
                "conflicts": None, "warnings": None}
        if log:
            detail = log.detail or ""
            patterns = {
                "imported": r"·\s*(\d+) antecedentes (?:incorporados|vinculados)",
                "already": r"(\d+) (?:omitidos por existir|ya existentes)",
                "rejected": r"(\d+) (?:rechazados|no vinculados)",
                "conflicts": r"(\d+) conflictos",
                "warnings": r"(\d+) (?:advertencias|con advertencias)",
            }
            for key, pattern in patterns.items():
                match = re.search(pattern, detail, re.IGNORECASE)
                if match:
                    info[key] = int(match.group(1))
            info["date"] = log.created_at
            info["detail"] = detail
        summaries.append(info)
    return render(request, "historical_import_review.html", db, user, summaries=summaries)


# Dedicated aguinaldo receipt routes MUST precede the report-key catch-all.
from .aguinaldo_report_routes import router as aguinaldo_report_router
app.include_router(aguinaldo_report_router)


@app.get("/app/reports/{report_key}", response_class=HTMLResponse)
def report_detail_page(
    request: Request,
    report_key: str,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    q: str = "",
    status: str = "",
    year: int | None = None,
    period: str = "",
    page: int = 1,
    page_size: int = 25,
    sort: str = "",
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if report_key == "liquidacion-salario":
        target = "/app/reports/liquidaciones-salarios"
        if request.url.query:
            target += f"?{request.url.query}"
        return RedirectResponse(target, status_code=303)

    if report_key == "liquidacion-aguinaldo":
        target = "/app/reports/liquidaciones-aguinaldo"
        if request.url.query:
            target += f"?{request.url.query}"
        return RedirectResponse(target, status_code=303)

    spec, allowed_company_ids = _validate_report_scope(report_key, company_id, employee_id, user, db)
    sort = sort or ("date" if spec.variant == "admission_date" else report_sort_options(spec)[0][0])
    page_size = normalize_page_size(page_size, default=25)
    if year is not None and (year < 1900 or year > 2100):
        raise HTTPException(400, "El año debe estar entre 1900 y 2100.")
    result = fetch_report(
        db, spec, allowed_company_ids, company_id, employee_id, q, status, year, period, page, page_size, sort
    )
    companies = seed_choices(db, select(Company).where(Company.id.in_(allowed_company_ids)).order_by(Company.legal_name), Company, request=request) if allowed_company_ids else []
    employee_query = select(Employee).where(Employee.company_id.in_(allowed_company_ids)).order_by(Employee.full_name) if allowed_company_ids else select(Employee).where(False)
    if company_id is not None:
        employee_query = employee_query.where(Employee.company_id == company_id)
    employees = seed_choices(db, employee_query, Employee, request=request)
    params = _report_query_parameters(q, company_id, employee_id, status, year, period, 1, page_size, sort)
    export_base = f"/app/reports/{report_key}/export?{urlencode(params)}"
    return render(
        request, "report_detail.html", db, user,
        report=spec, companies=companies, employees=employees,
        selected_company=company_id, selected_employee=employee_id,
        filters={"q": q, "status": status, "year": year, "period": period, "sort": sort},
        sort_options=report_sort_options(spec),
        pagination=result, columns=result["columns"], rows=result["records"],
        report_totals=result.get("totals",{}), report_export_limit=_REPORT_EXPORT_LIMIT,
        export_base=export_base,
        pager=Pagination(f"/app/reports/{report_key}", result["total"], result["page"], result["page_size"], {
            "company_id": company_id, "employee_id": employee_id, "q": q, "status": status,
            "year": year, "period": period, "sort": sort,
        }),
    )


@app.get("/app/ai", response_class=HTMLResponse)
def ai_page(
    request: Request,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request) if company_ids else []
    employees = seed_choices(db, select(Employee).where(Employee.company_id.in_(company_ids)).order_by(Employee.full_name), Employee, request=request) if company_ids else []
    selected_company = db.get(Company, company_id) if company_id in company_ids else None
    selected_employee = db.get(Employee, employee_id) if employee_id else None
    if selected_employee and selected_employee.company_id not in company_ids:
        selected_employee = None
    interactions_query = select(AIInteraction).where(
        AIInteraction.studio_id == user.studio_id,
        or_(AIInteraction.company_id.is_(None), AIInteraction.company_id.in_(company_ids)),
    )
    if user.role == "empresa":
        interactions_query = interactions_query.where(AIInteraction.company_id.in_(company_ids))
    interactions = list(db.scalars(interactions_query.order_by(AIInteraction.created_at.desc()).limit(15)))
    result_id = request.query_params.get("result", "")
    latest = db.scalar(interactions_query.where(AIInteraction.id == int(result_id))) if result_id.isdigit() else None
    if result_id and not latest:
        raise HTTPException(404, "Consulta no encontrada.")
    return render(
        request,
        "ai_assistant.html",
        db,
        user,
        companies=companies,
        employees=employees,
        selected_company=selected_company,
        selected_employee=selected_employee,
        interactions=interactions,
        latest=latest,
        ai_external_available=bool(settings.openai_api_key and settings.ai_enabled),
        ai_model=settings.openai_model,
    )


@app.post("/app/ai")
def ai_assistance(
    purpose: Annotated[str, Form()] = "control",
    company_id: Annotated[int | None, Form()] = None,
    employee_id: Annotated[int | None, Form()] = None,
    instruction: Annotated[str, Form()] = "",
    external_consent: Annotated[str | None, Form()] = None,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id) if company_id else None
    employee = db.get(Employee, employee_id) if employee_id else None
    if employee and employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if company and employee and employee.company_id != company.id:
        raise HTTPException(400, "El funcionario no corresponde a la empresa seleccionada.")
    if employee and not company:
        company = employee.company
    context = build_ai_context(db, company, employee)
    result = generate_assistance(
        purpose=purpose,
        context=context,
        instruction=instruction,
        allow_external=external_consent == "on",
    )
    item = AIInteraction(
        studio_id=user.studio_id,
        company_id=company.id if company else None,
        employee_id=employee.id if employee else None,
        purpose=purpose,
        user_instruction=instruction.strip(),
        context_summary=json.dumps(context, ensure_ascii=False, default=str)[:12000],
        response_text=result.text,
        provider=result.provider,
        model_name=result.model,
        status="Completado",
        created_by=user.email,
    )
    db.add(item)
    db.flush()
    write_audit(db, user, "consultar", "asistente_ia", str(item.id), purpose)
    db.commit()
    return RedirectResponse(f"/app/ai?result={item.id}", status_code=303)


@app.get("/app/payrolls", response_class=HTMLResponse)
def payrolls_page(
    request: Request,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    q: str = "",
    status: str = "",
    period: str = "",
    sort: str = "period",
    direction: str = "asc",
    page: int = 1,
    page_size: int = 100,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar", "empresa")),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    selected_company_id, selected_employee_id = default_labor_context(
        request, db, user, company_ids, company_id, employee_id
    )
    payroll_query = select(Payroll).join(Company).where(Payroll.company_id.in_(company_ids)) if company_ids else select(Payroll).join(Company).where(False)
    if selected_company_id:
        payroll_query = payroll_query.where(Payroll.company_id == selected_company_id)
    if selected_employee_id:
        payroll_query = payroll_query.where(Payroll.lines.any(PayrollLine.employee_id == selected_employee_id))
    period = period.strip()
    if period:
        payroll_query = payroll_query.where(Payroll.period == period)
    if status.strip():
        payroll_query = payroll_query.where(Payroll.status == status.strip())
    if q.strip():
        term = f"%{q.strip()}%"
        payroll_query = payroll_query.where(or_(
            Company.legal_name.ilike(term), Company.ruc.ilike(term), Payroll.period.ilike(term),
            Payroll.notes.ilike(term), Payroll.status.ilike(term),
            Payroll.lines.any(PayrollLine.employee.has(or_(Employee.full_name.ilike(term), Employee.document_number.ilike(term)))),
        ))
    line_count = select(func.count(PayrollLine.id)).where(PayrollLine.payroll_id == Payroll.id).correlate(Payroll).scalar_subquery()
    sort_columns = {"period": Payroll.period, "company": func.lower(Company.legal_name), "employees": line_count,
                    "gross": Payroll.total_gross, "ips": Payroll.total_ips_employee, "net": Payroll.total_net, "status": Payroll.status}
    if sort not in sort_columns:
        sort = "period"
    direction = "desc" if direction == "desc" else "asc"
    filtered = payroll_query.subquery()
    summary_rows = db.execute(select(filtered.c.status, func.count(),
        func.coalesce(func.sum(filtered.c.total_gross), 0),
        func.coalesce(func.sum(filtered.c.total_ips_employee), 0),
        func.coalesce(func.sum(filtered.c.total_net), 0)).group_by(filtered.c.status)).all()
    summary = {"count": sum(row[1] for row in summary_rows),
               "gross": sum(row[2] for row in summary_rows),
               "ips": sum(row[3] for row in summary_rows),
               "net": sum(row[4] for row in summary_rows),
               "states": {row[0]: row[1] for row in summary_rows}}
    total = summary["count"]
    has_filters = bool(q.strip() or period or status.strip() or selected_employee_id or
                       (selected_company_id and user.role != "empresa"))
    pager = Pagination("/app/payrolls", total, page, page_size, {
        "company_id": selected_company_id, "employee_id": selected_employee_id, "q": q,
        "status": status, "period": period, "sort": sort, "direction": direction,
    })
    ordered = sort_columns[sort].desc() if direction == "desc" else sort_columns[sort].asc()
    payrolls = list(db.scalars(payroll_query.options(selectinload(Payroll.company)).order_by(
        ordered.nulls_last(), Payroll.id.asc()
    ).limit(pager.page_size).offset(pager.offset)))
    line_counts = dict(db.execute(select(PayrollLine.payroll_id, func.count(PayrollLine.id)).where(
        PayrollLine.payroll_id.in_([payroll.id for payroll in payrolls])
    ).group_by(PayrollLine.payroll_id)).all()) if payrolls else {}
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids), Company.status == "Activa").order_by(Company.legal_name), Company, request=request) if company_ids else []
    filter_companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request) if company_ids else []
    filter_employees = seed_choices(db, select(Employee).where(Employee.company_id.in_(company_ids)).order_by(Employee.full_name), Employee, request=request) if company_ids else []
    return render(request, "payrolls.html", db, user, payrolls=payrolls, companies=companies,
                  filter_companies=filter_companies, filter_employees=filter_employees,
                  selected_company_id=selected_company_id, selected_employee_id=selected_employee_id,
                  pager=pager, line_counts=line_counts, q=q, selected_status=status, selected_sort=sort, sort_direction=direction,
                  selected_period=period, payroll_summary=summary, has_filters=has_filters)


@app.post("/app/payrolls")
def create_payroll(
    request: Request,
    company_id: Annotated[int, Form()],
    period: Annotated[str, Form()],
    notes: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company_allowed(db, user, company_id)
    try:
        if not re.fullmatch(r"\d{4}-\d{2}", period):
            raise ValueError
        date.fromisoformat(period + "-01")
    except ValueError:
        raise HTTPException(400, "Periodo inválido")
    period_year, period_month = (int(part) for part in period.split("-"))
    period_start = date(period_year, period_month, 1)
    period_end = date(period_year, period_month, calendar.monthrange(period_year, period_month)[1])
    payroll = Payroll(company_id=company_id, period=period, notes=notes.strip(), created_by=user.email)
    db.add(payroll)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(Payroll).where(Payroll.company_id == company_id, Payroll.period == period))
        return RedirectResponse(f"/app/payrolls/{existing.id}" if existing else "/app/payrolls", status_code=303)
    from .employee_exit_routes import sync_due_employee_exits
    # Reconcile notified exits before payroll generation; the period window,
    # not the date of accounting payment, determines participation.
    sync_due_employee_exits(db)
    employees = list(db.scalars(
        select(Employee).where(
            Employee.company_id == company_id,
            Employee.status.in_(("Activo", "Desvinculado")),
            Employee.admission_date <= period_end,
            or_(Employee.termination_date.is_(None), Employee.termination_date >= period_start),
            or_(Employee.status == "Activo", Employee.termination_date <= period_end),
        ).order_by(Employee.full_name)
    ))
    # Compare persisted effective periods against the legacy payroll selection.
    # Never produce a partial payroll or a zero line for an unintegrated rehire.
    from .employment_period_service import payroll_scope, payroll_period_intersections
    from .models import EmploymentPeriod
    from collections import defaultdict
    period_groups = defaultdict(list)
    for record in db.scalars(select(EmploymentPeriod).join(Employee, Employee.id == EmploymentPeriod.employee_id).where(
        Employee.company_id == company_id
    )):
        period_groups[record.employee_id].append(record)
    selected_ids = {employee.id for employee in employees}
    selected_periods = {}
    scoped_salaries = {}
    selected_links = {}
    mixed_sources = {}
    from .salary_history import scoped_payroll_salary
    from .mixed_payroll_sources import employee_mixed_receipt_inventory
    from .mixed_payroll_draft import mixed_line_values
    from .salary_data import official_salary_period_submitted
    try:
        for employee in employees:
            links = period_groups.get(employee.id, [])
            if len(payroll_period_intersections(links,period_start,period_end))>1:
                if official_salary_period_submitted(db,company_id,period):
                    raise ValueError("El período mixto ya fue presentado; requiere conciliación oficial independiente.")
                inventory=employee_mixed_receipt_inventory(db,employee,links,period_year,period_month)
                mixed_sources[employee.id]=mixed_line_values(inventory,employee)
                continue
            link = payroll_scope(db, employee, period_start, period_end, periods=links)
            if link is not None:
                selected_periods[employee.id] = link.id
                selected_links[employee.id] = link
                scoped_salaries[employee.id] = scoped_payroll_salary(db, employee, link, period_start, period_end)
        for employee_id, periods in period_groups.items():
            if employee_id not in selected_ids and payroll_period_intersections(periods, period_start, period_end):
                raise ValueError("Existe un vínculo efectivo fuera de la selección de nómina. Revisá los períodos laborales.")
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    ips_rate = Decimal(str(get_parameter(db, "ips_employee_rate_general", 9)))
    if not ips_rate.is_finite() or not Decimal("0") <= ips_rate <= Decimal("100") or ips_rate != ips_rate.quantize(Decimal("0.01")):
        raise HTTPException(422, "El parámetro de aporte IPS obrero es inválido.")
    # Batch history once; preserve the same dated salary selection as the individual engine.
    from collections import defaultdict
    histories = defaultdict(list)
    employee_ids = [employee.id for employee in employees]
    if employee_ids:
        for change in db.scalars(select(SalaryHistory).where(SalaryHistory.employee_id.in_(employee_ids))
            .order_by(SalaryHistory.effective_from, SalaryHistory.created_at, SalaryHistory.id)):
            histories[change.employee_id].append(change)
    from .salary_data import salary_query, select_salary_versions, APPROVED
    individual = select_salary_versions(db.scalars(salary_query(company_id, period)))
    from .partial_month_salary import partial_interval, approved_partial_payroll_values
    partial_sources = {}
    try:
        for employee in employees:
            link = selected_links.get(employee.id)
            if (link and sum(p.status in {"Vigente","Cerrado"} for p in period_groups[employee.id])>1
                    and partial_interval(link,period_start,period_end)):
                item=individual.get(employee.id)
                values,detail=approved_partial_payroll_values(link,employee,period_start,period_end,item)
                partial_sources[employee.id]=(values,detail,item.id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409,f"{employee.full_name}: {exc}") from exc
    salary_review_warnings = []
    for employee in employees:
        if employee.id in mixed_sources:
            values,detail,allocations=mixed_sources[employee.id]
            line=PayrollLine(payroll_id=payroll.id,**values)
            db.add(line)
            db.flush()
            db.add(PayrollComplianceDetail(payroll_line_id=line.id,**detail))
            sources=", ".join("#"+str(row["receipt_id"]) for row in allocations)
            salary_review_warnings.append(f"{employee.full_name}: nómina mixta de recibos aprobados {sources}; no emitir otro pago ni comunicación automática.")
            continue
        if employee.id in partial_sources:
            values,detail,source_id=partial_sources[employee.id]
            line=PayrollLine(payroll_id=payroll.id,**values)
            db.add(line)
            db.flush()
            db.add(PayrollComplianceDetail(payroll_line_id=line.id,**detail))
            salary_review_warnings.append(f"{employee.full_name}: mes parcial importado del recibo aprobado #{source_id}; no emitir segundo pago.")
            continue
        from .salary_reconciliation import approved_rei_line
        try:
            rei_line = approved_rei_line(db, employee, individual.get(employee.id))
        except (ValueError, TypeError, ArithmeticError, KeyError, AttributeError) as exc:
            db.rollback()
            raise HTTPException(409, f"{employee.full_name}: {exc}") from None
        if rei_line:
            values, detail, _ = rei_line
            line = PayrollLine(payroll_id=payroll.id, **values)
            db.add(line)
            db.flush()
            if detail:
                db.add(PayrollComplianceDetail(payroll_line_id=line.id, **detail))
            salary_review_warnings.append(f"{employee.full_name}: {line.ips_basis_note}. Verificá la asistencia antes de cerrar.")
            continue
        # Use the existing pure history resolver with the batched records.
        if employee.id in scoped_salaries:
            gross, employee_warnings = scoped_salaries[employee.id]
        else:
            gross, employee_warnings = salary_for_period(db, employee, period_start, period_end, history=histories[employee.id])
        salary_review_warnings.extend(employee_warnings)
        if employee.id in individual and individual[employee.id].status in APPROVED:
            salary_review_warnings.append(f"{employee.full_name}: existe liquidación individual aprobada #{individual[employee.id].id}; comparar antes de cerrar.")
        ips = round_gs(Decimal(gross) * ips_rate / Decimal("100")) if employee.ips_contributor else 0
        db.add(PayrollLine(
            payroll_id=payroll.id, employee_id=employee.id, base_salary=gross, gross=gross,
            ips_employee=ips, total_discounts=ips, net=gross - ips,
            ips_base=gross if employee.ips_contributor else 0,
            ips_rate=ips_rate if employee.ips_contributor else 0,
        ))
    if salary_review_warnings:
        review_block = (
            "REVISIÓN MANUAL DE SALARIOS: revisá los casos indicados antes de cerrar la nómina.\n- "
            + "\n- ".join(salary_review_warnings)
        )
        payroll.notes = "\n\n".join(
            value for value in (payroll.notes.strip(), review_block) if value
        )
    db.flush()
    recalculate_payroll(db, payroll)
    payroll_lines = list(db.scalars(select(PayrollLine).where(PayrollLine.payroll_id == payroll.id)))
    from .payroll_automatic_adjustments import sync_line
    for line in payroll_lines:
        if line.employee_id in mixed_sources or line.employee_id in partial_sources:
            continue
        try:
            sync_line(db,payroll,line)
        except (ValueError,TypeError):
            pass  # Review shows the specific conflict; do not replace manual amounts.
    db.flush()
    recalculate_payroll(db,payroll)
    from .approved_salary_import import salary_export_employee_eligible
    for line in payroll_lines:
        # Mixed receipts and non-IPS workers remain internal accounting only.
        if line.employee_id in mixed_sources:
            continue
        period_payload = {"employment_period_id": selected_periods[line.employee_id]} if line.employee_id in selected_periods else {}
        if salary_export_employee_eligible(line.employee, "REOP"):
            ensure_compliance_event(
                db, company_id=company_id, employee_id=line.employee_id, branch_id=line.employee.branch_id, authority="REOP", event_type="Liquidación salarial",
                event_date=period_end, due_date=None,
                payload={"payroll_id": payroll.id, "period": period, "gross": line.gross, "net": line.net, **period_payload},
                created_by=user.email, source_key=f"payroll:{payroll.id}:employee:{line.employee_id}:reop",
            )
        if salary_export_employee_eligible(line.employee, "REI"):
            ensure_compliance_event(
                db, company_id=company_id, employee_id=line.employee_id, branch_id=line.employee.branch_id, authority="REI", event_type="Declaración salarial",
                event_date=period_end, due_date=None,
                payload={"payroll_id": payroll.id, "period": period, "gross": line.gross, **period_payload},
                created_by=user.email, source_key=f"payroll:{payroll.id}:employee:{line.employee_id}:rei",
            )
    write_audit(db, user, "crear", "liquidacion_mensual", str(payroll.id), f"{company_id} / {period}")
    db.commit()
    return RedirectResponse(f"/app/payrolls/{payroll.id}", status_code=303)


@app.post("/app/payrolls/{payroll_id}/delete")
def delete_payroll_draft(
    payroll_id: int,
    reason: Annotated[str, Form()],
    confirmed: Annotated[str, Form()] = "",
    unpublished: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Discard an erroneous unpublished payroll with an audit snapshot."""
    from .models import EmploymentPayrollReconciliation
    from .salary_data import official_salary_period_submitted, object_json
    payroll = db.scalar(select(Payroll).where(Payroll.id == payroll_id).with_for_update())
    if not payroll or payroll.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Nómina no encontrada.")
    def blocked(code):
        db.rollback()
        return RedirectResponse(f"/app/payrolls?delete_error={code}", status_code=303)
    reason = clean_text(reason or "", max_length=500).strip()
    if confirmed != "si" or len(reason) < 8:
        return blocked("confirmation")
    if payroll.status not in {"Borrador", "En revisión", "Cerrada"} or (payroll.status == "Cerrada") != bool(payroll.closed_at):
        return blocked("state")
    if payroll.status != "Borrador" and unpublished != "si":
        return blocked("unpublished")
    if official_salary_period_submitted(db, payroll.company_id, payroll.period):
        return blocked("external")
    # A prepared or validated salary batch may already exist outside Digit.
    # Conservatively protect the period until the batch is resolved.
    if db.scalar(select(IntegrationBatch.id).where(
        IntegrationBatch.company_id == payroll.company_id,
        IntegrationBatch.period == payroll.period,
        IntegrationBatch.authority.in_(("REOP", "REI")),
        IntegrationBatch.batch_type.in_(("Importación de salarios", "Liquidación salarial individual")),
        or_(IntegrationBatch.status.notin_(("Anulado", "Cancelado")),
            IntegrationBatch.external_reference != "",
            IntegrationBatch.receipt_storage_key != "",
            IntegrationBatch.receipt_bytes.is_not(None),
            IntegrationBatch.submitted_at.is_not(None)),
    ).limit(1)) is not None:
        return blocked("external")
    # Identify automatic events by exact payroll provenance, not by worker/month.
    candidates = list(db.scalars(select(ComplianceEvent).where(
        ComplianceEvent.company_id == payroll.company_id,
        or_(ComplianceEvent.source_key.startswith(f"payroll:{payroll.id}:"),
            ComplianceEvent.event_type.in_(("Liquidación salarial", "Declaración salarial"))),
    ).with_for_update()))
    events = [event for event in candidates if
        (event.source_key or "").startswith(f"payroll:{payroll.id}:")
        or (object_json(event.payload_json).get("generated_automatically") is True
            and str(object_json(event.payload_json).get("payroll_id")) == str(payroll.id))]
    if any(event.status != "Borrador" or event.batch_id is not None
           or event.external_reference or event.receipt_storage_key or event.submitted_at
           or event.approved_by for event in events):
        return blocked("external")
    line_ids = select(PayrollLine.id).where(PayrollLine.payroll_id == payroll.id)
    if db.scalar(select(EmploymentPayrollReconciliation.id).where(
        EmploymentPayrollReconciliation.payroll_line_id.in_(line_ids)).limit(1)) is not None:
        return blocked("reconciliation")
    details = list(db.scalars(select(PayrollComplianceDetail).where(
        PayrollComplianceDetail.payroll_line_id.in_(line_ids))))
    lines = list(payroll.lines)
    snapshot = (f"Empresa={payroll.company_id}; período={payroll.period}; funcionarios={len(lines)}; "
                f"bruto={payroll.total_gross}; IPS={payroll.total_ips_employee}; "
                f"descuentos={payroll.total_discounts}; neto={payroll.total_net}; "
                f"comunicaciones borrador retiradas={len(events)}; motivo={reason}")
    if payroll.status != "Borrador":
        # Preserve the original internal payroll and all supplements in the tenant audit trail.
        def record_snapshot(record):
            return {column.key: getattr(record, column.key) for column in record.__table__.columns}
        write_audit(db, user, "respaldo_eliminacion", "liquidacion_mensual", str(payroll.id),
            json.dumps({"payroll": record_snapshot(payroll), "lines": [record_snapshot(line) for line in lines],
                        "details": [record_snapshot(detail) for detail in details],
                        "events": [record_snapshot(event) for event in events], "reason": reason,
                        "unpublished_confirmed": True}, ensure_ascii=False, default=str))
    for event in events:
        db.delete(event)
    for detail in details:
        db.delete(detail)
    db.flush()
    write_audit(db, user, "eliminar", "liquidacion_mensual", str(payroll.id), snapshot)
    db.delete(payroll)  # ORM cascade removes only its own payroll lines.
    db.commit()
    return RedirectResponse("/app/payrolls?payroll_deleted=1", status_code=303)


def can_complete_closed_payroll_attendance(db, payroll, user):
    """Only add previously absent details, before any official salary file exists."""
    if payroll.status != "Cerrada" or not payroll.closed_at or user.role not in {"administrador", "contador"}:
        return False
    from .salary_data import official_salary_period_submitted
    if official_salary_period_submitted(db, payroll.company_id, payroll.period):
        return False
    return db.scalar(select(IntegrationBatch.id).where(
        IntegrationBatch.company_id == payroll.company_id,
        IntegrationBatch.period == payroll.period,
        IntegrationBatch.authority.in_(("REOP", "REI")),
        IntegrationBatch.batch_type.in_(("Importación de salarios", "Liquidación salarial individual")),
        or_(IntegrationBatch.status.notin_(("Anulado", "Cancelado")),
            IntegrationBatch.external_reference != "", IntegrationBatch.receipt_storage_key != "",
            IntegrationBatch.receipt_bytes.is_not(None), IntegrationBatch.submitted_at.is_not(None)),
    ).limit(1)) is None


@app.post("/app/payrolls/{payroll_id}/sync-novelties")
def sync_payroll_novelties(payroll_id: int,
        user: User = Depends(require_roles("administrador","contador","auxiliar")), db: Session = Depends(get_db)):
    payroll=db.scalar(select(Payroll).where(Payroll.id==payroll_id).with_for_update())
    if not payroll or payroll.company_id not in company_ids_for_user(db,user):
        raise HTTPException(404)
    if payroll.status=="Cerrada":
        return {"changed":0,"issues":[]}
    from .payroll_automatic_adjustments import sync_line
    from .mixed_payroll_draft import is_mixed_line
    changed=0
    issues=[]
    for line in db.scalars(select(PayrollLine).where(PayrollLine.payroll_id==payroll.id).order_by(PayrollLine.employee_id)):
        if is_mixed_line(line):
            continue
        try:
            if sync_line(db,payroll,line):
                changed+=1
                write_audit(db,user,"conciliar_novedades","linea_liquidacion",str(line.id),line.other_discount_note)
        except (ValueError,TypeError) as exc:
            issues.append(str(exc))
    db.flush()
    recalculate_payroll(db,payroll)
    db.commit()
    return {"changed":changed,"issues":issues}


@app.get("/app/payrolls/{payroll_id}", response_class=HTMLResponse)
def payroll_detail(request: Request, payroll_id: int, user: User = Depends(require_roles("administrador", "contador", "auxiliar", "empresa")), db: Session = Depends(get_db)):
    payroll = db.get(Payroll, payroll_id)
    if not payroll or payroll.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    lines = list(db.scalars(select(PayrollLine).where(PayrollLine.payroll_id == payroll.id)
        .options(selectinload(PayrollLine.employee)).order_by(PayrollLine.id)))
    details = {item.payroll_line_id: item for item in db.scalars(select(PayrollComplianceDetail).where(PayrollComplianceDetail.payroll_line_id.in_([line.id for line in lines])))}
    from .payroll_review import review_payroll
    review = review_payroll(db, payroll, lines, details)
    from .payroll_calendar import proposals_for_payroll, proposal_digest, normalize_schedule_choice, calendar_reference_fields
    schedule_choice = normalize_schedule_choice(request.query_params.get("schedule_choice", "legajo"))
    calendar_reasons = {}
    supplement_allowed = can_complete_closed_payroll_attendance(db, payroll, user)
    proposals = proposals_for_payroll(db, payroll, lines, details, review, reasons=calendar_reasons, schedule_choice=schedule_choice, allow_closed=supplement_allowed)
    references = calendar_reference_fields(db, payroll, lines, details, review, proposals, schedule_choice=schedule_choice, allow_closed=supplement_allowed)
    calendar_period_complete = False
    if proposals or references:
        month_first = date.fromisoformat(payroll.period + "-01")
        month_last = date(month_first.year, month_first.month, calendar.monthrange(month_first.year, month_first.month)[1])
        calendar_period_complete = current_paraguay_date() >= month_last
    return render(request, "payroll_detail.html", db, user, payroll=payroll, lines=lines, detail_by_line=details, payroll_review=review, ips_rate=get_parameter(db, "ips_employee_rate_general", 9),
                  calendar_proposals=proposals, calendar_references=references, calendar_reference_digest=proposal_digest(references), calendar_supplement_allowed=supplement_allowed and bool(proposals or references), calendar_reasons=calendar_reasons, schedule_choice=schedule_choice, calendar_digest=proposal_digest(proposals), calendar_can_confirm=bool(proposals) and calendar_period_complete, calendar_period_complete=calendar_period_complete)


@app.post("/app/payrolls/{payroll_id}/confirm-calendar")
def confirm_payroll_calendar(
    payroll_id: int,
    calendar_digest: Annotated[str, Form()],
    payment_method: Annotated[str, Form()],
    confirmed: Annotated[str, Form()] = "",
    schedule_choice: Annotated[str, Form()] = "legajo",
    closed_supplement: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    from .payroll_calendar import proposals_for_payroll, proposal_digest
    from .payroll_review import review_payroll
    from .official_salary_import import reop_payment_code, REOP_PAYMENT_LABELS
    payroll = db.scalar(select(Payroll).where(Payroll.id == payroll_id).with_for_update())
    if not payroll or payroll.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    supplement_allowed = can_complete_closed_payroll_attendance(db, payroll, user)
    if payroll.status == "Cerrada" and (not supplement_allowed or closed_supplement != "si"):
        raise HTTPException(409, "Nómina cerrada: solo se admite completar datos ausentes antes de generar o presentar un archivo oficial.")
    method = reop_payment_code(payment_method)
    if confirmed != "si" or not method:
        raise HTTPException(422, "Confirmá asistencia real y medio de pago de los funcionarios propuestos.")
    lines = list(db.scalars(select(PayrollLine).where(PayrollLine.payroll_id == payroll.id)
        .options(selectinload(PayrollLine.employee)).order_by(PayrollLine.id)))
    details = {item.payroll_line_id: item for item in db.scalars(select(PayrollComplianceDetail).where(
        PayrollComplianceDetail.payroll_line_id.in_([line.id for line in lines])))}
    review = review_payroll(db, payroll, lines, details)
    proposals = proposals_for_payroll(db, payroll, lines, details, review, schedule_choice=schedule_choice, allow_closed=supplement_allowed)
    if not proposals or proposal_digest(proposals) != calendar_digest:
        raise HTTPException(409, "La propuesta cambió. Volvé a abrir la nómina antes de confirmar.")
    if current_paraguay_date() < date.fromisoformat(next(iter(proposals.values()))["end"]):
        raise HTTPException(409, "El mes todavía no terminó; la asistencia prevista no puede confirmarse como efectiva.")
    employer_rate = Decimal(str(get_parameter(db, "ips_employer_rate_general", 16.5)))
    if not employer_rate.is_finite() or not 0 <= employer_rate <= 100:
        raise HTTPException(422, "Tasa patronal IPS inválida.")
    for line in lines:
        p = proposals.get(line.id)
        if p is None:
            continue
        if line.employee.ips_contributor and line.ips_base is None:
            raise HTTPException(409, "Falta base IPS guardada; revisá los importes antes de confirmar.")
        db.add(PayrollComplianceDetail(payroll_line_id=line.id,
            period_start=date.fromisoformat(p["start"]), period_end=date.fromisoformat(p["end"]),
            days_worked=p["days"], days_paid=p["paid"], hours_worked=p["hours"],
            payment_method=REOP_PAYMENT_LABELS[method],
            employer_ips=round_gs(Decimal(line.ips_base or 0) * employer_rate / Decimal(100)) if line.employee.ips_contributor else 0))
        write_audit(db, user, "completar_asistencia_cerrada" if supplement_allowed else "confirmar_calendario", "linea_liquidacion", str(line.id),
                    f"Asistencia y remuneración confirmadas: {p['days']} jornadas, {p['hours']} horas, {p['paid']} días pagados; medio {REOP_PAYMENT_LABELS[method]}; {p['schedule_source']}.")
    db.commit()
    return RedirectResponse(f"/app/payrolls/{payroll_id}?calendar_saved={len(proposals)}", status_code=303)


@app.post("/app/payrolls/{payroll_id}/confirm-calendar-references")
def confirm_payroll_calendar_references(
    payroll_id: int,
    reference_digest: Annotated[str, Form()],
    payment_method: Annotated[str, Form()],
    reference_ids: Annotated[list[int], Form()],
    reference_days: Annotated[list[str], Form()],
    reference_hours: Annotated[list[str], Form()],
    reference_paid: Annotated[list[str], Form()],
    selected_ids: Annotated[list[int], Form()] = [],
    confirmed: Annotated[str, Form()] = "",
    schedule_choice: Annotated[str, Form()] = "legajo",
    closed_supplement: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    from .payroll_calendar import proposals_for_payroll, proposal_digest, calendar_reference_fields, monthly_profile_candidate
    from .payroll_review import review_payroll
    from .official_salary_import import reop_payment_code, REOP_PAYMENT_LABELS
    payroll = db.scalar(select(Payroll).where(Payroll.id == payroll_id).with_for_update())
    if not payroll or payroll.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    supplement_allowed = can_complete_closed_payroll_attendance(db, payroll, user)
    if payroll.status == "Cerrada" and (not supplement_allowed or closed_supplement != "si"):
        raise HTTPException(409, "Nómina cerrada: solo se admite completar datos ausentes antes de generar o presentar un archivo oficial.")
    method = reop_payment_code(payment_method)
    if confirmed != "si" or not method or not selected_ids:
        raise HTTPException(422, "Seleccioná funcionarios y confirmá sus datos reales y medio de pago.")
    first = date.fromisoformat(payroll.period + "-01")
    last = date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])
    if current_paraguay_date() < last:
        raise HTTPException(409, "El período todavía no terminó.")
    lines = list(db.scalars(select(PayrollLine).where(PayrollLine.payroll_id == payroll.id)
        .options(selectinload(PayrollLine.employee)).order_by(PayrollLine.id)))
    details = {d.payroll_line_id: d for d in db.scalars(select(PayrollComplianceDetail).where(
        PayrollComplianceDetail.payroll_line_id.in_([line.id for line in lines])))}
    review = review_payroll(db, payroll, lines, details)
    proposals = proposals_for_payroll(db, payroll, lines, details, review, schedule_choice=schedule_choice, allow_closed=supplement_allowed)
    refs = calendar_reference_fields(db, payroll, lines, details, review, proposals, schedule_choice=schedule_choice, allow_closed=supplement_allowed)
    if (not refs or proposal_digest(refs) != reference_digest or len(set(reference_ids)) != len(reference_ids)
            or set(reference_ids) != set(refs) or len(set(selected_ids)) != len(selected_ids)
            or not set(selected_ids) <= set(refs)
            or not len(reference_ids) == len(reference_days) == len(reference_hours) == len(reference_paid)):
        raise HTTPException(409, "La propuesta cambió o está incompleta. Volvé a abrir la nómina.")
    by_id = {line.id: line for line in lines}
    fields = dict(zip(reference_ids, zip(reference_days, reference_hours, reference_paid)))
    profiles = {p.employee_id: p for p in db.scalars(select(EmployeeComplianceProfile).where(
        EmployeeComplianceProfile.employee_id.in_([by_id[i].employee_id for i in selected_ids])))}
    employer_rate = Decimal(str(get_parameter(db, "ips_employer_rate_general", 16.5)))
    if not employer_rate.is_finite() or not 0 <= employer_rate <= 100:
        raise HTTPException(422, "Tasa patronal IPS inválida.")
    validated = []
    for line_id in selected_ids:
        line = by_id[line_id]
        ref = refs[line_id]
        start, end = date.fromisoformat(ref["start"]), date.fromisoformat(ref["end"])
        days_raw, hours_raw, paid_raw = fields[line_id]
        try:
            days = int(days_raw)
            hours = Decimal(hours_raw)
            paid = int(paid_raw) if paid_raw.strip() else None
            if not 0 <= days <= (end-start).days+1 or not hours.is_finite() or not 0 <= hours <= min(744, days*24) or hours != hours.quantize(Decimal("0.01")):
                raise ValueError
            if paid is not None and (not 0 <= paid <= 30 or start != first or end != last
                    or not monthly_profile_candidate(line.employee, profiles.get(line.employee_id))):
                raise ValueError
        except (ValueError, TypeError, ArithmeticError):
            raise HTTPException(422, f"Revisá jornadas, horas y días remunerados del legajo {line.employee_id}.") from None
        if line.employee.ips_contributor and line.ips_base is None:
            raise HTTPException(409, "Falta base IPS guardada; revisá los importes antes de confirmar.")
        validated.append((line, start, end, days, hours, paid))
    for line, start, end, days, hours, paid in validated:
        db.add(PayrollComplianceDetail(payroll_line_id=line.id, period_start=start, period_end=end,
            days_worked=days, days_paid=paid, hours_worked=hours, payment_method=REOP_PAYMENT_LABELS[method],
            employer_ips=round_gs(Decimal(line.ips_base or 0) * employer_rate / Decimal(100)) if line.employee.ips_contributor else 0))
        write_audit(db, user, "completar_asistencia_cerrada" if supplement_allowed else "confirmar_asistencia_colectiva", "linea_liquidacion", str(line.id),
            f"Datos reales confirmados en tabla colectiva: {start} a {end}; {days} jornadas; {hours} horas; días pagados {paid}; medio {REOP_PAYMENT_LABELS[method]}.")
    db.commit()
    return RedirectResponse(f"/app/payrolls/{payroll_id}?calendar_saved={len(validated)}", status_code=303)


@app.post("/app/payrolls/{payroll_id}/lines/{line_id}")
def update_payroll_line(
    payroll_id: int,
    line_id: int,
    base_salary: Annotated[int, Form()],
    overtime: Annotated[int, Form()] = 0,
    commissions: Annotated[int, Form()] = 0,
    bonuses: Annotated[int, Form()] = 0,
    other_income: Annotated[int, Form()] = 0,
    absences_discount: Annotated[int, Form()] = 0,
    advances: Annotated[int, Form()] = 0,
    other_discount: Annotated[int, Form()] = 0,
    ips_base: Annotated[str, Form()] = "",
    ips_rate: Annotated[str, Form()] = "",
    ips_basis_note: Annotated[str, Form()] = "",
    other_discount_note: Annotated[str, Form()] = "",
    days_worked: Annotated[str, Form()] = "",
    days_paid: Annotated[str | None, Form()] = None,
    pieces_or_tasks: Annotated[str | None, Form()] = None,
    calendar_line_confirmed: Annotated[str, Form()] = "",
    hours_worked: Annotated[str, Form()] = "",
    payment_method: Annotated[str, Form()] = "",
    period_start: Annotated[str, Form()] = "",
    period_end: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    payroll = db.scalar(select(Payroll).where(Payroll.id == payroll_id).with_for_update())
    line = db.get(PayrollLine, line_id)
    if not payroll or not line or line.payroll_id != payroll.id or payroll.company_id not in company_ids_for_user(db, user) or line.employee.company_id != payroll.company_id:
        raise HTTPException(404)
    if payroll.status == "Cerrada":
        raise HTTPException(409, "La liquidación está cerrada.")
    from .mixed_payroll_draft import is_mixed_line
    if is_mixed_line(line):
        raise HTTPException(409, "La línea mixta procede de recibos aprobados; no se edita manualmente.")

    from .payroll_automatic_adjustments import marker, sync_line
    managed = marker(line)
    from .salary_reconciliation import RECEIPT_NOTE
    if (line.ips_basis_note or "").startswith(RECEIPT_NOTE):
        ips_basis_note = line.ips_basis_note
    if managed:
        if (other_discount,advances,absences_discount)!=managed[1:]:
            raise HTTPException(409,"Los descuentos se calculan desde sus movimientos de origen.")
        other_discount_note = line.other_discount_note
    earning_values = {
        "base_salary": base_salary,
        "overtime": overtime,
        "commissions": commissions,
        "bonuses": bonuses,
        "other_income": other_income,
        "absences_discount": absences_discount,
        "advances": advances,
        "other_discount": other_discount,
    }
    if any(not isinstance(value, int) or value < 0 or value > 2147483647 for value in earning_values.values()):
        raise HTTPException(422, "Los haberes y descuentos deben ser enteros no negativos dentro del límite admitido.")
    pieces_value = None
    if pieces_or_tasks is not None:
        try:
            pieces_value = int(pieces_or_tasks.strip() or "0")
            if not 0 <= pieces_value <= 100_000_000:
                raise ValueError
        except ValueError:
            raise HTTPException(422, "Cantidad de piezas o tareas inválida (0 a 100.000.000).") from None
    days_value = None
    month_start = date.fromisoformat(payroll.period + "-01")
    month_end = date(month_start.year, month_start.month, calendar.monthrange(month_start.year, month_start.month)[1])
    if str(days_worked).strip():
        try:
            days_value = int(str(days_worked).strip())
        except ValueError as exc:
            raise HTTPException(422, "Las jornadas trabajadas deben ser un entero entre 0 y 31.") from exc
        year, month = map(int, payroll.period.split("-"))
        calendar_days = calendar.monthrange(year, month)[1]
        if not 0 <= days_value <= calendar_days:
            raise HTTPException(422, f"Las jornadas trabajadas deben estar entre 0 y {calendar_days} para el mes liquidado.")

    paid_value = None
    if days_paid is not None and days_paid.strip():
        try:
            paid_value = int(days_paid)
            if not 0 <= paid_value <= 30:
                raise ValueError
        except ValueError:
            raise HTTPException(422, "Los días remunerados deben estar entre 0 y 30.") from None
        from .payroll_calendar import monthly_salary_type, monthly_profile_candidate
        profile = db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id == line.employee_id))
        if not monthly_profile_candidate(line.employee, profile):
            raise HTTPException(422, "Los días remunerados independientes corresponden a mensualeros.")
        if not monthly_salary_type(profile.salary_type if profile else line.employee.payment_frequency) and calendar_line_confirmed != "si":
            existing_paid = db.scalar(select(PayrollComplianceDetail.days_paid).where(PayrollComplianceDetail.payroll_line_id == line.id))
            if existing_paid != paid_value:
                raise HTTPException(422, "Confirmá la modalidad mensual y la asistencia real antes de guardar.")
    hours_value = None
    if str(hours_worked).strip():
        try:
            hours_value = Decimal(str(hours_worked).strip())
            if not hours_value.is_finite() or not Decimal("0") <= hours_value <= Decimal("744") or hours_value != hours_value.quantize(Decimal("0.01")):
                raise ValueError
        except (ValueError, ArithmeticError):
            raise HTTPException(422, "Indicá horas ordinarias válidas, con hasta dos decimales.") from None
    start_value = end_value = None
    if period_start or period_end:
        try:
            start_value, end_value = date.fromisoformat(period_start), date.fromisoformat(period_end)
        except ValueError:
            raise HTTPException(422, "Completá ambas fechas del período trabajado.") from None
        if not (month_start <= start_value <= end_value <= month_end):
            raise HTTPException(422, "Las fechas deben pertenecer al mes de la nómina.")
        if start_value < line.employee.admission_date or (line.employee.termination_date and end_value > line.employee.termination_date):
            raise HTTPException(422, "Las fechas indicadas están fuera del vínculo laboral registrado.")
    gross = base_salary + overtime + commissions + bonuses + other_income
    if gross > 2_147_483_647:
        raise HTTPException(
            422, "Los haberes del trabajador superan el límite monetario de una línea salarial. Revisá los conceptos.",
        )
    employee_is_ips = bool(line.employee.ips_contributor)
    try:
        rate = Decimal(str(ips_rate).strip()) if str(ips_rate).strip() else (
            Decimal(str(line.ips_rate)) if line.ips_rate is not None
            else Decimal(str(get_parameter(db, "ips_employee_rate_general", 9)))
        )
    except (ValueError, TypeError, ArithmeticError) as exc:
        raise HTTPException(422, "La tasa IPS ingresada no es válida.") from exc
    if not rate.is_finite() or rate < 0 or rate > 100 or rate != rate.quantize(Decimal("0.01")):
        raise HTTPException(422, "La tasa IPS debe estar entre 0 y 100 y tener como máximo dos decimales.")

    if employee_is_ips:
        if str(ips_base).strip():
            try:
                base = Decimal(str(ips_base).strip())
            except (ValueError, TypeError, ArithmeticError) as exc:
                raise HTTPException(422, "La base IPS debe ser un importe entero válido.") from exc
            if not base.is_finite() or base < 0 or base > Decimal("2147483647") or base != base.to_integral_value():
                raise HTTPException(422, "La base IPS debe ser un entero entre 0 y 2.147.483.647.")
            submitted_base = int(base)
            # If the field still carries the old gross, it was not changed.
            if line.ips_base == line.gross and submitted_base == line.ips_base and not ((ips_basis_note or "").strip() or line.ips_basis_note):
                ips_base_value = gross
            else:
                ips_base_value = submitted_base
        elif line.ips_base is None or line.ips_base == line.gross:
            ips_base_value = gross
        else:
            ips_base_value = line.ips_base
        basis_note = (ips_basis_note or "").strip()[:300] or line.ips_basis_note or ""
        if ips_base_value != gross and not basis_note:
            raise HTTPException(422, "Indicá el criterio de la base IPS cuando difiere de los haberes.")
        ips_rate_value = rate
        ips_employee_value = round_gs(Decimal(ips_base_value) * ips_rate_value / Decimal("100"))
    else:
        ips_base_value = 0
        ips_rate_value = Decimal("0")
        ips_employee_value = 0
        basis_note = (ips_basis_note or "").strip()[:300] or "Sin aporte IPS: el funcionario no figura como aportante."

    total_discounts = ips_employee_value + absences_discount + advances + other_discount
    if total_discounts > 2_147_483_647:
        raise HTTPException(422, "Los descuentos del trabajador exceden el límite permitido.")
    if total_discounts > gross:
        raise HTTPException(422, "Los descuentos superan los haberes brutos; corregí los importes antes de guardar.")
    net = gross - total_discounts
    discount_note = (other_discount_note or "").strip()[:300]
    if other_discount and not discount_note:
        discount_note = line.other_discount_note or ""
    if other_discount and not discount_note:
        raise HTTPException(422, "Indicá el respaldo de otros descuentos antes de guardar.")

    for attr, value in earning_values.items():
        setattr(line, attr, value)
    line.gross = gross
    line.ips_base = ips_base_value
    line.ips_rate = ips_rate_value
    line.ips_basis_note = basis_note
    line.ips_employee = ips_employee_value
    line.other_discount_note = discount_note
    line.total_discounts = total_discounts
    line.net = net

    detail = db.scalar(select(PayrollComplianceDetail).where(PayrollComplianceDetail.payroll_line_id == line.id))
    if detail is None and calendar_line_confirmed == "si":
        if current_paraguay_date() < month_end or days_value is None or hours_value is None or not start_value or not payment_method.strip():
            raise HTTPException(422, "Confirmá asistencia real, fechas y pago del mes finalizado.")
        from .official_salary_import import reop_payment_code
        if not reop_payment_code(payment_method):
            raise HTTPException(422, "Seleccioná un medio de pago válido.")
    if detail is None and (days_value is not None or hours_value is not None or paid_value is not None or payment_method.strip() or start_value):
        if days_value is None:
            raise HTTPException(422, "Informá las jornadas efectivas antes de completar los datos del recibo.")
        detail = PayrollComplianceDetail(payroll_line_id=line.id, days_worked=days_value, hours_worked=0, payment_method="")
        db.add(detail)
    if detail is None and pieces_value not in (None, 0):
        raise HTTPException(422, "Completá los datos efectivos del recibo antes de guardar piezas o tareas.")
    if detail is not None:
        if pieces_value is not None:
            detail.pieces_or_tasks = pieces_value
        effective_days = days_value if days_value is not None else detail.days_worked
        effective_hours = hours_value if hours_value is not None else Decimal(str(detail.hours_worked or 0))
        effective_start = start_value or detail.period_start or month_start
        effective_end = end_value or detail.period_end or month_end
        if not 0 <= effective_days <= (effective_end - effective_start).days + 1:
            raise HTTPException(422, "Las jornadas exceden las fechas efectivas declaradas.")
        if effective_hours > Decimal(effective_days) * 24:
            raise HTTPException(422, "Las horas ordinarias no son compatibles con las jornadas declaradas.")
        if days_paid is not None:
            if paid_value is not None and (effective_start != month_start or effective_end != month_end or line.employee.admission_date > month_start or (line.employee.termination_date and line.employee.termination_date < month_end)):
                if (detail.days_paid != paid_value or detail.period_start != effective_start or detail.period_end != effective_end):
                    raise HTTPException(422, "Para meses parciales utilizá el recibo individual aprobado con respaldo de días.")
            if paid_value is not None and (not start_value and not (detail.period_start and detail.period_end)):
                raise HTTPException(422, "Confirmá las fechas completas antes de guardar los días remunerados.")
            detail.days_paid = paid_value
        if days_value is not None:
            detail.days_worked = days_value
        if hours_value is not None:
            detail.hours_worked = hours_value
        if payment_method.strip():
            detail.payment_method = payment_method.strip()[:60]
        if start_value:
            detail.period_start, detail.period_end = start_value, end_value
    employer_rate = Decimal(str(get_parameter(db, "ips_employer_rate_general", 16.5)))
    if not employer_rate.is_finite() or employer_rate < 0 or employer_rate > 100:
        raise HTTPException(422, "El parámetro de aporte patronal IPS es inválido.")
    from .salary_reconciliation import approved_rei_line
    if (line.ips_basis_note or "").startswith(RECEIPT_NOTE):
        from .salary_data import approved_salary
        try:
            source = approved_rei_line(db, line.employee, approved_salary(db, payroll.company_id, line.employee_id, payroll.period))
            if not source or any(getattr(line, key) != value for key, value in source[0].items()):
                raise ValueError("Los importes o tasas difieren del recibo REI aprobado.")
            employer_rate = source[2]
        except (ValueError, TypeError, ArithmeticError, KeyError, AttributeError) as exc:
            raise HTTPException(409, str(exc)) from None
    # Both sides of the IPS contribution must use the persisted imponible
    # base. Gross earnings can include concepts outside that base.
    if detail is not None:
        detail.employer_ips = round_gs(
            Decimal(ips_base_value) * employer_rate / Decimal("100")
        ) if employee_is_ips else 0

    linked_receipt = (line.ips_basis_note or "").startswith(RECEIPT_NOTE)
    if linked_receipt:
        db.flush()
    try:
        sync_line(db,payroll,line)
    except (ValueError,TypeError) as exc:
        if managed or linked_receipt:
            raise HTTPException(409,str(exc)) from None
    if detail is not None and line.ips_base is not None:
        detail.employer_ips=round_gs(Decimal(line.ips_base)*employer_rate/100) if employee_is_ips else 0
    db.flush()
    recalculate_payroll(db, payroll)
    write_audit(db, user, "editar", "linea_liquidacion", str(line.id), line.employee.full_name + (" · Modalidad y asistencia confirmadas" if calendar_line_confirmed == "si" else ""))
    db.commit()
    return RedirectResponse(f"/app/payrolls/{payroll_id}", status_code=303)


@app.post("/app/payrolls/{payroll_id}/status")
def payroll_status(
    payroll_id: int,
    status_value: Annotated[str, Form(alias="status")],
    next_step: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    payroll = db.scalar(select(Payroll).where(Payroll.id == payroll_id).with_for_update())
    if not payroll or payroll.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if status_value not in {"Borrador", "En revisión", "Cerrada"}:
        raise HTTPException(422, "Estado de nómina inválido.")
    # El cierre fija los importes de la liquidación. No se puede reabrir cambiando
    # un selector de estado; cualquier ajuste debe seguir un procedimiento explícito.
    if payroll.status == "Cerrada":
        if status_value == "Cerrada":
            return RedirectResponse(f"/app/payrolls/{payroll_id}", status_code=303)
        raise HTTPException(409, "La nómina está cerrada y no puede reabrirse desde este flujo.")
    if status_value == "Cerrada":
        from .calculator_routes import payroll_result
        lines = list(db.scalars(select(PayrollLine).where(PayrollLine.payroll_id == payroll.id)))
        if not lines:
            raise HTTPException(409, "La nómina no contiene funcionarios.")
        from .payroll_review import review_payroll
        details = {item.payroll_line_id: item for item in db.scalars(select(PayrollComplianceDetail).where(
            PayrollComplianceDetail.payroll_line_id.in_([line.id for line in lines])))}
        from .payroll_automatic_adjustments import sync_line
        from .mixed_payroll_draft import is_mixed_line
        for line in sorted(lines,key=lambda x:x.employee_id):
            if not is_mixed_line(line):
                try:
                    if sync_line(db,payroll,line):
                        raise HTTPException(409,"Se detectaron novedades nuevas. Actualizá la nómina para revisar el nuevo saldo antes de cerrar.")
                except (ValueError,TypeError) as exc:
                    raise HTTPException(409,str(exc)) from None
            payroll_result(payroll, line, details.get(line.id))
        review = review_payroll(db, payroll, lines, details)
        if review["conflicts"]:
            raise HTTPException(409, "Existen discrepancias de importes, vínculos o asistencia. Revisá las líneas marcadas antes de cerrar la nómina.")
        from .models import EmploymentPayrollReconciliation
        from .payroll_period_reconciliation import payroll_snapshot,eligible_intervals,validate_saved_allocation
        for line in lines:
            allocations=review.get("mixed_allocations",{}).get(line.id)
            if allocations:
                snapshot=payroll_snapshot(line,payroll)
                try:
                    validate_saved_allocation(snapshot,allocations,eligible_intervals(db,line.employee,payroll.period))
                except ValueError as exc:
                    raise HTTPException(409,str(exc)) from exc
                if db.scalar(select(EmploymentPayrollReconciliation.id).where(
                    EmploymentPayrollReconciliation.payroll_line_id==line.id)) is not None:
                    raise HTTPException(409,"Ya existe un respaldo de conciliación para la línea mixta.")
                db.add(EmploymentPayrollReconciliation(payroll_line_id=line.id,
                    snapshot_json=json.dumps(snapshot,sort_keys=True),
                    allocations_json=json.dumps(allocations,sort_keys=True),
                    reason="Consolidación de recibos aprobados; "+line.ips_basis_note,
                    created_by=user.email))
                write_audit(db,user,"cerrar_nomina_mixta","liquidacion_mensual",str(payroll.id),
                    f"Línea #{line.id}; "+line.ips_basis_note+"; sin nuevo pago ni comunicación.")
        if next_step == "reop":
            from .official_salary_import import reop_payment_code
            from .approved_salary_import import salary_export_employee_eligible
            first = date.fromisoformat(payroll.period + "-01")
            last = date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])
            if current_paraguay_date() < last:
                raise HTTPException(409, "El período no terminó. No se puede confirmar asistencia futura para REOP.")
            eligible = [line for line in lines if salary_export_employee_eligible(line.employee, "REOP")]
            if not eligible:
                raise HTTPException(409, "No hay funcionarios elegibles para REOP (IPS Sí).")
            for line in eligible:
                detail = details.get(line.id)
                if (detail is None or not detail.period_start or not detail.period_end
                        or not first <= detail.period_start <= detail.period_end <= last
                        or detail.period_start < line.employee.admission_date
                        or (line.employee.termination_date and detail.period_end > line.employee.termination_date)
                        or not 0 <= detail.days_worked <= (detail.period_end-detail.period_start).days+1
                        or detail.hours_worked is None or not 0 <= detail.hours_worked <= detail.days_worked * 24
                        or not reop_payment_code(detail.payment_method)):
                    raise HTTPException(409, "Completá y guardá los datos reales de asistencia, fechas y pago de todos los funcionarios elegibles antes de cerrar para REOP.")
        recalculate_payroll(db, payroll)
    payroll.status = status_value
    if status_value == "Cerrada":
        payroll.closed_at = datetime.now(UTC)
        payroll.reviewed_by = user.email
    write_audit(db, user, "actualizar_estado", "liquidacion_mensual", str(payroll.id), status_value)
    db.commit()
    if status_value == "Cerrada" and next_step == "reop":
        return RedirectResponse(f"/app/compliance/salary-import?company_id={payroll.company_id}&period={payroll.period}&authority=REOP&source_type=payroll", status_code=303)
    return RedirectResponse(f"/app/payrolls/{payroll_id}", status_code=303)



def _legacy_vacation_preview_path(token: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", token or ""):
        raise ValueError("Token de vacaciones históricas inválido.")
    return IMPORT_DIR / f"legacy_vacation_{token}.json.gz"


def _load_legacy_vacation_preview(token: str) -> dict:
    path = _legacy_vacation_preview_path(token)
    if not path.exists():
        raise ValueError("La previsualización expiró o no está disponible. Subí el archivo nuevamente.")
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    timestamp = datetime.fromisoformat(payload["created_at"])
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    if timestamp < datetime.now(UTC) - timedelta(hours=4):
        path.unlink(missing_ok=True)
        raise ValueError("La previsualización caducó después de cuatro horas.")
    return payload


def _allowed_legacy_vacation_preview(db: Session, user: User, token: str) -> dict:
    payload = _load_legacy_vacation_preview(token)
    if payload["user_id"] != user.id or payload["studio_id"] != (user.studio_id or 0):
        raise HTTPException(403, "La importación no corresponde a tu sesión o estudio.")
    return payload


def _legacy_notice_preview_path(token: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", token or ""):
        raise ValueError("Token LSPRE inválido.")
    return IMPORT_DIR / f"legacy_notice_{token}.json.gz"


def _allowed_legacy_notice_preview(user: User, token: str) -> dict:
    path = _legacy_notice_preview_path(token)
    if not path.exists():
        raise ValueError("La previsualización de preavisos ya no existe. Volvé a subir el archivo.")
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    created = datetime.fromisoformat(payload["created_at"])
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    if created < datetime.now(UTC) - timedelta(hours=4):
        path.unlink(missing_ok=True)
        raise ValueError("La previsualización expiró después de cuatro horas.")
    if payload["user_id"] != user.id or payload["studio_id"] != (user.studio_id or 0):
        raise HTTPException(403, "La previsualización no pertenece a esta sesión o estudio.")
    return payload


@app.get("/app/import/legacy-notices", response_class=HTMLResponse)
def legacy_notice_import_start(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    return render(request, "legacy_notice_import.html", db, user, preview=None)


@app.post("/app/import/legacy-notices/preview")
async def legacy_notice_import_upload(
    file: UploadFile = File(),
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    content = await file.read(LEGACY_NOTICE_MAX_BYTES + 1)
    if len(content) > LEGACY_NOTICE_MAX_BYTES:
        raise HTTPException(413, "El Excel supera 8 MB.")
    try:
        parsed = parse_legacy_notice_workbook(content, file.filename or "")
        plan = legacy_notice_preview(db, parsed, set(company_ids_for_user(db, user)))
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        raise HTTPException(422, str(exc)) from exc
    token = uuid.uuid4().hex
    payload = {
        "user_id": user.id, "studio_id": user.studio_id or 0,
        "created_at": datetime.now(UTC).isoformat(),
        "parsed": parsed,
        "employee_mapping": {row["legacy_key"]: row["employee_id"] for row in plan["rows"]
                             if row["state"] in {"listo", "ya_importado"} and row["employee_id"]},
    }
    with gzip.open(_legacy_notice_preview_path(token), "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
    write_audit(
        db, user, "previsualizar", "importacion_historica_preavisos", token,
        f"LSPRE · {parsed['sha256']} · {plan['summary']['source_rows']} filas; "
        f"{plan['summary']['ready']} elegibles, {plan['summary']['rejected']} rechazadas; "
        f"{plan['summary']['source_deleted']} marcadas BORRAD=S.",
    )
    db.commit()
    return RedirectResponse(f"/app/import/legacy-notices/{token}", status_code=303)


@app.get("/app/import/legacy-notices/{token}", response_class=HTMLResponse)
def legacy_notice_import_review(
    token: str,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    try:
        payload = _allowed_legacy_notice_preview(user, token)
    except ValueError as exc:
        return RedirectResponse("/app/import/legacy-notices?"+urlencode({"error": str(exc)}), status_code=303)
    plan = legacy_notice_preview(db, payload["parsed"], set(company_ids_for_user(db, user)))
    return render(request, "legacy_notice_import.html", db, user,
                  preview=plan, token=token, source_filename=payload["parsed"]["filename"],
                  source_sha256=payload["parsed"]["sha256"],
                  sample_ready=[r for r in plan["rows"] if r["state"] == "listo"][:30],
                  sample_issues=[r for r in plan["rows"] if r["state"] not in {"listo", "ya_importado"}][:45])


@app.post("/app/import/legacy-notices/{token}/confirm")
def legacy_notice_import_confirm(
    token: str,
    verified: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    if verified != "si":
        raise HTTPException(400, "Confirmá la revisión de coincidencias antes de importar.")
    payload = _allowed_legacy_notice_preview(user, token)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"),
                   {"k": f"legacy-notice:{user.studio_id or 0}"})
    plan = legacy_notice_preview(db, payload["parsed"], set(company_ids_for_user(db, user)))
    prior = payload.get("employee_mapping") or {}
    for row in plan["rows"]:
        original = prior.get(row["legacy_key"])
        if original is not None and row["state"] == "listo" and original != row["employee_id"]:
            raise HTTPException(409, "Cambió la vinculación del legajo. Volvé a previsualizar.")
    events = [make_notice_event(row, payload["parsed"]["filename"], user.email)
              for row in plan["rows"] if row["state"] == "listo"]
    if events:
        db.add_all(events)
    write_audit(
        db, user, "importar", "importacion_historica_preavisos", token,
        f"LSPRE · {payload['parsed']['sha256']} · {len(events)} eventos históricos; "
        f"{plan['summary']['source_deleted']} borrados en origen; "
        f"{plan['summary']['rejected']} sin vínculo, "
        f"{plan['summary']['already_imported']} previamente incorporados. "
        "No se modificaron preavisos calculados, egresos, nóminas ni indemnizaciones.",
    )
    db.commit()
    return RedirectResponse(
        "/app/legacy-notices?" + urlencode({
            "imported": len(events),
            "existing": plan["summary"]["already_imported"],
            "rejected": plan["summary"]["rejected"],
        }), status_code=303,
    )


@app.get("/app/legacy-notices", response_class=HTMLResponse)
def legacy_notices_page(
    request: Request,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    page: int = 1,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    allowed = company_ids_for_user(db, user)
    company_id, employee_id = default_labor_context(
        request, db, user, allowed, company_id, employee_id,
    )
    result = notice_history_page(db, allowed, company_id=company_id,
                                 employee_id=employee_id, page=page)
    companies = seed_choices(
        db, select(Company).where(Company.id.in_(allowed)).order_by(Company.legal_name),
        Company, request=request,
    ) if allowed else []
    employees = seed_choices(
        db, select(Employee).where(Employee.company_id.in_(allowed)).order_by(Employee.full_name),
        Employee, request=request,
    ) if allowed else []
    filters = {k:v for k,v in {"company_id": company_id, "employee_id": employee_id}.items() if v}
    return render(request, "legacy_notice_list.html", db, user,
                  result=result, companies=companies, employees=employees,
                  selected_company=company_id, selected_employee=employee_id,
                  previous_query=urlencode({**filters, "page": result["page"]-1}),
                  next_query=urlencode({**filters, "page": result["page"]+1}),
                  export_query=urlencode(filters))


@app.get("/app/legacy-notices/history.csv")
def legacy_notices_export(
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    allowed = company_ids_for_user(db, user)
    if company_id is not None and company_id not in allowed:
        raise HTTPException(404, "Empresa no autorizada.")
    if employee_id is not None:
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id not in allowed or (company_id and employee.company_id != company_id):
            raise HTTPException(404, "Funcionario no autorizado.")
    try:
        content, count = notice_history_csv(db, allowed, company_id=company_id, employee_id=employee_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    write_audit(db, user, "exportar", "historico_preaviso", str(employee_id or company_id or "todos"),
                f"Exportación de historial de preavisos: {count} registros pendientes de conciliación documental.")
    db.commit()
    return Response(content=content, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="digit_laboral_historial_preavisos.csv"',
                             "Cache-Control": "no-store"})


@app.get("/app/legacy-notices/exceptions", response_class=HTMLResponse)
def legacy_notice_exceptions_page(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    allowed_companies = set(company_ids_for_user(db, user))
    report = list_notice_exceptions(db, user.studio_id or 0, allowed_companies)
    return render(
        request, "legacy_notice_exceptions.html", db, user,
        exception_report=report,
    )


@app.get("/app/legacy-notices/{event_id}", response_class=HTMLResponse)
def legacy_notice_detail_page(
    event_id: int, request: Request,
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    event = db.get(EmployeeEvent, event_id)
    if not event or event.event_type != LEGACY_NOTICE_EVENT_TYPE:
        raise HTTPException(404, "Preaviso histórico no encontrado.")
    if event.employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Preaviso histórico no encontrado.")
    source = legacy_notice_data(event)
    if not source:
        raise HTTPException(404, "El antecedente no tiene datos válidos.")
    return render(request, "legacy_notice_detail.html", db, user, event=event, source=source)



@app.get("/app/import/legacy-vacations", response_class=HTMLResponse)
def legacy_vacation_import_start(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    return render(request, "legacy_vacation_import.html", db, user, preview=None)


@app.post("/app/import/legacy-vacations/preview")
async def legacy_vacation_import_upload(
    file: UploadFile = File(),
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    content = await file.read(LEGACY_VACATION_MAX_BYTES + 1)
    if len(content) > LEGACY_VACATION_MAX_BYTES:
        raise HTTPException(413, "El archivo supera 8 MB.")
    try:
        parsed = parse_legacy_vacation_workbook(content, file.filename or "")
        company_ids = set(company_ids_for_user(db, user))
        plan = vacation_import_preview(db, parsed, company_ids)
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        raise HTTPException(422, str(exc)) from exc
    token = uuid.uuid4().hex
    payload = {
        "user_id": user.id, "studio_id": user.studio_id or 0,
        "created_at": datetime.now(UTC).isoformat(), "parsed": parsed,
        "employee_mapping": {
            row["legacy_key"]: row["employee_id"]
            for row in plan["rows"] if row["state"] in {"listo", "ya_importado"} and row["employee_id"]
        },
    }
    with gzip.open(_legacy_vacation_preview_path(token), "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
    write_audit(
        db, user, "previsualizar", "importacion_historica_vacaciones", token,
        f"LSVAC · {parsed['sha256']} · {plan['summary']['source_rows']} filas · "
        f"{plan['summary']['ready']} vinculadas · {plan['summary']['rejected']} no vinculadas.",
    )
    db.commit()
    return RedirectResponse(f"/app/import/legacy-vacations/{token}", status_code=303)


@app.get("/app/import/legacy-vacations/{token}", response_class=HTMLResponse)
def legacy_vacation_import_preview_page(
    token: str,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    try:
        payload = _allowed_legacy_vacation_preview(db, user, token)
    except ValueError as exc:
        return RedirectResponse(f"/app/import/legacy-vacations?error={quote(str(exc))}", status_code=303)
    plan = vacation_import_preview(db, payload["parsed"], set(company_ids_for_user(db, user)))
    return render(
        request, "legacy_vacation_import.html", db, user,
        preview=plan, token=token, source_filename=payload["parsed"]["filename"],
        source_sha256=payload["parsed"]["sha256"],
        sample_ready=[r for r in plan["rows"] if r["state"] == "listo"][:25],
        sample_issues=[r for r in plan["rows"] if r["state"] not in {"listo", "ya_importado"}][:40],
    )


@app.post("/app/import/legacy-vacations/{token}/confirm")
def legacy_vacation_import_confirm(
    token: str,
    verified: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    if verified != "si":
        raise HTTPException(400, "Confirmá que revisaste las coincidencias antes de importar.")
    payload = _allowed_legacy_vacation_preview(db, user, token)
    allowed = set(company_ids_for_user(db, user))
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": f"legacy-vacation:{user.studio_id or 0}"},
        )
    plan = vacation_import_preview(db, payload["parsed"], allowed)
    original_mapping = payload.get("employee_mapping") or {}
    for row in plan["rows"]:
        previous_employee = original_mapping.get(row["legacy_key"])
        if previous_employee is not None and row["state"] == "listo" and row["employee_id"] != previous_employee:
            raise HTTPException(409, "La vinculación de legajos cambió desde la vista previa. Volvé a revisar el archivo.")
    events = [
        make_historical_vacation_event(row, payload["parsed"]["filename"], user.email)
        for row in plan["rows"] if row["state"] == "listo"
    ]
    if events:
        db.add_all(events)
    write_audit(
        db, user, "importar", "importacion_historica_vacaciones", token,
        f"LSVAC · {payload['parsed']['sha256']} · {len(events)} movimientos incorporados al historial "
        f"· {plan['summary']['already_imported']} existentes · "
        f"{plan['summary']['rejected']} sin vínculo · "
        f"{plan['summary']['file_duplicates']} duplicados Excel. "
        "Sin cambios de saldo, nómina, empleado o obligaciones de REOP/REI.",
    )
    db.commit()
    return RedirectResponse(
        "/app/vacations?" + urlencode({
            "legacy_imported": len(events),
            "legacy_existing": plan["summary"]["already_imported"],
            "legacy_unmatched": plan["summary"]["rejected"],
        }), status_code=303,
    )



@app.get("/app/vacations", response_class=HTMLResponse)
def vacations_page(
    request: Request,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    history_page: int = 1,
    q: str = "",
    source: str = "all",
    status: str = "Vigentes",
    sort: str = "recent",
    page_size: int = 25,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    selected_company_id, selected_employee_id = default_labor_context(
        request, db, user, company_ids, company_id, employee_id
    )
    if len(q) > 120:
        raise HTTPException(422, "La búsqueda no puede superar los 120 caracteres.")
    if page_size not in (25, 50, 100):
        raise HTTPException(422, "Elegí 25, 50 o 100 registros por página.")
    if source not in ("all", "current", "imported"):
        raise HTTPException(422, "Origen de vacaciones inválido.")
    if status not in ("all", "Vigentes", "Pendiente", "Aprobada", "Completada", "Anulada",
                      "Rechazada", "Cancelada", "Sin conciliar"):
        raise HTTPException(422, "Estado de vacaciones inválido.")
    if sort not in ("recent", "oldest"):
        raise HTTPException(422, "Orden de vacaciones inválido.")
    employee_query = select(Employee).where(Employee.company_id.in_(company_ids), Employee.status == "Activo") if company_ids else select(Employee).where(False)
    if selected_company_id:
        employee_query = employee_query.where(Employee.company_id == selected_company_id)
    employees = seed_choices(db, employee_query.order_by(Employee.full_name), Employee, request=request)
    history = vacation_history_page(
        db, company_ids, company_id=selected_company_id,
        employee_id=selected_employee_id, page=history_page, page_size=page_size,
        q=q.strip(), source=source, status=status, sort_order=sort,
    )
    history_filters = {
        key: value for key, value in {
            "company_id": selected_company_id, "employee_id": selected_employee_id,
            "q": q.strip(), "source": source if source != "all" else None,
            "status": status if status != "all" else None,
            "sort": sort if sort != "recent" else None, "page_size": page_size,
        }.items() if value is not None and value != ""
    }
    history_prev_query = urlencode({**history_filters, "history_page": history["page"] - 1})
    history_next_query = urlencode({**history_filters, "history_page": history["page"] + 1})
    vacation_source_links = {}
    for item in ("all", "current", "imported"):
        # Cambiar a Históricos DOS no debe conservar por accidente un
        # estado operativo como Aprobada (ni viceversa).
        selected_status = (
            status if item == "all" or
            (item == "current" and status != "Sin conciliar") or
            (item == "imported" and status in {"all", "Vigentes", "Sin conciliar"})
            else "all"
        )
        tab_filters = {
            key: value for key, value in history_filters.items()
            if key not in {"source", "status"}
        }
        if item != "all":
            tab_filters["source"] = item
        if selected_status != "all":
            tab_filters["status"] = selected_status
        vacation_source_links[item] = "/app/vacations?" + urlencode(tab_filters)
    history_export_query = urlencode({
        key: value for key, value in {
            "company_id": selected_company_id, "employee_id": selected_employee_id,
        }.items() if value is not None
    })
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request) if company_ids else []
    filter_employees = seed_choices(db, select(Employee).where(Employee.company_id.in_(company_ids)).order_by(Employee.full_name), Employee, request=request) if company_ids else []
    from .vacation_control import employee_control
    selected_worker = db.get(Employee, selected_employee_id) if selected_employee_id else None
    annual_control = employee_control(db, selected_worker, current_paraguay_date()) if selected_worker and selected_worker.company_id in company_ids else None
    from .vacation_cancellation import cancellation_reason
    for row in history["rows"]:
        row["can_cancel"] = row["origin"] == "current" and not cancellation_reason(row["record"], current_paraguay_date())
    printable_ids = [str(row["record"].id) for row in history["rows"]
                     if selected_company_id and row["origin"] == "current"
                     and row["record"].status in {"Aprobada", "Completada"}]
    return render(request, "vacations.html", db, user, employees=employees, filter_employees=filter_employees,
                  printable_ids=printable_ids,
                  annual_control=annual_control,
                  companies=companies, selected_company_id=selected_company_id,
                  selected_employee_id=selected_employee_id,
                  history_page=history, history_prev_query=history_prev_query,
                  history_next_query=history_next_query, history_export_query=history_export_query,
                  vacation_q=q.strip(), vacation_source=source, vacation_status=status,
                  vacation_sort=sort, vacation_page_size=page_size,
                  vacation_source_links=vacation_source_links,
                  vacation_current_on_page=sum(r["origin"] == "current" for r in history["rows"]),
                  vacation_imported_on_page=sum(r["origin"] == "imported" for r in history["rows"]))


@app.get("/app/vacations/integrate", response_class=HTMLResponse)
def preview_vacation_integration(request: Request, company_id: OptionalQueryId = None,
    user: User = Depends(require_roles("administrador", "contador")), db: Session = Depends(get_db)):
    from .vacation_integration import preview
    company_ids = company_ids_for_user(db,user)
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name),
                             Company, request=request) if company_ids else []
    company = company_allowed(db,user,company_id) if company_id is not None else None
    report = preview(db,company.id,current_paraguay_date()) if company else None
    return render(request,"vacation_integration.html",db,user,companies=companies,company=company,report=report)


@app.post("/app/vacations/integrate")
def confirm_vacation_integration(company_id: Annotated[int, Form()], fingerprint: Annotated[str, Form()],
    confirm: Annotated[str, Form()] = "", user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db)):
    from .vacation_integration import preview, apply_ready
    company = company_allowed(db,user,company_id)
    if confirm != "yes":
        raise HTTPException(422,"Confirmá que verificaste el goce de los movimientos aptos.")
    db.execute(select(Company.id).where(Company.id==company.id).with_for_update()).one()
    report = preview(db,company.id,current_paraguay_date())
    if report["fingerprint"] != fingerprint:
        raise HTTPException(409,"Los registros cambiaron. Volvé a generar la vista previa.")
    count=apply_ready(db,report)
    write_audit(db,user,"integrar_vacaciones","empresa",str(company.id),f"Goce confirmado: {count} movimientos; sin imputar pagos ni generar comunicaciones.")
    db.commit()
    return RedirectResponse(f"/app/vacations?company_id={company.id}&vacation_integrated={count}",status_code=303)


@app.get("/api/vacations/proposal")
def vacation_planning_proposal(employee_id: int, period_year: int,
        start_date: date | None = None, end_date: date | None = None,
        quantity: int | None = None, category: str = "general_day",
        minimum_manual: int = 0, daily_rate: int = 0,
        user: User = Depends(require_user), db: Session = Depends(get_db)):
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id not in company_ids_for_user(db,user):
        raise HTTPException(404)
    if not 1990 <= period_year <= current_paraguay_date().year + 2 or (quantity is not None and not 1 <= quantity <= 365):
        raise HTTPException(422,"Revisá el período y los días.")
    if not 0 <= minimum_manual <= 1000000000 or not 0 <= daily_rate <= 1000000000:
        raise HTTPException(422,"Revisá las bases de remuneración.")
    from .vacation_planning import proposal
    try:
        return JSONResponse(proposal(db, employee, period_year, current_paraguay_date(),
            start=start_date, end=end_date, quantity=quantity, category=category,
            minimum_manual=minimum_manual,daily_rate=daily_rate))
    except (ValueError,TypeError) as exc:
        raise HTTPException(422,str(exc)) from None


@app.get("/app/vacations/{record_id:int}", response_class=HTMLResponse)
def current_vacation_detail_page(
    record_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Consulta solo lectura; evita que los movimientos actuales sean filas sin detalle."""
    item = db.get(Vacation, record_id)
    if not item or item.employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Registro de vacaciones no encontrado.")
    from .vacation_control import record_period_context
    period_context = record_period_context(db, item)
    from .vacation_planning import event_for_vacation
    reop_event = event_for_vacation(db,item)
    reop_payload = json_dict(reop_event.payload_json) if reop_event else {}
    from .vacation_cancellation import cancellation_reason
    can_cancel = not cancellation_reason(item,current_paraguay_date()) and (not reop_event or reop_event.status in {"Borrador","Anulado"})
    return render(request, "vacation_detail.html", db, user, item=item,
                  reop_event=reop_event,reop_payload=reop_payload,can_cancel=can_cancel,
                  employee=item.employee, company=item.employee.company,
                  period_from=period_context["period_from"], period_to=period_context["period_to"],
                  period_context=period_context)


@app.post("/app/vacations/{record_id:int}/cancel")
def cancel_vacation_from_page(record_id: int,
        user: User = Depends(require_roles("administrador","contador")), db: Session = Depends(get_db)):
    item = db.get(Vacation,record_id)
    if not item or item.employee.company_id not in company_ids_for_user(db,user):
        raise HTTPException(404,"Registro de vacaciones no encontrado.")
    db.scalar(select(Employee).where(Employee.id==item.employee_id).with_for_update())
    db.refresh(item,with_for_update=True)
    from .vacation_cancellation import cancel_unused
    try:
        events=cancel_unused(db,item,current_paraguay_date())
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    write_audit(db,user,"cancelar","vacaciones",str(item.id),json.dumps({
        "period_year":item.period_year,"employee_id":item.employee_id,
        "days":item.entitled_days,"cancelled_reop_ids":[e.id for e in events]},ensure_ascii=False))
    db.commit()
    return RedirectResponse(f"/app/vacations?company_id={item.employee.company_id}&employee_id={item.employee_id}&vacation_cancelled=1#vacations-records",status_code=303)


@app.get("/app/vacations/documentos.pdf")
def vacation_print_batch(company_id: int, ids: str, user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Print exactly the selected page. Refuse stale or mixed-company selections."""
    if company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if len(ids) > 2100 or not re.fullmatch(r"[0-9]{1,18}(,[0-9]{1,18}){0,99}", ids):
        raise HTTPException(422, "Seleccioná de 1 a 100 movimientos.")
    keys = [int(value) for value in ids.split(",")]
    items = {row.id: row for row in db.scalars(
        select(Vacation).join(Employee, Vacation.employee_id == Employee.id)
        .where(Employee.company_id == company_id, Vacation.id.in_(keys),
               Vacation.status.in_(("Aprobada", "Completada")))
        .options(selectinload(Vacation.employee))
    )}
    if len(items) != len(keys):
        raise HTTPException(404, "Actualizá los movimientos antes de imprimir.")
    sources = [f"vacation:{key}:reop" for key in keys]
    events = {(row.source_key, row.employee_id): json_dict(row.payload_json) for row in db.scalars(
        select(ComplianceEvent).where(ComplianceEvent.company_id == company_id,
            ComplianceEvent.authority == "REOP", ComplianceEvent.source_key.in_(sources))
    )}
    from .vacation_control import record_period_contexts
    from .vacation_receipt import vacation_documents
    contexts = record_period_contexts(db, list(items.values()))
    records = [(items[key], contexts[key], events.get((source, items[key].employee_id), {}))
               for key, source in zip(keys, sources)]
    data = vacation_documents(records, kind="documentos", today=current_paraguay_date())
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="Vacaciones-{company_id}.pdf"',
        "Cache-Control": "private, no-store",
    })


@app.get("/app/vacations/{record_id:int}/recibo.pdf")
@app.get("/app/vacations/{record_id:int}/notificacion.pdf")
@app.get("/app/vacations/{record_id:int}/documentos.pdf")
def vacation_receipt_pdf(request: Request, record_id: int, vista: bool = False,
                         user: User = Depends(require_user), db: Session = Depends(get_db)):
    item = db.get(Vacation, record_id)
    if not item or item.employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    from .vacation_control import record_period_context
    from .vacation_planning import event_for_vacation
    from .vacation_receipt import vacation_pdf
    event = event_for_vacation(db, item)
    payload = json_dict(event.payload_json) if event else {}
    kind = request.url.path.rsplit("/", 1)[-1].split(".")[0]
    data = vacation_pdf(item, record_period_context(db, item), payload,
                        kind=kind, today=current_paraguay_date())
    disposition = "inline" if vista else "attachment"
    return Response(data, media_type="application/pdf", headers={
        "Content-Disposition": f'{disposition}; filename="DL-VAC-{item.id}-{kind}.pdf"',
        "Cache-Control": "private, no-store",
    })


@app.post("/app/vacations/{record_id:int}/payment")
def register_vacation_payment(
    record_id: int,
    paid_amount: Annotated[int, Form()],
    payment_date: Annotated[str, Form()] = "",
    payment_allocation: Annotated[str, Form()] = "",
    ordinary_ips_withheld: Annotated[int, Form()] = 0,
    ips_evidence: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Vincula el importe realmente abonado con el movimiento ya registrado."""
    item = db.get(Vacation, record_id)
    if not item or item.employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Vacaciones no encontradas.")
    if item.status in {"Anulada", "Rechazada", "Cancelada"}:
        raise HTTPException(409, "No se puede conciliar un movimiento de vacaciones anulado.")
    if paid_amount <= 0 or paid_amount > 1000000000000:
        raise HTTPException(422, "Ingresá un importe vacacional positivo.")
    try:
        paid_date = date.fromisoformat(payment_date) if payment_date else None
    except ValueError:
        raise HTTPException(422, "La fecha de pago es inválida.") from None
    if paid_amount and paid_date is None:
        raise HTTPException(422, "Registrá la fecha real del pago vacacional.")
    if paid_date and paid_date > current_paraguay_date():
        raise HTTPException(422,"La fecha real de pago no puede ser futura.")
    db.scalar(select(Employee).where(Employee.id==item.employee_id).with_for_update())
    from .vacation_planning import event_for_vacation
    event=event_for_vacation(db,item)
    payload=json_dict(event.payload_json) if event else {}
    previous=payload.get("salary_payment_allocation")
    if ordinary_ips_withheld < 0 or (ordinary_ips_withheld and payment_allocation != "included"):
        raise HTTPException(422, "El IPS ordinario retenido requiere imputación conciliada a cuenta del sueldo.")
    if previous and (paid_amount!=item.paid_amount or paid_date!=item.payment_date or payment_allocation!="included"
                     or previous.get("ordinary_ips_withheld", 0)!=ordinary_ips_withheld
                     or (ordinary_ips_withheld and previous.get("ips_evidence")!=ips_evidence.strip()[:200])):
        raise HTTPException(409,"La imputación salarial registrada requiere rectificación antes de modificar el pago.")
    item.paid_amount = paid_amount
    item.payment_date = paid_date
    from .vacation_salary_link import synchronize_vacation_draft
    synchronize_vacation_draft(db, item, item.employee.company_id)
    if payment_allocation == "included":
        if not event or event.status!="Borrador":
            raise HTTPException(409,"La imputación requiere una comunicación en borrador.")
        from .vacation_payment_offset import payment_snapshot
        try:
            payload=json_dict(event.payload_json)
            snapshot=payment_snapshot(db,item,payload,current_paraguay_date(),
                ordinary_ips_withheld=ordinary_ips_withheld, ips_evidence=ips_evidence)
        except (ValueError,TypeError) as exc:
            raise HTTPException(422,str(exc)) from None
        payload["salary_payment_allocation"]=snapshot
        event.payload_json=json.dumps(payload,ensure_ascii=False)
    elif payment_allocation not in {"", "separate"}:
        raise HTTPException(422,"Modalidad de pago inválida.")
    write_audit(db, user, "conciliar_pago_vacaciones", "vacaciones", str(item.id),
                f"Importe Gs. {paid_amount}, fecha {paid_date.isoformat() if paid_date else 'sin fecha'}")
    db.commit()
    return RedirectResponse(f"/app/vacations/{item.id}?payment_saved=1", status_code=303)


@app.get("/app/vacations/history.csv")
def historical_vacations_csv_download(
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    allowed_ids = set(company_ids_for_user(db, user))
    if company_id and company_id not in allowed_ids:
        raise HTTPException(404, "Empresa no encontrada.")
    if employee_id:
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id not in allowed_ids:
            raise HTTPException(404, "Funcionario no encontrado.")
        if company_id and employee.company_id != company_id:
            raise HTTPException(400, "El funcionario no pertenece a la empresa seleccionada.")
    try:
        content, count = historical_vacation_csv(
            db, allowed_ids, company_id=company_id, employee_id=employee_id
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    write_audit(
        db, user, "exportar", "vacaciones_historicas",
        str(employee_id or company_id or "todas"),
        f"Exportación de historial de vacaciones CSV: {count} registros sin conciliación de saldos.",
    )
    db.commit()
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="digit_laboral_historial_vacaciones.csv"',
            "Cache-Control": "no-store",
        },
    )


@app.get("/app/vacations/history/{event_id}", response_class=HTMLResponse)
def historical_vacation_detail_page(
    event_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    item = db.get(EmployeeEvent, event_id)
    if not item or item.event_type != LEGACY_VACATION_EVENT_TYPE:
        raise HTTPException(404, "Antecedente no encontrado.")
    if item.employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Antecedente no encontrado.")
    source = event_legacy_data(item)
    if source is None:
        raise HTTPException(404, "Antecedente histórico sin datos válidos.")
    return render(
        request, "legacy_vacation_detail.html", db, user,
        event=item, source=source,
    )


@app.post("/app/vacations")
def create_vacation(
    employee_id: Annotated[int, Form()],
    period_year: Annotated[int, Form()],
    entitled_days: Annotated[int, Form()],
    used_days: Annotated[int, Form()] = 0,
    start_date: Annotated[date | None, Form()] = None,
    end_date: Annotated[date | None, Form()] = None,
    status_value: Annotated[str, Form(alias="status")] = "Pendiente",
    notes: Annotated[str, Form()] = "",
    paid_amount: Annotated[str, Form()] = "",
    payment_date: Annotated[str, Form()] = "",
    payment_allocation: Annotated[str, Form()] = "separate",
    applicant: Annotated[str, Form()] = "",
    request_date: Annotated[date | None, Form()] = None,
    notice_date: Annotated[date | None, Form()] = None,
    return_date: Annotated[date | None, Form()] = None,
    planned_payment_date: Annotated[date | None, Form()] = None,
    payment_method: Annotated[str, Form()] = "Efectivo",
    wage_category: Annotated[str, Form()] = "general_day",
    minimum_manual: Annotated[int, Form()] = 0,
    daily_rate: Annotated[int, Form()] = 0,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    employee = db.scalar(select(Employee).where(Employee.id==employee_id).with_for_update())
    if not employee or employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if not 1990 <= period_year <= current_paraguay_date().year + 2:
        raise HTTPException(422, "El año del período de vacaciones está fuera del rango permitido.")
    if not 0 <= entitled_days <= 365 or not 0 <= used_days <= entitled_days:
        raise HTTPException(422, "Verificá los días concedidos y usados: no pueden ser negativos ni superar el derecho.")
    if start_date and end_date and end_date < start_date:
        raise HTTPException(422, "La fecha final no puede ser anterior a la inicial.")
    if status_value not in {"Pendiente", "Aprobada", "Completada", "Anulada", "Rechazada", "Cancelada"}:
        raise HTTPException(422, "Estado de vacaciones no válido.")
    if len(notes) > 4000:
        raise HTTPException(422, "Las observaciones superan el límite permitido.")
    if paid_amount.strip() and (not paid_amount.strip().isdigit() or not 0 < int(paid_amount.strip()) <= 1000000000000):
        raise HTTPException(422, "La remuneración vacacional debe ser un importe entero positivo.")
    try:
        paid_on = date.fromisoformat(payment_date) if payment_date.strip() else None
    except ValueError:
        raise HTTPException(422, "La fecha de pago vacacional es inválida.") from None
    if paid_amount.strip() and paid_on is None:
        raise HTTPException(422, "Registrá la fecha real del pago vacacional.")
    if payment_allocation not in {"separate","included",""} or (payment_allocation=="included" and not (start_date and end_date and paid_amount and paid_on)):
        raise HTTPException(422,"La imputación al salario requiere fechas y pago real.")
    if applicant not in {"", "Empleador", "Trabajador"} or payment_method not in {"Efectivo","Transferencia","Cheque","Giro"}:
        raise HTTPException(422,"Revisá solicitante y forma de pago.")
    if bool(start_date) != bool(end_date):
        raise HTTPException(422,"Completá ambas fechas.")
    if return_date and (not end_date or return_date <= end_date):
        raise HTTPException(422, "El reintegro debe ser posterior al último día de descanso.")
    if planned_payment_date and (not start_date or planned_payment_date >= start_date):
        raise HTTPException(422, "La fecha prevista de pago debe ser anterior al inicio del descanso.")
    from .vacation_control import duplicate_go
    if duplicate_go(db, employee_id, start_date, end_date, status_value):
        raise HTTPException(409, "Ya existe un goce aprobado o completado con las mismas fechas. Revisá el movimiento existente.")
    item = Vacation(employee_id=employee_id, period_year=period_year, entitled_days=entitled_days, used_days=used_days, start_date=start_date, end_date=end_date, status=status_value, notes=notes.strip(),
                    paid_amount=int(paid_amount.strip()) if paid_amount.strip() else None, payment_date=paid_on)
    from .models import EmploymentVacationLink
    from .vacation_control import current_vacation_link
    try:
        vacation_link_id=current_vacation_link(db,employee,item)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    db.add(item)
    db.flush()
    if vacation_link_id is not None:
        db.add(EmploymentVacationLink(employment_period_id=vacation_link_id,vacation_id=item.id,
            reason="Movimiento nuevo registrado en el vínculo vigente con fechas verificadas",
            created_by=user.email))
    if item.start_date:
        from .vacation_planning import document_snapshot
        paper = document_snapshot(db, employee, item, current_paraguay_date(),
            category=wage_category, minimum_manual=minimum_manual, daily_rate=daily_rate,
            return_date=return_date, planned_payment_date=planned_payment_date)
        event=ensure_compliance_event(
            db, company_id=employee.company_id, employee_id=employee.id, branch_id=employee.branch_id, authority="REOP", event_type="Vacaciones",
            event_date=item.start_date, due_date=None,
            payload={"vacation_id": item.id, "period_year": item.period_year, "end_date": item.end_date.isoformat() if item.end_date else "",
                     "paid_amount": item.paid_amount, "payment_date": item.payment_date.isoformat() if item.payment_date else "",
                     "applicant": applicant, "request_date": request_date.isoformat() if request_date else "",
                     "notice_date": notice_date.isoformat() if notice_date else "", "payment_method": payment_method,
                     "start_date": item.start_date.isoformat(), "observations": item.notes,
                     **paper,
                     "wage_category": wage_category, "minimum_manual": minimum_manual,"daily_rate": daily_rate,
                     **({"employment_period_id": vacation_link_id} if vacation_link_id is not None else {})},
            created_by=user.email, source_key=f"vacation:{item.id}:reop",
        )
        if payment_allocation=="included":
            from .vacation_payment_offset import payment_snapshot
            try:
                payload=json_dict(event.payload_json)
                payload["salary_payment_allocation"]=payment_snapshot(db,item,payload,current_paraguay_date())
                event.payload_json=json.dumps(payload,ensure_ascii=False)
            except (ValueError,TypeError) as exc:
                raise HTTPException(422,str(exc)) from None
    write_audit(db, user, "crear", "vacaciones", str(item.id), employee.full_name)
    db.commit()
    return RedirectResponse(f"/app/vacations/{item.id}", status_code=303)


def _aguinaldo_company_roster(company_id: int, year: int):
    from .models import EmploymentPeriod
    start, end = date(year, 1, 1), date(year, 12, 31)
    periods = select(EmploymentPeriod.employee_id).where(
        EmploymentPeriod.admission_date <= end,
        (EmploymentPeriod.termination_date.is_(None) | (EmploymentPeriod.termination_date >= start)),
    )
    saved = select(Aguinaldo.employee_id).where(Aguinaldo.year == year)
    return select(Employee).where(
        Employee.company_id == company_id,
        ((Employee.admission_date <= end) &
         (Employee.termination_date.is_(None) | (Employee.termination_date >= start))) |
        Employee.id.in_(periods) | Employee.id.in_(saved),
    )


def _aguinaldo_company_rows(db: Session, company: Company, year: int, today: date, workers):
    from .models import EmploymentPeriod
    ids = [worker.id for worker in workers]
    saved = {item.employee_id: item for item in db.scalars(
        select(Aguinaldo).where(Aguinaldo.employee_id.in_(ids), Aguinaldo.year == year)
    )}
    # A previous termination in this exercise may already have generated a
    # proportional payment. Never assume the full annual base is still owed.
    closed_ids = set(db.scalars(select(EmploymentPeriod.employee_id).where(
        EmploymentPeriod.employee_id.in_(ids),
        EmploymentPeriod.termination_date >= date(year, 1, 1),
        EmploymentPeriod.termination_date <= date(year, 12, 31),
    )))
    rows = []
    for worker in workers:
        item = saved.get(worker.id)
        reason = ""
        coverage = None
        suggested = None
        if item:
            reason = "Ya registrado"
        elif worker.id in closed_ids or worker.termination_date or worker.status != "Activo":
            reason = "Revisar egreso / reingreso individualmente"
        elif worker.admission_date > today or year > today.year:
            reason = "Sin ejercicio devengado"
        else:
            coverage = _employee_annual_coverage(db, company, worker, year, today)
            if coverage["closed_count"] + coverage["receipt_approved_count"]:
                suggested = coverage["suggested_total"]
            if suggested is not None and not 0 <= suggested <= 2147483647:
                suggested = None
            reason = "Revisar base" if suggested is not None else "Sin base respaldada"
        rows.append({"worker": worker, "saved": item, "coverage": coverage,
                     "suggested": suggested, "reason": reason,
                     "editable": not item and coverage is not None})
    return rows


@app.get("/app/aguinaldo", response_class=HTMLResponse)
def aguinaldo_page(
    request: Request,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    year: OptionalQueryId = None,
    page: int = 1,
    page_size: int = 50,
    company_page: int = 1,
    status: str = "",
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    selected_company_id, selected_employee_id = default_labor_context(
        request, db, user, company_ids, company_id, employee_id
    )
    employee_query = select(Employee).where(Employee.company_id.in_(company_ids)) if company_ids else select(Employee).where(False)
    aguinaldo_query = select(Aguinaldo).join(Employee).where(Employee.company_id.in_(company_ids)) if company_ids else select(Aguinaldo).where(False)
    if selected_company_id:
        employee_query = employee_query.where(Employee.company_id == selected_company_id)
        aguinaldo_query = aguinaldo_query.where(Employee.company_id == selected_company_id)
    if selected_employee_id:
        aguinaldo_query = aguinaldo_query.where(Aguinaldo.employee_id == selected_employee_id)
    today = current_paraguay_date()
    suggested_year = year if year is not None and 1900 <= year <= 2100 else today.year
    history_year = year if year is not None and 1900 <= year <= 2100 else None
    if history_year is not None:
        aguinaldo_query = aguinaldo_query.where(Aguinaldo.year == history_year)
    status = status.strip()
    if status and status not in {"Borrador","Revisar","Aprobado","Pagado","Anulado"}:
        raise HTTPException(422, "Estado de aguinaldo no válido.")
    if status:
        aguinaldo_query = aguinaldo_query.where(Aguinaldo.status == status)
    aggregate = aguinaldo_query.where(Aguinaldo.status != "Anulado").subquery()
    history_count, history_total, history_missing_base = db.execute(select(
        func.count(aggregate.c.id),
        func.coalesce(func.sum(aggregate.c.calculated_amount), 0),
        func.count(aggregate.c.id)-func.count(aggregate.c.total_remunerations),
    )).one()
    employees = seed_choices(db, employee_query.order_by(Employee.full_name), Employee, request=request)
    pager = Pagination(
        "/app/aguinaldo", db.scalar(select(func.count()).select_from(aguinaldo_query.subquery())) or 0,
        page, normalize_page_size(page_size, default=50),
        {"company_id": selected_company_id, "employee_id": selected_employee_id, "year": history_year, "status": status},
    )
    items = list(db.scalars(aguinaldo_query.options(selectinload(Aguinaldo.employee).selectinload(Employee.company))
        .order_by(Aguinaldo.year.desc(), Aguinaldo.created_at.desc(), Aguinaldo.id.desc())
        .limit(pager.page_size).offset(pager.offset)))
    suggested_total = None
    suggestion_note = ""
    selected_employee = db.get(Employee, selected_employee_id) if selected_employee_id else None
    coverage = None
    salary_reference = None
    period_from = date(suggested_year, 1, 1)
    period_until = date(suggested_year, 12, 31)
    reference_days = 0
    suggested_amount = None
    if selected_employee and selected_company_id and selected_employee.company_id == selected_company_id:
        period_from = max(period_from, selected_employee.admission_date)
        if selected_employee.termination_date:
            period_until = min(period_until, selected_employee.termination_date)
        reference_days = max(0, (period_until - period_from).days + 1)
        salary_reference = salary_at(db, selected_employee, today) or None
        coverage = _employee_annual_coverage(
            db, db.get(Company, selected_company_id), selected_employee, suggested_year, today
        )
        accepted_count = coverage["closed_count"] + coverage["receipt_approved_count"]
        suggested_total = coverage["suggested_total"] if accepted_count else None
        suggested_amount = round_gs(Decimal(suggested_total) / Decimal(12)) if suggested_total is not None else None
        suggestion_note = (
            f"Registros salariales encontrados en {coverage['documented_period_count']} "
            f"de {coverage['expected_count']} períodos del ejercicio {suggested_year}; "
            f"{coverage['closed_count']} nóminas cerradas y {coverage['receipt_count']} "
            "liquidaciones individuales registradas (una fuente por mes en el subtotal). "
            f"Bruto documentado: Gs. {format_gs(coverage['documented_gross'])}. "
            "Solo se propone incluir nóminas cerradas y recibos aprobados con conceptos coherentes. "
            "Los borradores se muestran pero no se agregan al aguinaldo orientativo. "
            "No se extrapolan salarios ni se completan meses faltantes."
        )
    company_rows = []
    company_count = 0
    company_pages = 1
    company_page = max(1, company_page)
    company_total = 0
    company_saved_count = 0
    if selected_company_id and not selected_employee_id:
        company = db.get(Company, selected_company_id)
        roster = _aguinaldo_company_roster(company.id, suggested_year)
        company_count = db.scalar(select(func.count()).select_from(roster.subquery())) or 0
        company_pages = max(1, (company_count + 24) // 25)
        company_page = min(company_page, company_pages)
        workers = list(db.scalars(roster.order_by(Employee.full_name, Employee.id)
            .offset((company_page - 1) * 25).limit(25)))
        company_rows = _aguinaldo_company_rows(db, company, suggested_year, today, workers)
        company_saved_count, company_total = db.execute(
            select(func.count(Aguinaldo.id), func.coalesce(func.sum(Aguinaldo.calculated_amount), 0))
            .join(Employee).where(Employee.company_id == company.id, Aguinaldo.year == suggested_year,
                                  Aguinaldo.status != "Anulado")
        ).one()
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request) if company_ids else []
    filter_employees = seed_choices(db, select(Employee).where(Employee.company_id.in_(company_ids)).order_by(Employee.full_name), Employee, request=request) if company_ids else []
    from .aguinaldo_receipt_service import operational_aguinaldo_notes
    return render(request, "aguinaldo.html", db, user, employees=employees, filter_employees=filter_employees,
                  companies=companies, items=items, pager=pager,
                  operational_notes={item.id: operational_aguinaldo_notes(item.notes) for item in items},
                  history_count=history_count, history_total=history_total, history_missing_base=history_missing_base,
                  history_year=history_year, selected_status=status, selected_company_id=selected_company_id,
                  selected_employee_id=selected_employee_id, selected_employee=selected_employee,
                  suggested_total=suggested_total, suggested_amount=suggested_amount,
                  salary_reference=salary_reference, period_from=period_from,
                  period_until=period_until, reference_days=reference_days, coverage=coverage,
                  suggested_year=suggested_year, today_year=today.year, suggestion_note=suggestion_note,
                  company_rows=company_rows, company_count=company_count, company_page=company_page,
                  company_pages=company_pages, company_total=company_total, company_saved_count=company_saved_count)


@app.post("/app/aguinaldo/empresa")
async def create_company_aguinaldos(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    form = await request.form()
    try:
        company_id = int(str(form.get("company_id", "")))
        year = int(str(form.get("year", "")))
        company_page = max(1, int(str(form.get("company_page", "1"))))
        ids = [int(str(value)) for value in form.getlist("employee_ids")]
    except (TypeError, ValueError):
        raise HTTPException(422, "Selección de empresa, ejercicio o funcionarios inválida.") from None
    today = current_paraguay_date()
    if not 1900 <= year <= today.year or not 1 <= len(ids) <= 25 or len(set(ids)) != len(ids):
        raise HTTPException(422, "Seleccioná entre 1 y 25 funcionarios distintos de un ejercicio válido.")
    company = company_allowed(db, user, company_id)
    workers = list(db.scalars(_aguinaldo_company_roster(company.id, year)
        .where(Employee.id.in_(ids)).with_for_update()))
    if len(workers) != len(ids):
        raise HTTPException(404, "Uno de los funcionarios no pertenece al ejercicio o a la empresa.")
    rows = _aguinaldo_company_rows(db, company, year, today, workers)
    if form.get("review_confirmed") != "yes":
        raise HTTPException(422, "Confirmá la revisión de conceptos computables y pagos previos.")
    for row in rows:
        worker = row["worker"]
        if not row["editable"]:
            raise HTTPException(409, "Un funcionario seleccionado ya tiene registro o requiere revisión individual.")
        raw = str(form.get(f"base_{worker.id}", "")).strip()
        notes = str(form.get(f"note_{worker.id}", "")).strip() or str(form.get("batch_note", "")).strip()
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 10 or not 0 <= int(raw) <= 2147483647:
            raise HTTPException(422, "Ingresá una base anual válida para cada funcionario seleccionado.")
        total = int(raw)
        coverage = row["coverage"]
        if (total != row["suggested"] or not coverage["is_complete"] or year == today.year) and not notes:
            raise HTTPException(422, "Justificá los ajustes, meses faltantes o la revisión del ejercicio en curso.")
        if len(notes) > 2000:
            raise HTTPException(422, "Las observaciones superan 2.000 caracteres.")
        item = Aguinaldo(employee_id=worker.id, year=year, total_remunerations=total,
                         calculated_amount=round_gs(Decimal(total) / Decimal(12)),
                         status="Borrador", notes=("Cálculo por empresa. Base revisada. " + notes).strip())
        db.add(item)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Ya existe un aguinaldo. No se guardó ningún registro del lote.") from None
        ensure_compliance_event(
            db, company_id=company.id, employee_id=worker.id, branch_id=worker.branch_id,
            authority="REOP", event_type="Aguinaldo", event_date=date(year, 12, 31), due_date=None,
            payload={"aguinaldo_id": item.id, "year": year, "amount": item.calculated_amount},
            created_by=user.email, source_key=f"aguinaldo:{item.id}:reop",
        )
        write_audit(db, user, "crear", "aguinaldo", str(item.id), "Cálculo por empresa: " + worker.full_name)
    db.commit()
    return RedirectResponse(
        f"/app/aguinaldo?company_id={company.id}&year={year}&company_page={company_page}&batch_saved={len(ids)}",
        status_code=303,
    )


@app.post("/app/aguinaldo")
def create_aguinaldo(
    request: Request,
    employee_id: Annotated[int, Form()],
    year: Annotated[int, Form()],
    total_remunerations: Annotated[int, Form()],
    notes: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if not 1900 <= year <= 2100:
        raise HTTPException(400, "El año del aguinaldo debe estar entre 1900 y 2100.")
    if not 0 <= total_remunerations <= 2147483647:
        raise HTTPException(400, "Las remuneraciones computables deben estar entre 0 y 2.147.483.647 Gs.")
    amount = round_gs(Decimal(total_remunerations) / Decimal(12))
    item = Aguinaldo(employee_id=employee_id, year=year, total_remunerations=total_remunerations, calculated_amount=amount, notes=notes.strip())
    db.add(item)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return RedirectResponse(f"/app/aguinaldo?company_id={employee.company_id}&employee_id={employee.id}&year={year}&duplicate=1", status_code=303)
    ensure_compliance_event(
        db, company_id=employee.company_id, employee_id=employee.id, branch_id=employee.branch_id, authority="REOP", event_type="Aguinaldo",
        event_date=date(year, 12, 31), due_date=None,
        payload={"aguinaldo_id": item.id, "year": year, "amount": amount},
        created_by=user.email, source_key=f"aguinaldo:{item.id}:reop",
    )
    write_audit(db, user, "crear", "aguinaldo", str(item.id), employee.full_name)
    db.commit()
    return RedirectResponse(f"/app/aguinaldo?company_id={employee.company_id}&employee_id={employee.id}&year={year}", status_code=303)



# Supplementary calculation operations: time entries, advances, employee actions and telegram drafts.
def _visible_labor_operation(db: Session, user: User, operation_id: int, *, for_update: bool = False) -> LaborOperation:
    item = db.get(LaborOperation, operation_id, with_for_update=for_update)
    if not item or item.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Registro no encontrado.")
    return item


def _labor_operation_query(
    db: Session,
    user: User,
    operation_type: str | None = None,
    company_id: int | None = None,
    employee_id: int | None = None,
):
    company_ids = company_ids_for_user(db, user)
    query = select(LaborOperation).where(LaborOperation.company_id.in_(company_ids)) if company_ids else select(LaborOperation).where(False)
    if operation_type == "reposo":
        # Reuse the old discipline records without copying medical leave.
        query = query.where(or_(LaborOperation.operation_type == "reposo",
            (LaborOperation.operation_type == "discipline") &
            LaborOperation.payload_json.like('%"subtype":"Reposo"%')))
    elif operation_type:
        query = query.where(LaborOperation.operation_type == operation_type)
    if company_id:
        if company_id not in company_ids:
            raise HTTPException(404, "Empresa no encontrada.")
        query = query.where(LaborOperation.company_id == company_id)
    if employee_id:
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id not in company_ids:
            raise HTTPException(404, "Funcionario no encontrado.")
        query = query.where(LaborOperation.employee_id == employee_id)
    return query


def _validated_operation_context(db: Session, user: User, payload: dict) -> tuple[Company, Employee, dict]:
    if not isinstance(payload, dict):
        raise HTTPException(422, "El cuerpo de la operación debe ser un objeto JSON.")
    try:
        company_id = int(payload.get("company_id") or 0)
        employee_id = int(payload.get("employee_id") or 0)
    except (TypeError, ValueError):
        raise HTTPException(422, "Empresa y funcionario son obligatorios.") from None
    company = company_allowed(db, user, company_id)
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id != company.id:
        raise HTTPException(422, "El funcionario debe pertenecer a la empresa seleccionada.")
    try:
        values = validate_labor_operation(payload, today=current_paraguay_date())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return company, employee, values


def _save_labor_operation(
    db: Session,
    user: User,
    company: Company,
    employee: Employee,
    values: dict,
    item: LaborOperation | None = None,
) -> LaborOperation:
    if item is None:
        item = LaborOperation(
            company_id=company.id,
            employee_id=employee.id,
            operation_type=values["operation_type"],
            created_by=user.email,
        )
    elif item.company_id != company.id:
        raise HTTPException(400, "No se puede mover un registro entre empresas.")
    if values["operation_type"] == "reposo" and values["status"] == "Aprobado" and user.role not in {"administrador","contador"}:
        raise HTTPException(403, "Solo administración o contabilidad puede aprobar un reposo.")
    if values["operation_type"] == "reposo" and values["status"] != "Anulado":
        db.scalar(select(Employee).where(Employee.id == employee.id).with_for_update())
        overlaps = db.scalars(select(LaborOperation).where(
            LaborOperation.company_id == company.id, LaborOperation.employee_id == employee.id,
            LaborOperation.operation_type.in_(("reposo", "discipline")),
            LaborOperation.status != "Anulado",
            LaborOperation.effective_date <= values["end_date"],
            LaborOperation.end_date >= values["effective_date"])).all()
        if any(other.id != item.id and (other.operation_type == "reposo" or
               (operation_to_dict(other).get("payload") or {}).get("subtype") == "Reposo")
               for other in overlaps):
            raise HTTPException(409, "Ya existe un reposo que coincide con esas fechas. Editá el registro existente.")
    item.employee_id = employee.id
    item.operation_type = values["operation_type"]
    item.reference_code = values["reference_code"]
    item.title = values["title"]
    item.effective_date = values["effective_date"]
    item.end_date = values["end_date"]
    item.quantity = values["quantity"]
    item.amount = values["amount"]
    item.status = values["status"]
    item.payload_json = values["payload_json"]
    item.notes = values["notes"]
    db.add(item)
    db.flush()
    return item


def _operation_payload_from_model(item: LaborOperation) -> dict:
    values = operation_to_dict(item)
    return {
        **values,
        **(values.get("payload") or {}),
        "operation_type": item.operation_type,
        "company_id": item.company_id,
        "employee_id": item.employee_id,
        "title": item.title,
        "effective_date": item.effective_date.isoformat(),
        "end_date": item.end_date.isoformat() if item.end_date else "",
        "reference_code": item.reference_code or "",
        "quantity": float(item.quantity) if item.quantity is not None else "",
        "amount": item.amount if item.amount is not None else "",
        "status": item.status,
        "notes": item.notes or "",
    }


@app.get("/app/calculation-operations", response_class=HTMLResponse)
def calculation_operations_page(
    request: Request,
    tipo: str = "hours",
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    q: str = "",
    edit: int | None = None,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    if tipo not in OPERATION_TYPES:
        raise HTTPException(404, "Submódulo no encontrado.")
    company_ids = company_ids_for_user(db, user)
    editing = _visible_labor_operation(db, user, edit) if edit else None
    selected_company, selected_employee = default_labor_context(
        request, db, user, company_ids, company_id, employee_id
    )
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request, selected_ids=[editing.company_id if editing else None]) if company_ids else []
    employee_query = select(Employee).where(Employee.company_id.in_(company_ids)) if company_ids else select(Employee).where(False)
    if selected_company:
        employee_query = employee_query.where(Employee.company_id == selected_company)
    employees = seed_choices(db, employee_query.order_by(Employee.full_name), Employee, request=request, selected_ids=[editing.employee_id if editing else None])
    query = _labor_operation_query(db, user, tipo, selected_company, selected_employee)
    term = q.strip()[:120]
    if term:
        query = query.join(Employee, Employee.id == LaborOperation.employee_id).where(
            or_(
                LaborOperation.title.ilike(f"%{term}%"),
                LaborOperation.reference_code.ilike(f"%{term}%"),
                LaborOperation.notes.ilike(f"%{term}%"),
                Employee.full_name.ilike(f"%{term}%"),
            )
        )
    items = list(db.scalars(query.order_by(LaborOperation.effective_date.desc(), LaborOperation.created_at.desc()).limit(300)))
    if editing and editing.operation_type != tipo:
        if not (tipo == "reposo" and editing.operation_type == "discipline"
                and (operation_to_dict(editing).get("payload") or {}).get("subtype") == "Reposo"):
            raise HTTPException(400, "El registro no pertenece al submódulo seleccionado.")
    editing_payload = _operation_payload_from_model(editing) if editing else {}
    selected_employee_obj = next((employee for employee in employees if employee.id == selected_employee), None)
    selected_company_obj = next((company for company in companies if company.id == selected_company), None)
    return render(
        request, "calculation_operations.html", db, user,
        companies=companies, employees=employees, items=items,
        selected_employee_obj=selected_employee_obj, selected_company_obj=selected_company_obj,
        selected_company=selected_company, selected_employee=selected_employee,
        selected_type=tipo, type_label=OPERATION_LABELS[tipo], status_options=OPERATION_STATUSES[tipo],
        editing=editing, editing_payload=editing_payload, search_term=term,
        reposo_details={item.id: operation_to_dict(item).get("payload", {}) for item in items} if tipo == "reposo" else {},
        reop_permission_ids={item.id for item in items if reop_permission_data(item)} if tipo == "discipline" else set(),
        today=current_paraguay_date(), format_gs=format_gs,
    )


@app.post("/app/calculation-operations")
def save_calculation_operation(
    request: Request,
    operation_type: Annotated[str, Form()],
    company_id: Annotated[int, Form()],
    employee_id: Annotated[int, Form()],
    effective_date: Annotated[date, Form()],
    title: Annotated[str, Form()],
    operation_id: Annotated[int | None, Form()] = None,
    reference_code: Annotated[str, Form()] = "",
    end_date: Annotated[date | None, Form()] = None,
    status_value: Annotated[str, Form(alias="status")] = "",
    notes: Annotated[str, Form()] = "",
    regular_hours: Annotated[str, Form()] = "",
    overtime_hours: Annotated[str, Form()] = "",
    salary_reference: Annotated[str, Form()] = "",
    monthly_hours: Annotated[str, Form()] = "240",
    multiplier: Annotated[str, Form()] = "1.5",
    amount: Annotated[str, Form()] = "",
    deduction_period: Annotated[str, Form()] = "",
    payment_method: Annotated[str, Form()] = "",
    subtype: Annotated[str, Form()] = "",
    reposo_kind: Annotated[str, Form()] = "",
    rei_status: Annotated[str, Form()] = "",
    rei_checked_on: Annotated[str, Form()] = "",
    reposo_unpaid_start: Annotated[str, Form()] = "",
    reposo_unpaid_end: Annotated[str, Form()] = "",
    pay_treatment: Annotated[str, Form()] = "review",
    reason: Annotated[str, Form()] = "",
    authorized_by: Annotated[str, Form()] = "",
    quantity: Annotated[str, Form()] = "",
    recipient: Annotated[str, Form()] = "",
    recipient_document: Annotated[str, Form()] = "",
    recipient_address: Annotated[str, Form()] = "",
    sender: Annotated[str, Form()] = "",
    body: Annotated[str, Form()] = "",
    legal_review: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    payload = {
        "operation_type": operation_type, "company_id": company_id, "employee_id": employee_id,
        "effective_date": effective_date, "end_date": end_date, "title": title,
        "reference_code": reference_code, "status": status_value or None, "notes": notes,
        "regular_hours": regular_hours, "overtime_hours": overtime_hours,
        "salary_reference": salary_reference, "monthly_hours": monthly_hours, "multiplier": multiplier,
        "amount": amount, "deduction_period": deduction_period, "payment_method": payment_method,
        "subtype": subtype, "reposo_kind": reposo_kind, "rei_status": rei_status, "rei_checked_on": rei_checked_on,
        "reposo_unpaid_start": reposo_unpaid_start, "reposo_unpaid_end": reposo_unpaid_end,
        "pay_treatment": pay_treatment, "reason": reason, "authorized_by": authorized_by, "quantity": quantity,
        "recipient": recipient, "recipient_document": recipient_document,
        "recipient_address": recipient_address, "sender": sender, "body": body, "legal_review": legal_review,
    }
    company, employee, values = _validated_operation_context(db, user, payload)
    item = _visible_labor_operation(db, user, operation_id) if operation_id else None
    if item and item.operation_type != operation_type:
        if not (operation_type == "reposo" and item.operation_type == "discipline"
                and (operation_to_dict(item).get("payload") or {}).get("subtype") == "Reposo"):
            raise HTTPException(400, "No se puede cambiar el tipo de un registro existente.")
    item = _save_labor_operation(db, user, company, employee, values, item)
    write_audit(db, user, "actualizar" if operation_id else "crear", "operacion_laboral", str(item.id),
                f"{OPERATION_LABELS[operation_type]} · {employee.full_name}")
    db.commit()
    return RedirectResponse(f"/app/calculation-operations?tipo={quote(operation_type)}&{'updated' if operation_id else 'saved'}={item.id}&company_id={company.id}&employee_id={employee.id}", status_code=303)


@app.post("/app/calculation-operations/{operation_id}/status")
def update_calculation_operation_status(
    operation_id: int,
    status_value: Annotated[str, Form(alias="status")],
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = _visible_labor_operation(db, user, operation_id)
    if status_value not in OPERATION_STATUSES.get(item.operation_type, ()):
        raise HTTPException(422, "Estado no válido para este submódulo.")
    item.status = status_value
    write_audit(db, user, "actualizar_estado", "operacion_laboral", str(item.id), status_value)
    db.commit()
    return RedirectResponse(f"/app/calculation-operations?tipo={quote(item.operation_type)}&company_id={item.company_id}&employee_id={item.employee_id}", status_code=303)


@app.post("/app/calculation-operations/{operation_id}/delete")
def delete_calculation_operation(
    operation_id: int,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = _visible_labor_operation(db, user, operation_id)
    if item.status in {"Aprobado", "Descontado", "Enviado"}:
        raise HTTPException(409, "El registro ya fue finalizado. Cambiá su estado a Anulado para conservar la trazabilidad.")
    item.status = "Anulado"
    write_audit(db, user, "anular", "operacion_laboral", str(item.id), item.title)
    db.commit()
    return RedirectResponse(f"/app/calculation-operations?tipo={quote(item.operation_type)}&company_id={item.company_id}&employee_id={item.employee_id}&deleted=1", status_code=303)


@app.post("/app/calculation-operations/{operation_id}/reop-permission")
def prepare_reop_permission(
    operation_id: int,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    operation = _visible_labor_operation(db, user, operation_id, for_update=True)
    permission = reop_permission_data(operation)
    if not permission:
        raise HTTPException(409, "Prepará la comunicación desde un permiso, reposo o licencia aprobado con fechas completas.")
    employee = operation.employee
    if not employee or employee.company_id != operation.company_id:
        raise HTTPException(409, "Revisá el funcionario de la novedad.")
    source_key = f"labor-operation:{operation.id}:reop-permission"
    event = db.scalar(select(ComplianceEvent).where(
        ComplianceEvent.company_id == operation.company_id,
        ComplianceEvent.authority == "REOP",
        ComplianceEvent.source_key == source_key,
    ).with_for_update())
    if event is None:
        event = create_compliance_event(
            db, company_id=operation.company_id, employee_id=employee.id, branch_id=employee.branch_id,
            authority="REOP", event_type="Permiso", event_date=operation.effective_date, due_date=None,
            payload={"reop_permission": permission}, created_by=user.email, source_key=source_key,
        )
        db.flush()
        write_audit(db, user, "crear", "comunicacion_oficial", str(event.id), f"REOP · Permiso · Novedad #{operation.id}")
    elif event.status == "Borrador" and not event.batch_id:
        payload = json_dict(event.payload_json)
        if (event.employee_id, event.branch_id, event.event_date, payload.get("reop_permission")) != (
            employee.id, employee.branch_id, operation.effective_date, permission,
        ):
            event.employee_id = employee.id
            event.branch_id = employee.branch_id
            event.event_date = operation.effective_date
            if event.due_date and event.due_date < event.event_date:
                event.due_date = None
            payload["reop_permission"] = permission
            event.payload_json = json.dumps(payload, ensure_ascii=False)
            write_audit(db, user, "actualizar", "comunicacion_oficial", str(event.id), f"REOP · Novedad #{operation.id}")
    db.commit()
    return RedirectResponse(
        f"/app/compliance?company_id={operation.company_id}&authority=REOP&event_id={event.id}#comunicacion-{event.id}",
        status_code=303,
    )


@app.get("/app/calculation-operations/export.csv")
def export_calculation_operations(
    tipo: str = "hours",
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    if tipo not in OPERATION_TYPES:
        raise HTTPException(404, "Submódulo no encontrado.")
    query = _labor_operation_query(db, user, tipo, company_id, employee_id)
    items = list(db.scalars(query.order_by(LaborOperation.effective_date.desc()).limit(10000)))
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Código", "Empresa", "Funcionario", "Submódulo", "Concepto", "Fecha", "Fecha fin", "Cantidad", "Importe Gs.", "Estado", "Observaciones"])
    for item in items:
        writer.writerow([
            item.reference_code or item.id, item.company.legal_name, item.employee.full_name,
            OPERATION_LABELS[item.operation_type], item.title, item.effective_date.isoformat(),
            item.end_date.isoformat() if item.end_date else "", float(item.quantity) if item.quantity is not None else "",
            item.amount if item.amount is not None else "", item.status, item.notes,
        ])
    filename = f"digit-laboral-{tipo}-{current_paraguay_date().isoformat()}.csv"
    return Response(content="\ufeff" + output.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/app/calculation-operations/{operation_id}/print", response_class=HTMLResponse)
def print_labour_telegram(
    operation_id: int,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    item = _visible_labor_operation(db, user, operation_id)
    if item.operation_type != "telegram":
        raise HTTPException(404, "Solo los telegramas tienen vista imprimible.")
    operation = operation_to_dict(item)
    return render(request, "telegram_print.html", db, user, item=item, operation=operation,
                  company=item.company, employee=item.employee, payload=operation.get("payload") or {})


@app.get("/api/labor-operations")
def api_list_labor_operations(
    tipo: str | None = None,
    company_id: int | None = None,
    employee_id: int | None = None,
    limit: int = 100,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    if tipo and tipo not in OPERATION_TYPES:
        raise HTTPException(422, "Tipo de operación no válido.")
    if limit < 1 or limit > 500:
        raise HTTPException(422, "El límite debe estar entre 1 y 500.")
    query = _labor_operation_query(db, user, tipo, company_id, employee_id)
    items = list(db.scalars(query.order_by(LaborOperation.created_at.desc()).limit(limit)))
    results = []
    for item in items:
        data = operation_to_dict(item)
        data["company_name"] = item.company.legal_name
        data["employee_name"] = item.employee.full_name
        results.append(data)
    return {"items": results, "count": len(results), "limit": limit}


@app.get("/api/labor-operations/{operation_id}")
def api_get_labor_operation(
    operation_id: int,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    item = _visible_labor_operation(db, user, operation_id)
    data = operation_to_dict(item)
    data["company_name"] = item.company.legal_name
    data["employee_name"] = item.employee.full_name
    return data


@app.post("/api/labor-operations", status_code=201)
async def api_create_labor_operation(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(400, "Se esperaba un cuerpo JSON válido.") from None
    company, employee, values = _validated_operation_context(db, user, payload)
    item = _save_labor_operation(db, user, company, employee, values)
    write_audit(db, user, "crear_api", "operacion_laboral", str(item.id), item.title)
    db.commit()
    db.refresh(item)
    result = operation_to_dict(item)
    result["company_name"] = company.legal_name
    result["employee_name"] = employee.full_name
    return JSONResponse(result, status_code=201)


@app.patch("/api/labor-operations/{operation_id}")
async def api_update_labor_operation(
    operation_id: int,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = _visible_labor_operation(db, user, operation_id)
    try:
        incoming = await request.json()
    except Exception:
        raise HTTPException(400, "Se esperaba un cuerpo JSON válido.") from None
    if not isinstance(incoming, dict):
        raise HTTPException(422, "El cuerpo debe ser un objeto JSON.")
    payload = _operation_payload_from_model(item)
    payload.update(incoming)
    payload["operation_type"] = item.operation_type
    company, employee, values = _validated_operation_context(db, user, payload)
    item = _save_labor_operation(db, user, company, employee, values, item)
    write_audit(db, user, "actualizar_api", "operacion_laboral", str(item.id), item.title)
    db.commit()
    db.refresh(item)
    result = operation_to_dict(item)
    result["company_name"] = company.legal_name
    result["employee_name"] = employee.full_name
    return result


@app.delete("/api/labor-operations/{operation_id}", status_code=204)
def api_delete_labor_operation(
    operation_id: int,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = _visible_labor_operation(db, user, operation_id)
    if item.status in {"Aprobado", "Descontado", "Enviado"}:
        raise HTTPException(409, "El registro ya fue finalizado; anulalo para conservar trazabilidad.")
    item.status = "Anulado"
    write_audit(db, user, "anular_api", "operacion_laboral", str(item.id), item.title)
    db.commit()
    return Response(status_code=204)


@app.get("/app/employee-history", response_class=HTMLResponse)
def employee_history_page(
    request: Request,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    q: str = "",
    page: int = 1,
    calc_page: int = 1,
    vac_page: int = 1,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    selected_company, selected_employee = default_labor_context(
        request, db, user, company_ids, company_id, employee_id
    )
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request) if company_ids else []
    query = select(Employee).where(Employee.company_id.in_(company_ids)) if company_ids else select(Employee).where(False)
    if selected_company:
        query = query.where(Employee.company_id == selected_company)
    term = q.strip()[:120]
    if term:
        query = query.where(or_(Employee.full_name.icontains(term, autoescape=True), Employee.document_number.icontains(term, autoescape=True),
                               func.cast(Employee.employee_code, String).contains(term, autoescape=True)))
    employees = seed_choices(db, query.order_by(Employee.full_name, Employee.id), Employee, request=request)
    selected = db.get(Employee, selected_employee) if selected_employee else None
    if selected and selected.company_id not in company_ids:
        raise HTTPException(404, "Funcionario no encontrado.")
    if selected and selected_company and selected.company_id != selected_company:
        raise HTTPException(400, "El funcionario no pertenece a la empresa seleccionada.")
    history = {}
    directory, directory_pager = [], None
    related_records = []
    today = current_paraguay_date()
    current_salary = 0
    if not selected:
        directory_pager = Pagination("/app/employee-history",
            db.scalar(select(func.count()).select_from(query.subquery())) or 0,
            page, 50, {"company_id": selected_company, "q": term})
        directory = list(db.scalars(query.options(selectinload(Employee.company))
            .order_by(Employee.full_name, Employee.id).offset(directory_pager.offset).limit(directory_pager.page_size)))
    if selected:
        trace_filters = history_filter_params(request.query_params)
        from .employee_company_change_routes import related_employers
        related_records = related_employers(db, user, selected)
        current_salary = salary_at(db, selected, today)
        history = {
            "events": list(db.scalars(select(EmployeeEvent).where(
                EmployeeEvent.employee_id == selected.id,
                EmployeeEvent.event_type.notin_([LEGACY_NOTICE_EVENT_TYPE, LEGACY_VACATION_EVENT_TYPE, LEGACY_MOV_EVENT_TYPE, LEGACY_LIQ_EVENT_TYPE]),
            ).order_by(EmployeeEvent.effective_date.desc(), EmployeeEvent.created_at.desc()).limit(100))),
            "salary_history": list(db.scalars(select(SalaryHistory).where(SalaryHistory.employee_id == selected.id).order_by(SalaryHistory.effective_from.desc()).limit(100))),
            "calculation_feed": calculation_history_page(
                db, company_ids, company_id=selected.company_id, employee_id=selected.id, page=calc_page, page_size=40,
                include_center_calculations=True, include_mov_salary=True, include_liq_settlement=True, **trace_filters,
            ),
            "operations": list(db.scalars(select(LaborOperation).where(LaborOperation.employee_id == selected.id, LaborOperation.company_id == selected.company_id).order_by(LaborOperation.effective_date.desc(), LaborOperation.id.desc()).limit(100))),
            "vacation_feed": vacation_history_page(
                db, company_ids, company_id=selected.company_id, employee_id=selected.id, page=vac_page, page_size=40,
            ),
            "aguinaldos": list(db.scalars(select(Aguinaldo).where(Aguinaldo.employee_id == selected.id).order_by(Aguinaldo.year.desc()).limit(100))),
            "medical_exams": (
                list(db.scalars(select(MedicalExam).where(MedicalExam.employee_id == selected.id).order_by(MedicalExam.exam_date.desc()).limit(100)))
                if user.role in {"administrador", "contador"} else []
            ),
            "payroll_lines": list(db.scalars(select(PayrollLine).join(Payroll).where(PayrollLine.employee_id == selected.id, Payroll.company_id == selected.company_id).options(selectinload(PayrollLine.payroll)).order_by(Payroll.period.desc(), PayrollLine.id.desc()).limit(100))),
        }
        history["event_detail_overrides"] = {}
        # Reuse the current legajo's records; never merge other employers by CI.
        history["documents"] = db.execute(select(Document.id, Document.title, Document.category,
            Document.original_name, Document.created_at).where(Document.company_id == selected.company_id,
            Document.employee_id == selected.id).order_by(Document.created_at.desc(), Document.id.desc()).limit(30)).all()
        history["certificates"] = db.execute(select(GeneratedCertificate.id, GeneratedCertificate.title,
            GeneratedCertificate.issue_date, GeneratedCertificate.status).where(GeneratedCertificate.company_id == selected.company_id,
            GeneratedCertificate.employee_id == selected.id).order_by(GeneratedCertificate.issue_date.desc(), GeneratedCertificate.id.desc()).limit(30)).all()
        history["exits"] = db.execute(select(EmployeeExit.id, EmployeeExit.effective_date, EmployeeExit.reason,
            EmployeeExit.status).where(EmployeeExit.company_id == selected.company_id,
            EmployeeExit.employee_id == selected.id).order_by(EmployeeExit.effective_date.desc(), EmployeeExit.id.desc()).limit(30)).all()
        # Changes are displayed as a relative amount, not a reconstruction of DOS wages.
        chart = sorted(history["salary_history"], key=lambda row: (row.effective_from, row.id))[-12:]
        max_salary = max([int(row.new_salary or 0) for row in chart] + [1])
        history["salary_chart"] = [{"date": row.effective_from, "amount": row.new_salary,
            "width": round(max(0, row.new_salary or 0) * 100 / max_salary, 1),
            "future": row.effective_from > today} for row in chart]
        history["advance_rows"] = db.execute(select(LaborOperation.id, LaborOperation.effective_date,
            LaborOperation.amount, LaborOperation.status, LaborOperation.title).where(
            LaborOperation.company_id == selected.company_id, LaborOperation.employee_id == selected.id,
            LaborOperation.operation_type == "advance").order_by(LaborOperation.effective_date.desc(), LaborOperation.id.desc()).limit(30)).all()
        history["timeline"] = history["events"][:20]
        history["calc_query"] = urlencode({"company_id": selected.company_id, "employee_id": selected.id, "vac_page": history["vacation_feed"]["page"], **trace_filters})
        history["vac_query"] = urlencode({"company_id": selected.company_id, "employee_id": selected.id, "calc_page": history["calculation_feed"]["page"], **trace_filters})
    return render(request, "employee_history.html", db, user, companies=companies, employees=employees,
                  selected_company=selected_company, selected_employee=selected.id if selected else None,
                  current_salary=current_salary, today=today, related_records=related_records,
                  directory=directory, directory_pager=directory_pager,
                  selected=selected, history=history, search_term=term, format_gs=format_gs)


@app.get("/app/documents", response_class=HTMLResponse)
def documents_page(
    request: Request,
    company_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    selected_company_id, selected_employee_id = default_labor_context(
        request, db, user, company_ids, company_id, employee_id
    )
    company_query = select(Company).where(Company.id.in_(company_ids)) if company_ids else select(Company).where(False)
    employee_query = select(Employee).where(Employee.company_id.in_(company_ids)) if company_ids else select(Employee).where(False)
    document_query = select(Document).where(Document.company_id.in_(company_ids)) if company_ids else select(Document).where(False)
    if selected_company_id:
        company_query = company_query.where(Company.id == selected_company_id)
        employee_query = employee_query.where(Employee.company_id == selected_company_id)
        document_query = document_query.where(Document.company_id == selected_company_id)
    if selected_employee_id:
        document_query = document_query.where(
            or_(Document.employee_id == selected_employee_id, Document.employee_id.is_(None))
        )
    companies = seed_choices(db, company_query.order_by(Company.legal_name), Company, request=request)
    employees = seed_choices(db, employee_query.order_by(Employee.full_name), Employee, request=request)
    documents = list(db.scalars(document_query.order_by(Document.created_at.desc())))
    filter_employees = seed_choices(db, select(Employee).where(Employee.company_id.in_(company_ids)).order_by(Employee.full_name), Employee, request=request) if company_ids else []
    all_companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name), Company, request=request) if company_ids else []
    return render(request, "documents.html", db, user, companies=all_companies, employees=employees,
                  filter_employees=filter_employees, documents=documents,
                  selected_company_id=selected_company_id, selected_employee_id=selected_employee_id)


@app.post("/app/documents")
async def upload_document(
    request: Request,
    company_id: Annotated[int, Form()],
    title: Annotated[str, Form()],
    category: Annotated[str, Form()] = "General",
    employee_id: Annotated[int | None, Form()] = None,
    file: UploadFile = File(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_allowed(db, user, company_id)
    if file.content_type not in ALLOWED_UPLOAD_TYPES:
        raise HTTPException(400, "Formato no permitido.")
    content = await file.read(MAX_UPLOAD_SIZE + 1)
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(413, "El archivo supera 10 MB.")
    if employee_id:
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id != company_id:
            raise HTTPException(400, "Funcionario inválido.")
    original = safe_filename(file.filename or "archivo")
    stored = f"documents/{company_id}/{uuid.uuid4().hex}_{original}"
    storage.put(stored, content, file.content_type or "application/octet-stream")
    document = Document(
        company_id=company_id,
        employee_id=employee_id or None,
        category=category.strip(),
        title=title.strip(),
        stored_name=stored,
        original_name=original,
        content_type=file.content_type or "application/octet-stream",
        # Keep new local uploads recoverable if the deployment filesystem is replaced.
        content_bytes=content if settings.storage_backend == "local" else None,
        uploaded_by=user.email,
    )
    db.add(document)
    db.flush()
    write_audit(db, user, "subir", "documento", str(document.id), original)
    db.commit()
    return RedirectResponse("/app/documents", status_code=303)


@app.get("/app/documents/{document_id}/download")
def download_document(document_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    document = db.get(Document, document_id)
    if not document or document.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if document.content_bytes is not None:
        # Official certificate originals use PostgreSQL as a durable fallback when
        # the deployment's local filesystem is ephemeral.
        content = bytes(document.content_bytes)
    elif storage.exists(document.stored_name):
        content = storage.get(document.stored_name)
    else:
        legacy = UPLOAD_DIR / document.stored_name
        if not legacy.exists():
            raise HTTPException(404, "Archivo no disponible.")
        content = legacy.read_bytes()
    write_audit(db, user, "descargar", "documento", str(document.id), document.original_name)
    db.commit()
    return StreamingResponse(io.BytesIO(content), media_type=document.content_type, headers={"Content-Disposition": f'attachment; filename="{document.original_name}"'})


@app.get("/app/security", response_class=HTMLResponse)
def security_page(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    security = get_or_create_security(db, user)
    pending_secret = request.session.get("pending_totp_secret", "")
    recent_events = list(db.scalars(select(SecurityEvent).where(SecurityEvent.user_id == user.id).order_by(SecurityEvent.created_at.desc()).limit(25)))
    db.commit()
    return render(request, "security.html", db, user, security=security, pending_secret=pending_secret, recent_events=recent_events)


@app.post("/app/security/2fa/start")
def security_2fa_start(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    security = get_or_create_security(db, user)
    if security.totp_enabled:
        return RedirectResponse("/app/security?already=1", status_code=303)
    request.session["pending_totp_secret"] = build_totp_secret()
    return RedirectResponse("/app/security?setup=1", status_code=303)


@app.get("/app/security/2fa/qr")
def security_2fa_qr(request: Request, user: User = Depends(require_user)):
    secret = request.session.get("pending_totp_secret", "")
    if not secret:
        raise HTTPException(404)
    return Response(build_totp_qr_svg(user, secret), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@app.post("/app/security/2fa/confirm")
def security_2fa_confirm(
    request: Request, code: Annotated[str, Form()], user: User = Depends(require_user), db: Session = Depends(get_db),
):
    secret = request.session.get("pending_totp_secret", "")
    if security_rate_limited(
        db, request, event_types=("activar_2fa",), limit=10, minutes=15, failures_only=True
    ):
        return RedirectResponse("/app/security?invalid_code=1", status_code=303)
    if not secret or not verify_totp(secret, code):
        write_security_event(db, request, "activar_2fa", False, user=user, detail="Código de activación TOTP inválido")
        db.commit()
        return RedirectResponse("/app/security?invalid_code=1", status_code=303)
    security = get_or_create_security(db, user)
    security.totp_secret = secret
    security.totp_enabled = True
    security.session_version += 1
    request.session["security_version"] = security.session_version
    request.session.pop("pending_totp_secret", None)
    write_audit(db, user, "activar", "doble_factor", str(user.id))
    write_security_event(db, request, "activar_2fa", True, user=user)
    db.commit()
    return RedirectResponse("/app/security?enabled=1", status_code=303)


@app.post("/app/security/2fa/disable")
def security_2fa_disable(
    request: Request, password: Annotated[str, Form()], code: Annotated[str, Form()],
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    if security_rate_limited(
        db, request, event_types=("desactivar_2fa",), limit=10, minutes=15, failures_only=True
    ):
        return RedirectResponse("/app/security?disable_error=1", status_code=303)
    security = get_or_create_security(db, user)
    if not verify_password(password, user.password_hash) or not verify_totp(security.totp_secret, code):
        write_security_event(db, request, "desactivar_2fa", False, user=user, detail="Contraseña o código TOTP incorrecto")
        db.commit()
        return RedirectResponse("/app/security?disable_error=1", status_code=303)
    security.totp_enabled = False
    security.totp_secret = ""
    security.session_version += 1
    request.session["security_version"] = security.session_version
    write_audit(db, user, "desactivar", "doble_factor", str(user.id))
    write_security_event(db, request, "desactivar_2fa", True, user=user)
    db.commit()
    return RedirectResponse("/app/security?disabled=1", status_code=303)


@app.post("/app/security/password")
def security_change_password(
    request: Request, current_password: Annotated[str, Form()], new_password: Annotated[str, Form()],
    new_password_confirm: Annotated[str, Form()], user: User = Depends(require_user), db: Session = Depends(get_db),
):
    if security_rate_limited(
        db, request, event_types=("cambio_contrasena",), limit=10, minutes=15, failures_only=True
    ):
        return RedirectResponse("/app/security?password_error=current", status_code=303)
    if not verify_password(current_password, user.password_hash):
        write_security_event(db, request, "cambio_contrasena", False, user=user, detail="Contraseña actual incorrecta")
        db.commit()
        return RedirectResponse("/app/security?password_error=current", status_code=303)
    if new_password != new_password_confirm:
        return RedirectResponse("/app/security?password_error=match", status_code=303)
    error = password_strength_error(new_password)
    if error:
        return RedirectResponse(f"/app/security?password_error={quote(error)}", status_code=303)
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    security = get_or_create_security(db, user)
    security.password_changed_at = datetime.now(UTC)
    security.session_version += 1
    request.session["security_version"] = security.session_version
    write_audit(db, user, "cambiar", "contrasena", str(user.id))
    write_security_event(db, request, "cambio_contrasena", True, user=user)
    db.commit()
    return RedirectResponse("/app/security?password_changed=1", status_code=303)


@app.post("/app/security/logout-all")
def security_logout_all(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    security = get_or_create_security(db, user)
    security.session_version += 1
    write_audit(db, user, "cerrar", "todas_sesiones", str(user.id))
    write_security_event(db, request, "cerrar_todas_sesiones", True, user=user)
    db.commit()
    request.session.clear()
    return RedirectResponse("/login?logged_out_all=1", status_code=303)


@app.get("/app/users", response_class=HTMLResponse)
def users_page(request: Request, user: User = Depends(require_roles("administrador")), db: Session = Depends(get_db)):
    users = list(db.scalars(select(User).where(User.studio_id == user.studio_id).order_by(User.full_name)))
    companies = seed_choices(db, select(Company).where(Company.studio_id == user.studio_id).order_by(Company.legal_name), Company, request=request)
    securities = list(db.scalars(select(UserSecurity).where(UserSecurity.user_id.in_([item.id for item in users])))) if users else []
    security_by_user = {item.user_id: item for item in securities}
    return render(request, "users.html", db, user, users=users, companies=companies, security_by_user=security_by_user)


@app.post("/app/users")
def create_user(
    full_name: Annotated[str, Form()],
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
    role: Annotated[str, Form()],
    company_id: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador")),
    db: Session = Depends(get_db),
):
    parsed_company_id = optional_int(company_id, field="empresa vinculada")
    full_name = clean_text(full_name, max_length=160, required=True, field="nombre completo")
    email = clean_text(email, max_length=180, required=True, field="correo").lower()
    strength_error = password_strength_error(password)
    if strength_error:
        return RedirectResponse(f"/app/users?password_error={quote(strength_error)}", status_code=303)
    if role not in {"administrador", "contador", "auxiliar", "empresa", "abogado"}:
        return RedirectResponse("/app/users?role_error=1", status_code=303)
    if role == "empresa" and not parsed_company_id:
        return RedirectResponse("/app/users?company_required=1", status_code=303)
    if parsed_company_id:
        company_allowed(db, user, parsed_company_id)
    item = User(studio_id=user.studio_id, company_id=parsed_company_id if role == "empresa" else None, full_name=full_name, email=email, password_hash=hash_password(password), role=role, must_change_password=True)
    db.add(item)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return RedirectResponse("/app/users?duplicate=1", status_code=303)
    get_or_create_security(db, item)
    write_audit(db, user, "crear", "usuario", str(item.id), item.email)
    db.commit()
    return RedirectResponse("/app/users", status_code=303)


@app.post("/app/users/{user_id}/toggle")
def toggle_user(user_id: int, user: User = Depends(require_roles("administrador")), db: Session = Depends(get_db)):
    item = db.get(User, user_id)
    if not item or item.studio_id != user.studio_id or item.id == user.id:
        raise HTTPException(400)
    item.active = not item.active
    write_audit(db, user, "activar" if item.active else "desactivar", "usuario", str(item.id), item.email)
    security = get_or_create_security(db, item)
    security.session_version += 1
    db.commit()
    return RedirectResponse("/app/users", status_code=303)


@app.post("/app/users/{user_id}/logout-all")
def admin_logout_user_sessions(user_id: int, user: User = Depends(require_roles("administrador")), db: Session = Depends(get_db)):
    item = db.get(User, user_id)
    if not item or item.studio_id != user.studio_id:
        raise HTTPException(404)
    security = get_or_create_security(db, item)
    security.session_version += 1
    write_audit(db, user, "cerrar", "sesiones_usuario", str(item.id), item.email)
    db.commit()
    return RedirectResponse("/app/users?logout_all=1", status_code=303)


@app.post("/app/users/{user_id}/reset-2fa")
def admin_reset_user_2fa(user_id: int, user: User = Depends(require_roles("administrador")), db: Session = Depends(get_db)):
    item = db.get(User, user_id)
    if not item or item.studio_id != user.studio_id:
        raise HTTPException(404)
    security = get_or_create_security(db, item)
    security.totp_enabled = False
    security.totp_secret = ""
    security.session_version += 1
    write_audit(db, user, "restablecer", "doble_factor", str(item.id), item.email)
    db.commit()
    return RedirectResponse("/app/users?reset_2fa=1", status_code=303)


def _labor_hierarchy(article: LaborArticle) -> dict[str, str]:
    codes = (article.category or "").split("|")
    names = (article.heading or "").split("|")
    codes += [""] * (3 - len(codes))
    names += [""] * (3 - len(names))
    return {
        "book_code": codes[0], "title_code": codes[1], "chapter_code": codes[2],
        "book_name": names[0], "title_name": names[1], "chapter_name": names[2],
    }


def _labor_article_view(article: LaborArticle) -> dict:
    hierarchy = _labor_hierarchy(article)
    status_norm = normalize_search(article.content_status)
    return {
        "id": article.id, "number": article.article_number, "body": article.body,
        "law_number": article.law_number, "content_status": article.content_status,
        "amendment_note": article.amendment_note, "source_name": article.source_name,
        "source_url": article.source_url, "reviewed_at": article.reviewed_at,
        "is_repealed": "derogad" in status_norm,
        "is_modified": "modific" in status_norm or "derogacion parcial" in status_norm,
        "heading": hierarchy["chapter_name"] or hierarchy["title_name"] or hierarchy["book_name"],
        **hierarchy,
    }


def _labor_outline(items: list[dict]) -> list[dict]:
    books: OrderedDict[str, dict] = OrderedDict()
    for item in items:
        number = item["number"]
        book = books.setdefault(item["book_code"] or "SIN LIBRO", {
            "code": item["book_code"], "name": item["book_name"] or "Disposiciones sin clasificación",
            "count": 0, "titles": OrderedDict(), "start_number": number, "end_number": number,
        })
        book["count"] += 1
        book["end_number"] = number
        title = book["titles"].setdefault(item["title_code"] or "SIN TITULO", {
            "code": item["title_code"], "name": item["title_name"] or "Sin título",
            "count": 0, "chapters": OrderedDict(), "start_number": number, "end_number": number,
        })
        title["count"] += 1
        title["end_number"] = number
        chapter = title["chapters"].setdefault(item["chapter_code"] or "SIN CAPITULO", {
            "code": item["chapter_code"], "name": item["chapter_name"] or "Sin capítulo", "count": 0,
            "start_number": number, "end_number": number,
        })
        chapter["count"] += 1
        chapter["end_number"] = number
    result = []
    for book in books.values():
        book["titles"] = [{**title, "chapters": list(title["chapters"].values())} for title in book["titles"].values()]
        result.append(book)
    return result



@app.get("/app/compliance", response_class=HTMLResponse)
def compliance_page(
    request: Request,
    company_id: OptionalQueryId = None,
    authority: str = "",
    tab: str = "communications",
    status: str = "",
    category: str = "",
    prepare: str = "",
    event_id: OptionalQueryId = None,
    batch_id: OptionalQueryId = None,
    employee_id: OptionalQueryId = None,
    year: int | None = None,
    page: int = 1,
    page_size: int = 25,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    companies = seed_choices(
        db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name, Company.id),
        Company, request=request,
    ) if company_ids else []
    company = company_allowed(db, user, company_id) if company_id else (companies[0] if companies else None)
    authority = authority.upper()
    authority = authority if authority in OFFICIAL_PORTALS else ""
    tab = tab if tab in {"communications", "profiles", "batches", "controls"} else "communications"
    page_size = normalize_page_size(page_size, default=25)
    today = current_paraguay_date()

    context = {
        "companies": companies,
        "selected_company": company,
        "authority_filter": authority,
        "active_tab": tab,
        "today": today,
        "official_sources": OFFICIAL_SOURCES,
        "official_portals": OFFICIAL_PORTALS,
        "compliance_dual_approval": settings.compliance_dual_approval,
        "report_year": year if year is not None and 2000 <= year <= today.year else today.year - 1,
    }
    if not company:
        return render(request, "compliance.html", db, user, **context)

    company_profile = db.scalar(select(CompanyComplianceProfile).where(CompanyComplianceProfile.company_id == company.id))
    event_scope = ComplianceEvent.company_id == company.id
    # Calculate dates for legacy and new drafts without changing source documents.
    schedule = {}
    pending_types = Counter()
    late, soon, undated = [], [], []
    for row, estimate in projected(db, event_scope, ComplianceEvent.status.in_(PENDING_COMPLIANCE_STATUSES)):
        schedule[row.id] = estimate
        pending_types[row.authority, row.event_type] += 1
        if authority and row.authority != authority:
            continue
        if estimate.due is None:
            undated.append(row.id)
        elif estimate.due < today:
            late.append(row.id)
        elif estimate.due <= today + timedelta(days=7):
            soon.append(row.id)
    is_overdue = ComplianceEvent.id.in_(late)
    context.update(deadlines=schedule, soon_count=len(soon), undated_count=len(undated),
                   default_company=not company_id and len(company_ids) > 1)
    if not company_id and user.role in {"administrador", "contador", "auxiliar"}:
        from .compliance_overview import studio_overview
        context["studio_overview"] = studio_overview(db, company_ids, today)
    totals = db.execute(
        select(
            ComplianceEvent.authority, ComplianceEvent.status, func.count(),
        ).where(event_scope).group_by(ComplianceEvent.authority, ComplianceEvent.status)
    ).all()
    scoped_totals = [row for row in totals if not authority or row.authority == authority]
    context.update(
        company_profile=company_profile,
        profile_issues={system: company_profile_issues(company, company_profile, system) for system in OFFICIAL_PORTALS},
        ready_counts={system: sum(row[2] for row in totals if row.authority == system and row.status == "Validado")
                      for system in OFFICIAL_PORTALS},
        pending=sum(row[2] for row in scoped_totals if row.status in PENDING_COMPLIANCE_STATUSES),
        overdue=len(late),
        review_count=sum(row[2] for row in scoped_totals if row.status in {"Observado", "Rechazado"}),
    )
    pager_filters = {"company_id": company.id, "authority": authority, "tab": tab}

    if tab == "communications":
        status_options = ("Pendientes", "Vencidas", "Próximas", "Revisar fecha", "Alertas", "Por corregir", *COMPLIANCE_STATUS_TRANSITIONS)
        status = status if status in status_options else ""
        filters = [event_scope]
        if authority:
            filters.append(ComplianceEvent.authority == authority)
        groups = COMMUNICATION_GROUPS.get(authority, {})
        category = category if category in groups else ""
        if category:
            filters.append(ComplianceEvent.event_type.in_(groups[category][1]))
        if prepare not in SCHEMAS.get(authority, {}) or user.role not in {"administrador", "contador", "auxiliar"}:
            prepare = ""
        if event_id:
            filters.append(ComplianceEvent.id == event_id)
        if status == "Vencidas":
            filters.append(is_overdue)
        elif status == "Próximas":
            filters.append(ComplianceEvent.id.in_(soon))
        elif status == "Revisar fecha":
            filters.append(ComplianceEvent.id.in_(undated))
        elif status == "Alertas":
            filters.append(ComplianceEvent.id.in_(late + soon + undated))
        elif status == "Pendientes":
            filters.append(ComplianceEvent.status.in_(PENDING_COMPLIANCE_STATUSES))
        elif status == "Por corregir":
            filters.append(ComplianceEvent.status.in_(("Observado", "Rechazado")))
        elif status:
            filters.append(ComplianceEvent.status == status)
        pager = Pagination("/app/compliance", db.scalar(select(func.count()).where(*filters)), page, page_size, {
            **pager_filters, "status": status, "event_id": event_id, "category": category,
        })
        events = list(db.scalars(
            select(ComplianceEvent).where(*filters)
            .options(selectinload(ComplianceEvent.employee), selectinload(ComplianceEvent.branch))
            .order_by(case((is_overdue, 0), (ComplianceEvent.id.in_(soon), 1),
                           (ComplianceEvent.id.in_(undated), 2), else_=3),
                      ComplianceEvent.created_at.desc(), ComplianceEvent.id.desc())
            .limit(pager.page_size).offset(pager.offset)
        ))
        event_ids = [event.id for event in events]
        event_data = {event.id: json_dict(event.payload_json) for event in events}
        permission_issues = {
            event.id: reop_permission_source_issue(db, event)
            for event in events if event.status in {"Borrador", "Validado"}
        }
        last_batch_ids = dict(db.execute(
            select(IntegrationBatchItem.compliance_event_id, func.max(IntegrationBatchItem.batch_id))
            .join(IntegrationBatch, IntegrationBatch.id == IntegrationBatchItem.batch_id)
            .where(IntegrationBatch.company_id == company.id, IntegrationBatchItem.compliance_event_id.in_(event_ids))
            .group_by(IntegrationBatchItem.compliance_event_id)
        ).all()) if event_ids else {}
        employee_options = seed_choices(db, select(Employee).where(
            Employee.company_id == company.id, Employee.status != "Archivado",
        ).order_by(case((Employee.status == "Activo", 0), else_=1), Employee.full_name, Employee.id), Employee)
        if (user.role in {"administrador", "contador"} and not event_id and authority != "REOP"
                and category in {"", "declaracion"}
                and status in {"", "Pendientes", "Revisar fecha", "Alertas", "Borrador"}):
            from .compliance_overview import rei_groups
            context["rei_groups"] = rei_groups(db, company.id)
        context.update(
            communication_groups=COMMUNICATION_GROUPS, category_filter=category, prepare_type=prepare,
            category_counts={
                system: {key: sum(pending_types[system, kind] for kind in kinds)
                         for key, (_, kinds) in options.items()}
                for system, options in COMMUNICATION_GROUPS.items()
            },
            communication_schemas=SCHEMAS, establishment_types=sorted(ESTABLISHMENTS),
            communication_help=COMMUNICATION_HELP,
            event_specs={e.id: event_schema(e, event_data[e.id]) for e in events},
            structured={e.id: stored_fields(e, event_data[e.id]) for e in events},
            required_issues={e.id: validation_issue(e, e.employee) for e in events
                             if e.status in {"Borrador", "Validado"}},
            events=events, event_data=event_data, reop_permissions_portal=REOP_PERMISSIONS_PORTAL,
            permission_issues=permission_issues,
            pager=pager, status_filter=status, status_options=status_options, employee_options=employee_options,
            rei_event_types=sorted(REI_EVENT_TYPES), reop_event_types=sorted(REOP_EVENT_TYPES),
            compliance_status_transitions=COMPLIANCE_STATUS_TRANSITIONS,
            pending_statuses=PENDING_COMPLIANCE_STATUSES,
            selected_event_id=event_id,
            last_batch_ids=last_batch_ids,
        )
    elif tab == "profiles":
        branches = list(db.scalars(select(Branch).where(Branch.company_id == company.id).order_by(Branch.name)))
        branch_profiles = {
            profile.branch_id: profile for profile in db.scalars(select(BranchComplianceProfile)
                .join(Branch, Branch.id == BranchComplianceProfile.branch_id).where(Branch.company_id == company.id))
        }
        employee_scope = Employee.company_id == company.id
        employee_query = select(Employee).where(employee_scope).order_by(Employee.full_name, Employee.id)
        employee_options = seed_choices(db, employee_query.where(Employee.status == "Activo"), Employee, request=request)
        employee_filter = next((employee for employee in employee_options if employee.id == employee_id), None)
        if employee_id is not None and not employee_filter:
            raise HTTPException(404, "El funcionario activo no pertenece a la empresa seleccionada.")
        if employee_filter:
            employee_scope &= Employee.id == employee_filter.id
        pager = Pagination("/app/compliance", db.scalar(select(func.count()).where(employee_scope)), page, page_size, {
            **pager_filters, "employee_id": employee_id,
        })
        employees = list(db.scalars(employee_query.where(employee_scope).limit(pager.page_size).offset(pager.offset)))
        employee_profiles = {
            profile.employee_id: profile for profile in db.scalars(select(EmployeeComplianceProfile).where(
                EmployeeComplianceProfile.employee_id.in_([employee.id for employee in employees])
            ))
        } if employees else {}
        context.update(
            branches=branches, branch_profiles=branch_profiles, employees=employees, employee_profiles=employee_profiles,
            employee_options=employee_options, employee_filter=employee_filter, pager=pager,
        )
    elif tab == "batches":
        status = status if status in INTEGRATION_BATCH_STATUS_TRANSITIONS else ""
        filters = [IntegrationBatch.company_id == company.id]
        if authority:
            filters.append(IntegrationBatch.authority == authority)
        if status:
            filters.append(IntegrationBatch.status == status)
        if batch_id:
            filters.append(IntegrationBatch.id == batch_id)
        pager = Pagination("/app/compliance", db.scalar(select(func.count()).where(*filters)), page, page_size, {
            **pager_filters, "status": status, "batch_id": batch_id,
        })
        rows = db.execute(
            select(IntegrationBatch, IntegrationBatch.receipt_bytes.is_not(None)).where(*filters)
            .options(defer(IntegrationBatch.file_bytes), defer(IntegrationBatch.receipt_bytes))
            .order_by(IntegrationBatch.created_at.desc(), IntegrationBatch.id.desc())
            .limit(pager.page_size).offset(pager.offset)
        ).all()
        batches = [batch for batch, _ in rows]
        batch_ids = [batch.id for batch in batches]
        legacy_receipts = set(db.scalars(select(ComplianceEvent.batch_id).where(
            ComplianceEvent.company_id == company.id, ComplianceEvent.batch_id.in_(batch_ids),
            ComplianceEvent.receipt_storage_key != "",
        ))) if batch_ids else set()
        batch_receipts = {
            batch.id for batch, stored in rows
            if stored or batch.receipt_storage_key or batch.id in legacy_receipts
        }
        from .reop_month import import_observed
        context["check_imports"] = {
            b.id for b in batches if b.authority == "REOP" and b.status == "Generado"
            and b.batch_type == "Importación de salarios"
            and ((details := json_dict(b.payload_json)).get("assistant_import_observed")
                 or import_observed(details.get("assistant_progress")))
        }
        salary_retry_urls = {}
        for batch in batches:
            if batch.batch_type != "Importación de salarios" or batch.status not in {"Observado", "Rechazado"}:
                continue
            payload = json_dict(batch.payload_json)
            params = {
                "company_id": company.id, "period": batch.period, "authority": batch.authority,
                "employee_id": payload.get("employee_scope_id"), "source_type": payload.get("source_type"),
                **{key: payload.get(key) for key in ("payment_code", "other_category", "name_order", "rei_category")},
            }
            salary_retry_urls[batch.id] = "/app/compliance/salary-import?" + urlencode({
                key: value for key, value in params.items() if value
            })
        context.update(
            batches=batches, batch_receipts=batch_receipts, selected_batch_id=batch_id,
            salary_retry_urls=salary_retry_urls,
            pager=pager, status_filter=status, status_options=tuple(INTEGRATION_BATCH_STATUS_TRANSITIONS),
            integration_batch_transitions=INTEGRATION_BATCH_STATUS_TRANSITIONS,
        )
    return render(request, "compliance.html", db, user, **context)


@app.post("/app/compliance/company-profile")
def update_company_compliance_profile(
    company_id: Annotated[int, Form()],
    department: Annotated[str, Form()] = "",
    district: Annotated[str, Form()] = "",
    locality: Annotated[str, Form()] = "",
    economic_activity: Annotated[str, Form()] = "",
    activity_code: Annotated[str, Form()] = "",
    establishment_type: Annotated[str, Form()] = "Matriz",
    legal_representative_document: Annotated[str, Form()] = "",
    rei_status: Annotated[str, Form()] = "Pendiente",
    reop_status: Annotated[str, Form()] = "Pendiente",
    notes: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    profile = db.scalar(select(CompanyComplianceProfile).where(CompanyComplianceProfile.company_id == company.id))
    if not profile:
        profile = CompanyComplianceProfile(company_id=company.id)
        db.add(profile)
    profile.department = clean_text(department, max_length=100)
    profile.district = clean_text(district, max_length=100)
    profile.locality = clean_text(locality, max_length=120)
    profile.economic_activity = clean_text(economic_activity, max_length=220)
    profile.activity_code = clean_text(activity_code, max_length=60)
    profile.establishment_type = establishment_type if establishment_type in {"Matriz", "Sucursal"} else "Matriz"
    profile.legal_representative_document = clean_text(legal_representative_document, max_length=40)
    profile.rei_status = rei_status if rei_status in {"Pendiente", "Verificado", "Observado"} else "Pendiente"
    profile.reop_status = reop_status if reop_status in {"Pendiente", "Verificado", "Observado"} else "Pendiente"
    profile.notes = clean_text(notes, max_length=2000)
    if profile.rei_status == "Verificado":
        profile.rei_last_verified_at = datetime.now(UTC)
    if profile.reop_status == "Verificado":
        profile.reop_last_verified_at = datetime.now(UTC)
    write_audit(db, user, "actualizar", "perfil_cumplimiento_empresa", str(company.id))
    db.commit()
    return RedirectResponse(f"/app/compliance?company_id={company.id}&tab=profiles&saved=company", status_code=303)


@app.post("/app/compliance/branch-profile")
def update_branch_compliance_profile(
    company_id: Annotated[int, Form()],
    branch_id: Annotated[int, Form()],
    ips_employer_number: Annotated[str, Form()] = "",
    mtess_employer_number: Annotated[str, Form()] = "",
    department: Annotated[str, Form()] = "",
    district: Annotated[str, Form()] = "",
    locality: Annotated[str, Form()] = "",
    economic_activity: Annotated[str, Form()] = "",
    activity_code: Annotated[str, Form()] = "",
    establishment_type: Annotated[str, Form()] = "Sucursal",
    rei_status: Annotated[str, Form()] = "Pendiente",
    reop_status: Annotated[str, Form()] = "Pendiente",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    branch = db.get(Branch, branch_id)
    if not branch or branch.company_id != company.id:
        raise HTTPException(404, "Sucursal no encontrada.")
    profile = db.scalar(select(BranchComplianceProfile).where(BranchComplianceProfile.branch_id == branch.id))
    if not profile:
        profile = BranchComplianceProfile(branch_id=branch.id)
        db.add(profile)
    profile.ips_employer_number = clean_text(ips_employer_number, max_length=80)
    profile.mtess_employer_number = clean_text(mtess_employer_number, max_length=80)
    profile.department = clean_text(department, max_length=100)
    profile.district = clean_text(district, max_length=100)
    profile.locality = clean_text(locality, max_length=120)
    profile.economic_activity = clean_text(economic_activity, max_length=220)
    profile.activity_code = clean_text(activity_code, max_length=60)
    profile.establishment_type = establishment_type if establishment_type in {"Sucursal", "Agencia", "Depósito", "Obra", "Otro"} else "Sucursal"
    profile.rei_status = rei_status if rei_status in {"Pendiente", "Verificado", "Observado"} else "Pendiente"
    profile.reop_status = reop_status if reop_status in {"Pendiente", "Verificado", "Observado"} else "Pendiente"
    write_audit(db, user, "actualizar", "perfil_cumplimiento_sucursal", str(branch.id), branch.name)
    db.commit()
    return RedirectResponse(f"/app/compliance?company_id={company.id}&tab=profiles&saved=branch", status_code=303)


@app.post("/app/compliance/employee-profile")
def update_employee_compliance_profile(
    company_id: Annotated[int, Form()],
    employee_id: Annotated[int, Form()],
    document_type: Annotated[str, Form()] = "CI",
    sex: Annotated[str, Form()] = "",
    nationality: Annotated[str, Form()] = "Paraguaya",
    marital_status: Annotated[str, Form()] = "",
    birth_place: Annotated[str, Form()] = "",
    department: Annotated[str, Form()] = "",
    district: Annotated[str, Form()] = "",
    profession: Annotated[str, Form()] = "",
    occupation_code: Annotated[str, Form()] = "",
    position_category: Annotated[str, Form()] = "",
    work_schedule: Annotated[str, Form()] = "",
    shift: Annotated[str, Form()] = "Diurno",
    weekly_hours: Annotated[int, Form()] = 48,
    salary_type: Annotated[str, Form()] = "Mensual",
    dependent_children: Annotated[int, Form()] = 0,
    indigenous: Annotated[str | None, Form()] = None,
    disability: Annotated[str | None, Form()] = None,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id != company.id:
        raise HTTPException(404, "Funcionario no encontrado.")
    profile = db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id == employee.id))
    if not profile:
        profile = EmployeeComplianceProfile(employee_id=employee.id)
        db.add(profile)
    profile.document_type = clean_text(document_type, max_length=30) or "CI"
    profile.sex = clean_text(sex, max_length=30)
    profile.nationality = clean_text(nationality, max_length=80) or "Paraguaya"
    profile.marital_status = clean_text(marital_status, max_length=40)
    profile.birth_place = clean_text(birth_place, max_length=120)
    profile.department = clean_text(department, max_length=100)
    profile.district = clean_text(district, max_length=100)
    profile.profession = clean_text(profession, max_length=160)
    profile.occupation_code = clean_text(occupation_code, max_length=60)
    profile.position_category = clean_text(position_category, max_length=100)
    profile.work_schedule = clean_text(work_schedule, max_length=120)
    profile.shift = clean_text(shift, max_length=60) or "Diurno"
    profile.weekly_hours = max(1, min(int(weekly_hours or 48), 96))
    profile.salary_type = clean_text(salary_type, max_length=40) or "Mensual"
    profile.dependent_children = max(0, min(int(dependent_children or 0), 30))
    profile.indigenous = (indigenous or "").strip().lower() in {"on", "true", "1", "yes"}
    profile.disability = (disability or "").strip().lower() in {"on", "true", "1", "yes"}
    employee.updated_at = datetime.now(UTC)
    employee.updated_by = user.email
    write_audit(db, user, "actualizar", "perfil_cumplimiento_funcionario", str(employee.id))
    db.commit()
    return RedirectResponse(f"/app/compliance?company_id={company.id}&tab=profiles&saved=employee", status_code=303)


@app.post("/app/compliance/rei-deadline")
def set_rei_deadline(
    company_id: Annotated[int, Form()], event_date: Annotated[date, Form()],
    due_date: Annotated[date, Form()], expected_ids: Annotated[str, Form()],
    branch_id: Annotated[str, Form()] = "", confirm: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    from .compliance_overview import undated_rei
    company = company_allowed(db, user, company_id)
    if confirm != "yes" or due_date < event_date:
        raise HTTPException(422, "Verificá y confirmá la fecha límite de declaración en REI.")
    branch = optional_int(branch_id, field="sucursal")
    if branch and not db.scalar(select(Branch.id).where(Branch.id == branch, Branch.company_id == company.id)):
        raise HTTPException(404)
    events = list(db.scalars(undated_rei(company.id).where(
        ComplianceEvent.event_date == event_date, ComplianceEvent.branch_id == branch,
    ).with_for_update()))
    if len(events) < 2 or ",".join(str(e.id) for e in events) != expected_ids:
        raise HTTPException(409, "Los borradores cambiaron. Actualizá la página y revisá el grupo.")
    for event in events:
        event.due_date = due_date
        write_audit(db, user, "actualizar", "comunicacion_oficial", str(event.id),
                    f"Fecha de declaración REI confirmada en grupo · {due_date.isoformat()}")
    db.commit()
    return RedirectResponse(f"/app/compliance?company_id={company.id}&authority=REI&saved=event", status_code=303)


@app.get("/app/compliance/deadline")
def communication_deadline(
    company_id: int, authority: str, event_type: str, event_date: date,
    employee_id: OptionalQueryId = None, zona: str = "", planilla: str = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    if event_type not in SCHEMAS.get(authority, {}):
        raise HTTPException(400, "Revisá el tipo de comunicación.")
    number = company.mtess_employer_number
    if event_type in SALARIES:
        if not employee_id:
            return JSONResponse({"date": "", "rule": "Elegí al funcionario para identificar la patronal."})
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id != company.id:
            raise HTTPException(404)
        if employee.branch_id:
            profile = db.scalar(select(BranchComplianceProfile).join(Branch)
                                .where(Branch.id == employee.branch_id, Branch.company_id == company.id))
            if profile and profile.mtess_employer_number:
                number = profile.mtess_employer_number
    result = deadline(authority, event_type, event_date, patronal=number, fields={"zona": zona, "planilla": planilla})
    return {"date": result.due.strftime("%d/%m/%Y") if result.due else "", "rule": result.rule}


@app.post("/app/compliance/events")
def add_compliance_event(
    extra: Annotated[dict, Depends(supplemental_form)],
    company_id: Annotated[int, Form()],
    employee_id: Annotated[str, Form()] = "",
    authority: Annotated[str, Form()] = "REOP",
    event_type: Annotated[str, Form()] = "Entrada",
    event_date: Annotated[date | None, Form()] = None,
    due_date: Annotated[str, Form()] = "",
    detail: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    event_date = event_date or current_paraguay_date()
    parsed_employee_id = optional_int(employee_id, field="funcionario")
    selected_employee = None
    if parsed_employee_id:
        selected_employee = db.get(Employee, parsed_employee_id)
        if not selected_employee or selected_employee.company_id != company.id:
            raise HTTPException(400, "Funcionario inválido.")
    authority_value = authority.strip().upper()
    if authority_value not in {"REI", "REOP"}:
        raise HTTPException(400, "Seleccioná una autoridad válida: REI o REOP.")
    event_type_value = event_type.strip()
    allowed_event_types = REI_EVENT_TYPES if authority_value == "REI" else REOP_EVENT_TYPES
    if event_type_value not in allowed_event_types:
        raise HTTPException(400, "El tipo de comunicación no corresponde a la autoridad seleccionada.")
    if (authority_value, event_type_value) in {("REOP", "Liquidación salarial"), ("REI", "Declaración salarial")}:
        from .approved_salary_import import salary_export_employee_eligible
        if selected_employee is None or not salary_export_employee_eligible(selected_employee, authority_value):
            raise HTTPException(422, "La comunicación salarial requiere un funcionario elegible con IPS Sí.")
    parsed_due = _parse_optional_form_date(due_date, "fecha límite")
    if parsed_due and parsed_due < event_date:
        raise HTTPException(400, "La fecha límite no puede ser anterior a la fecha del evento.")
    if issue := worker_issue(event_type_value, selected_employee, company.id):
        raise HTTPException(422, issue)
    fields = field_values(authority_value, event_type_value, event_date, extra)
    if event_type_value == "Accidente laboral" and not detail.strip():
        raise HTTPException(422, "Describí el accidente en Datos complementarios.")
    event = create_compliance_event(
        db,
        company_id=company.id,
        employee_id=parsed_employee_id,
        branch_id=selected_employee.branch_id if selected_employee else None,
        authority=authority_value,
        event_type=event_type_value,
        event_date=event_date,
        due_date=parsed_due,
        payload={"detail": clean_text(detail, max_length=4000), "notes": clean_text(notes, max_length=2000),
                 "fields": fields},
        created_by=user.email,
    )
    db.flush()
    write_audit(db, user, "crear", "comunicacion_oficial", str(event.id), f"{event.authority} · {event.event_type}")
    db.commit()
    return RedirectResponse(f"/app/compliance?company_id={company.id}&authority={event.authority}&event_id={event.id}&created=1", status_code=303)


@app.post("/app/compliance/events/{event_id}/details")
def edit_compliance_event(
    event_id: int,
    extra: Annotated[dict, Depends(supplemental_form)],
    employee_id: Annotated[str, Form()] = "",
    due_date: Annotated[str, Form()] = "",
    detail: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    event = db.get(ComplianceEvent, event_id, with_for_update=True)
    if not event or event.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if event.status != "Borrador" or event.batch_id:
        raise HTTPException(409, "La comunicación debe estar en borrador para corregir sus datos.")
    parsed_due = _parse_optional_form_date(due_date, "fecha límite")
    if parsed_due and parsed_due < event.event_date:
        raise HTTPException(400, "La fecha límite no puede ser anterior a la fecha del evento.")
    if employee_id:
        # Repair unassigned manual drafts only. Linked payroll/operation identities are immutable.
        if event.employee_id or event.source_key or event.event_type in ESTABLISHMENTS:
            raise HTTPException(409, "Este borrador no permite cambiar el funcionario.")
        worker = db.get(Employee, optional_int(employee_id, field="funcionario") or 0)
        if issue := worker_issue(event.event_type, worker, event.company_id):
            raise HTTPException(422, issue)
        event.employee_id, event.branch_id = worker.id, worker.branch_id
    event.due_date = parsed_due
    payload = json_dict(event.payload_json)
    if event.event_type not in SCHEMAS.get(event.authority, {}):
        raise HTTPException(422, "Revisá el tipo de comunicación.")
    if event_schema(event, payload):
        payload["fields"] = field_values(event.authority, event.event_type, event.event_date,
                                         extra, payload.get("fields"))
    payload["detail"] = clean_text(detail, max_length=4000)
    payload["notes"] = clean_text(notes, max_length=2000)
    event.payload_json = json.dumps(payload, ensure_ascii=False)
    write_audit(db, user, "actualizar", "comunicacion_oficial", str(event.id))
    db.commit()
    return RedirectResponse(
        f"/app/compliance?company_id={event.company_id}&authority={event.authority}&event_id={event.id}&saved=event",
        status_code=303,
    )


@app.post("/app/compliance/events/{event_id}/status")
def update_compliance_event_status(
    event_id: int,
    status_value: Annotated[str, Form(alias="status")],
    external_reference: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    event = db.get(ComplianceEvent, event_id, with_for_update=True)
    if not event or event.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if status_value not in COMPLIANCE_STATUS_TRANSITIONS:
        raise HTTPException(400, "Estado inválido.")
    if event.batch_id:
        raise HTTPException(409, "Esta comunicación pertenece a un lote. Actualizá su presentación y comprobante desde «Lotes y comprobantes».")
    if status_value == "Exportado":
        raise HTTPException(409, "El estado Exportado se asigna únicamente al generar el archivo del lote.")
    if not can_transition_compliance_status(event.status, status_value):
        raise HTTPException(409, f"No se puede cambiar una comunicación de {event.status} a {status_value}.")
    if status_value == "Validado" and settings.compliance_dual_approval and event.created_by == user.email:
        raise HTTPException(409, "La validación debe realizarla un segundo usuario autorizado.")
    if status_value in {"Validado", "Presentado", "Aceptado"} and event.status in {"Borrador", "Validado"} and (event.authority, event.event_type) in {("REOP", "Liquidación salarial"), ("REI", "Declaración salarial")}:
        from .approved_salary_import import salary_export_employee_eligible
        if event.employee is None or not salary_export_employee_eligible(event.employee, event.authority):
            raise HTTPException(409, "La comunicación salarial no corresponde a un funcionario elegible con IPS Sí.")
    if status_value == "Validado" or (status_value == "Presentado" and event.status == "Validado"):
        issue = reop_permission_source_issue(db, event) or validation_issue(event, event.employee)
        if issue:
            raise HTTPException(409, issue)
    reference_value = clean_text(external_reference, max_length=160) or event.external_reference
    if status_value in {"Presentado", "Aceptado", "Observado", "Rechazado"} and not reference_value:
        raise HTTPException(400, "Registrá la referencia del portal o el comprobante en el lote antes de actualizar el resultado.")
    previous_status = event.status
    previous_reference = event.external_reference
    event.status = status_value
    event.external_reference = reference_value
    if status_value == "Borrador" and previous_status != "Borrador":
        event.external_reference = ""
        event.submitted_at = None
        event.approved_by = ""
    if status_value == "Validado":
        event.approved_by = user.email
    if status_value == "Presentado" and previous_status != "Presentado":
        event.submitted_at = datetime.now(UTC)
    if status_value == "Aceptado" and previous_status != "Aceptado":
        event.approved_by = user.email
    audit_detail = f"{previous_status} → {status_value}"
    if previous_reference or event.external_reference:
        audit_detail += f" · Ref. {event.external_reference or previous_reference}"
    write_audit(db, user, "cambiar_estado", "comunicacion_oficial", str(event.id), audit_detail)
    db.commit()
    return RedirectResponse(
        f"/app/compliance?company_id={event.company_id}&authority={event.authority}&event_id={event.id}&status_updated=1",
        status_code=303,
    )


@app.get("/app/compliance/export/events.xlsx")
def show_compliance_export(
    company_id: int,
    authority: str,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    authority = authority.upper()
    if authority not in OFFICIAL_PORTALS:
        raise HTTPException(400, "Sistema inválido.")
    return RedirectResponse(
        f"/app/compliance?company_id={company.id}&authority={authority}&status=Validado#exportar-comunicaciones",
        status_code=303,
    )


@app.post("/app/compliance/export/events.xlsx")
def export_compliance_events(
    company_id: Annotated[int, Form()],
    authority: Annotated[str, Form()],
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    authority = authority.upper()
    if authority not in OFFICIAL_PORTALS:
        raise HTTPException(400, "Sistema inválido.")
    events = list(
        db.scalars(
            select(ComplianceEvent)
            .where(
                ComplianceEvent.company_id == company.id,
                ComplianceEvent.authority == authority,
                ComplianceEvent.status == "Validado",
                ComplianceEvent.batch_id.is_(None),
            )
            .order_by(ComplianceEvent.id)
            .with_for_update()
        )
    )
    from .approved_salary_import import salary_export_employee_eligible
    if any((event.authority, event.event_type) in {("REOP", "Liquidación salarial"), ("REI", "Declaración salarial")}
           and (event.employee is None or not salary_export_employee_eligible(event.employee, event.authority))
           for event in events):
        raise HTTPException(409, "Existen comunicaciones salariales validadas de funcionarios no elegibles con IPS Sí. Revisá esos borradores antes de exportar.")
    if not events:
        return RedirectResponse(f"/app/compliance?company_id={company.id}&empty_export=1", status_code=303)
    try:
        content = build_event_workbook(db, company, authority, events, validate=True)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    batch = register_batch(
        db,
        company=company,
        authority=authority,
        batch_type="Comunicaciones",
        period=current_paraguay_date().isoformat(),
        content=content,
        created_by=user.email,
        events=events,
    )
    batch.file_name = f"{authority.lower()}_comunicaciones_{batch.period}_lote-{batch.id}.xlsx"
    key = f"integrations/{company.id}/communications/{batch.file_name}"
    storage.put(key, content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    batch.storage_key = key
    # The configured local backend is not a durable file store on Render free.
    batch.file_bytes = content if settings.storage_backend == "local" else None
    write_audit(db, user, "exportar", "lote_integracion", str(batch.id), f"{authority} · {len(events)} registros")
    db.commit()
    return RedirectResponse(
        f"/app/compliance?company_id={company.id}&tab=batches&batch_id={batch.id}&created_batch=1",
        status_code=303,
    )


@app.get("/app/compliance/reop-assistant.zip")
def download_reop_assistant(user: User = Depends(require_roles("administrador", "contador"))):
    from .reop_assistant import build_reop_assistant_zip

    return Response(
        content=build_reop_assistant_zip(), media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="digit-laboral-reop.zip"',
                 "Cache-Control": "no-store"},
    )


@app.get("/app/compliance/salary-import/vacaciones.xlsx")
def salary_vacation_download(company_id: int, period: str, source_type: str,
                             employee_id: OptionalQueryId = None,
                             user: User = Depends(require_roles("administrador", "contador")),
                             db: Session = Depends(get_db)):
    from .vacation_export import vacation_workbook
    from .official_salary_import import MIME_REOP
    company = company_allowed(db, user, company_id)
    if not re.fullmatch(r"20[0-9]{2}-(0[1-9]|1[0-2])", period):
        raise HTTPException(422, "Seleccioná un mes válido.")
    try:
        content = vacation_workbook(db, company, period, source_type, employee_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except (KeyError, TypeError, AttributeError, ArithmeticError):
        raise HTTPException(422, "Revisá la documentación del pago vacacional.") from None
    return Response(content, media_type=MIME_REOP, headers={
        "Content-Disposition": f'attachment; filename="Vacaciones_REOP_{company.id}_{period}.xlsx"',
        "Cache-Control": "private, no-store",
    })


@app.get("/app/compliance/salary-import", response_class=HTMLResponse)
def salary_import_page(
    request: Request,
    company_id: OptionalQueryId = None,
    period: str = "",
    authority: str = "REOP",
    payment_code: str | None = None,
    other_category: str = "",
    rei_category: str = "",
    name_order: str = "",
    source_type: str = "auto",
    employee_id: OptionalQueryId = None,
    only_missing: bool = False,
    missing_patronal: str = "",
    batch_id: OptionalQueryId = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Vista previa de importación salarial; no modifica nóminas."""
    from .official_salary_import import SalaryImportError, prepare_import
    from .approved_salary_import import (
        salary_source_summary, choose_salary_source, approved_salary_records,
        salary_excluded_records, approved_employee_choices, salary_export_employee_eligible,
    )
    from .reop_assistant import REOP_ASSISTANT_ID, REOP_ASSISTANT_VERSION, reop_assistant_patronal, reop_assistant_review
    from .salary_import_view import group_import_errors, reviewed_workers, reop_patronal_review
    from .reop_ledger import compare_ledger, doc_key
    from .reop_month import read_month, payment_settings, submitted_documents

    ids = company_ids_for_user(db, user)
    companies = seed_choices(
        db, select(Company).where(Company.id.in_(ids)).order_by(Company.legal_name),
        Company, request=request
    ) if ids else []
    company = company_allowed(db, user, company_id) if company_id else None
    selected_batch = None
    if batch_id is not None:
        if company is None:
            raise HTTPException(404, "Seleccioná la empresa del lote.")
        selected_batch = db.scalar(select(IntegrationBatch).options(defer(IntegrationBatch.file_bytes)).where(
            IntegrationBatch.company_id == company.id, IntegrationBatch.id == batch_id,
            IntegrationBatch.authority == "REOP", IntegrationBatch.batch_type == "Importación de salarios"))
        if not selected_batch or selected_batch.period != period or authority != "REOP":
            raise HTTPException(404, "El lote no corresponde a esta empresa y período.")
        stored = json_dict(selected_batch.payload_json)
        if "only_missing" not in request.query_params:
            only_missing = bool(stored.get("only_missing"))
        if only_missing and "missing_patronal" not in request.query_params:
            missing_patronal = stored.get("missing_patronal") or ""
        source_type = stored.get("source_type") or "auto"
        other_category = stored.get("other_category") or ""
        employee_id = stored.get("employee_scope_id")
    selected_employee = db.get(Employee, employee_id) if employee_id is not None else None
    if employee_id is not None and (
        selected_employee is None or company is None or selected_employee.company_id != company.id
    ):
        raise HTTPException(404, "El funcionario no pertenece a la empresa seleccionada.")
    period = period or current_paraguay_date().strftime("%Y-%m")
    authority = authority if authority in {"REOP", "REI"} else "REOP"
    month = read_month(db, company.id, period) if company and authority == "REOP" else None
    payments = payment_settings(db, company.id, period, month, employee_id) if company and authority == "REOP" else {"default":"auto", "overrides":{}}
    if selected_batch:
        payments = {**payments, "default": stored.get("payment_code") or "auto", "overrides": stored.get("payment_overrides") or {},
                    "apply_group": bool(stored.get("apply_group"))}
    if payment_code is None:
        payment_code = payments["default"]
    if selected_employee and not salary_export_employee_eligible(selected_employee, authority):
        raise HTTPException(422, "Este funcionario no es elegible para la exportación: verificá IPS Sí en Mantenimientos → Funcionarios.")
    preview = bool(company and request.query_params.get("period"))
    source_summary = salary_source_summary(
        db, company.id, period, employee_id=employee_id, authority=authority
    ) if company else None
    try:
        effective_source = choose_salary_source(
            db, company.id, period, source_type, employee_id=employee_id, authority=authority
        ) if company else "payroll"
    except ValueError as exc:
        raise HTTPException(422, "Origen de salarios no válido.") from exc
    if company and effective_source == "payroll":
        payroll_choice_query = select(Employee).join(
            PayrollLine, PayrollLine.employee_id == Employee.id
        ).join(Payroll, Payroll.id == PayrollLine.payroll_id).where(
            Payroll.company_id == company.id, Payroll.period == period,
            Employee.company_id == company.id, Employee.ips_contributor.is_(True),
        ).distinct().order_by(Employee.full_name, Employee.id)
        approved_choices = [
            worker for worker in db.scalars(payroll_choice_query)
            if salary_export_employee_eligible(worker, authority)
        ]
    else:
        approved_choices = approved_employee_choices(
            db, company.id, period, authority=authority
        ) if company else []
    excluded_salary = (
        salary_excluded_records(db, company.id, period, authority=authority)
        if company and effective_source == "approved" and employee_id is None
        else []
    )
    if excluded_salary:
        excluded_employees = {item.id: item for item in db.scalars(select(Employee).where(
            Employee.company_id == company.id, Employee.id.in_([row["employee_id"] for row in excluded_salary])
        ))}
        for row in excluded_salary:
            worker = excluded_employees.get(row["employee_id"])
            row["employee_code"] = worker.employee_code if worker else None
            row["employee_name"] = worker.full_name if worker else "Registro no disponible"
    diagnostics = []
    if preview and effective_source == "approved":
        _source_rows, _source_errors, diagnostics = approved_salary_records(
            db, company, period, authority=authority, employee_id=employee_id,
            payment_code=payment_code if authority == "REOP" else "",
            **({"payment_overrides": payments["overrides"]} if authority == "REOP" else {}),
        )
    errors: list[str] = []
    rows: list[list] = []
    if preview:
        try:
            rows, errors = prepare_import(
                db, company, period, authority, payment_code=payment_code,
                other_category=other_category, rei_category=rei_category,
                name_order=name_order, source_type=source_type, employee_id=employee_id,
                payment_overrides=payments["overrides"] if authority == "REOP" else None,
                apply_group=bool(payments.get("apply_group") and payments["default"] == payment_code),
            )
        except SalaryImportError as exc:
            errors = exc.errors
    ledger = None
    snapshots = month.snapshots if month else {}
    patronales = sorted({str(row[0]) for row in rows if row[0] and re.fullmatch(r"[0-9]{1,20}", str(row[0]))}) if authority == "REOP" else []
    if authority == "REOP" and preview:
        submitted = submitted_documents(db, company.id, period, storage) if snapshots else set()
        ledger = compare_ledger(rows, {k:v for k,v in snapshots.items() if k in patronales},
                                include_extras=employee_id is None, submitted=submitted)
        if only_missing:
            keys = {(r["patronal"], r["document"]) for r in ledger["rows"] if r["state"] == "missing"}
            rows = [r for r in rows if (str(r[0]), doc_key(r[1])) in keys and (not missing_patronal or str(r[0]) == missing_patronal)]
            if not rows:
                errors.append("No hay faltantes verificados para preparar.")
    if authority == "REOP":
        preview_headers = ["N.º patronal", "Documento", "Desde", "Hasta", "Jornadas", "Horas ordinarias", "Sueldo básico", "IPS"]
        preview_rows = [
            [item[0], item[1], item[2].strftime("%d/%m/%Y"), item[3].strftime("%d/%m/%Y"),
             item[5], item[7], item[9], item[25]]
            for item in rows[:20] if isinstance(item[2], date) and isinstance(item[3], date)
        ]
    else:
        preview_headers = ["N.º patronal", "Cédula", "Apellidos", "Nombres", "Categoría", "Jornadas", "Base IPS"]
        preview_rows = [[item[0], item[2], item[3], item[4], item[5], item[6], item[7]] for item in rows[:20]]
    assistant_id = REOP_ASSISTANT_ID if authority == "REOP" and user.role in {"administrador", "contador"} else ""
    assistant_patronal = reop_assistant_patronal(rows) if assistant_id and not errors else ""
    from .vacation_salary_link import vacation_links_for_period
    vacation_links = (
        vacation_links_for_period(
            db, company.id, period,
            employee_ids=[worker.id for worker in approved_choices
                          if (employee_id is None or worker.id == employee_id)
                          and salary_export_employee_eligible(worker, authority)],
        )
        if preview and company and authority == "REOP" else []
    )
    review_hash = reop_assistant_review(rows, excluded_salary, effective_source) if preview and not errors else ""
    worker_rows = reviewed_workers(rows, approved_choices, errors, authority)
    patronal_review = reop_patronal_review(db, company, approved_choices, rows, employee_id) if preview and company and authority == 'REOP' else []
    payroll_ips_no_count = None
    if preview and company and effective_source == "payroll" and employee_id is None:
        payroll_ips_no_count = db.scalar(select(func.count(PayrollLine.id))
            .join(Payroll, Payroll.id == PayrollLine.payroll_id)
            .join(Employee, Employee.id == PayrollLine.employee_id)
            .where(Payroll.company_id == company.id, Payroll.period == period,
                   Employee.company_id == company.id, Employee.ips_contributor.is_(False))) or 0
    payroll_attendance_url = ""
    if preview and company and effective_source == "payroll" and user.role in {"administrador", "contador", "auxiliar"}:
        source_payroll = db.scalar(select(Payroll).where(Payroll.company_id == company.id, Payroll.period == period))
        if source_payroll:
            payroll_attendance_url = f"/app/payrolls/{source_payroll.id}#calendar-assistance" if can_complete_closed_payroll_attendance(db, source_payroll, user) else f"/app/payrolls/{source_payroll.id}"
    error_groups = group_import_errors(errors, company.id, payroll_attendance_url=payroll_attendance_url) if company else []
    if patronal_review:
        for group in error_groups:
            if group["message"] in {"falta número patronal del organismo", "el número patronal del organismo debe contener hasta 20 dígitos"}:
                group.update(action="Revisar patronal aquí", url="#patronal-reop")
    saved_batch = None
    if company and preview and user.role in {"administrador", "contador"}:
        recent = [selected_batch] if selected_batch else db.scalars(select(IntegrationBatch).options(defer(IntegrationBatch.file_bytes)).where(
            IntegrationBatch.company_id == company.id, IntegrationBatch.authority == authority,
            IntegrationBatch.period == period, IntegrationBatch.batch_type == "Importación de salarios",
            IntegrationBatch.created_by == user.email,
        ).order_by(IntegrationBatch.id.desc()).limit(20))
        for batch in recent:
            payload = json_dict(batch.payload_json)
            if (payload.get("employee_scope_id") == employee_id and bool(payload.get("only_missing")) == only_missing
                    and (not only_missing or (payload.get("missing_patronal") or "") == missing_patronal)
                    and (selected_batch is None or batch.id == selected_batch.id)):
                saved_batch = {
                    "id": batch.id, "status": batch.status, "rows": batch.item_count,
                    "resumeKey": payload.get("assistant_resume_key", ""),
                    "progress": payload.get("assistant_progress"),
                    "matches": bool(review_hash and payload.get("review_hash") == review_hash and batch.created_by == user.email),
                    "reusable": batch.status == "Generado" and not batch.receipt_file_name
                        and (payload.get("assistant_progress") or {}).get("phase") != "imported",
                }
                break
    return render(
        request, "salary_import.html", db, user, companies=companies,
        selected_company=company, period=period, authority=authority,
        official_portal=OFFICIAL_PORTALS[authority], official_source=OFFICIAL_SOURCES[authority],
        payment_code=payment_code, other_category=other_category,
        rei_category=rei_category, name_order=name_order, preview=preview,
        item_count=len(rows), errors=errors,
        evaluated_count=(source_summary["total"] if effective_source == "approved" and source_summary
                         else len(rows)),
        source_type=source_type, effective_source=effective_source,
        source_summary=source_summary, diagnostics=diagnostics, mov_diagnostics=[],
        employee_id=employee_id, selected_employee=selected_employee,
        excluded_salary=excluded_salary, approved_choices=approved_choices,
        preview_headers=preview_headers, preview_rows=preview_rows,
        reop_assistant_id=assistant_id, reop_assistant_patronal=assistant_patronal,
        reop_assistant_version=REOP_ASSISTANT_VERSION,
        reop_assistant_review=review_hash if assistant_patronal else "",
        vacation_links=vacation_links,
        worker_rows=worker_rows, payroll_attendance_url=payroll_attendance_url, payroll_ips_no_count=payroll_ips_no_count, error_groups=error_groups, patronal_review=patronal_review,
        saved_batch=saved_batch, selected_batch=selected_batch, payments=payments, ledger=ledger,
        ledger_snapshots=snapshots, ledger_patronales=patronales, only_missing=only_missing, missing_patronal=missing_patronal,
    )


@app.post("/app/compliance/salary-import/patronal")
def update_salary_import_patronal(
    company_id: Annotated[int, Form()],
    period: Annotated[str, Form()],
    patronal: Annotated[str, Form()],
    previous: Annotated[str, Form()] = "",
    branch_id: Annotated[int | None, Form()] = None,
    employee_id: Annotated[int | None, Form()] = None,
    payment_code: Annotated[str, Form()] = "auto",
    other_category: Annotated[str, Form()] = "",
    source_type: Annotated[str, Form()] = "auto",
    confirmed: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Update only the master REOP registration and re-run local preview."""
    company_allowed(db, user, company_id)
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period):
        raise HTTPException(422, "Período inválido.")
    if source_type not in {"auto", "approved", "payroll"} or payment_code not in {"auto", "", "1", "2", "3", "4"}:
        raise HTTPException(422, "Selección inválida.")
    if confirmed != "on":
        raise HTTPException(422, "Confirmá el número patronal consultado en REOP.")
    value = patronal.strip().replace(".", "")
    if not re.fullmatch(r"[0-9]{1,20}", value):
        raise HTTPException(422, "El número patronal debe contener de 1 a 20 dígitos.")
    if employee_id is not None and not db.scalar(select(Employee.id).where(
            Employee.id == employee_id, Employee.company_id == company_id)):
        raise HTTPException(404, "Funcionario no encontrado.")
    if branch_id is not None:
        branch = db.scalar(select(Branch).where(Branch.id == branch_id, Branch.company_id == company_id))
        if not branch:
            raise HTTPException(404, "Sucursal no encontrada.")
        target = db.scalar(select(BranchComplianceProfile).where(
            BranchComplianceProfile.branch_id == branch.id).with_for_update())
        if not target:
            raise HTTPException(409, "El origen de la patronal cambió. Volvé a verificar.")
        entity, target_id = "perfil_cumplimiento_sucursal", branch.id
    else:
        target = db.scalar(select(Company).where(Company.id == company_id).with_for_update()
                           .execution_options(populate_existing=True))
        entity, target_id = "empresa", company_id
    if (target.mtess_employer_number or "") != previous:
        raise HTTPException(409, "El número patronal cambió. Volvé a verificar antes de guardar.")
    if target.mtess_employer_number != value:
        target.mtess_employer_number = value
        target.updated_at = datetime.now(UTC)
        write_audit(db, user, "corregir_patronal_reop", entity, str(target_id),
                    "Corrección de patronal desde preparación salarial; sin modificar salarios ni lotes históricos.")
        db.commit()
    params = {"company_id": company_id, "period": period, "authority": "REOP",
              "payment_code": payment_code, "other_category": other_category, "source_type": source_type,
              "patronal_saved": "1"}
    if employee_id is not None:
        params["employee_id"] = employee_id
    return RedirectResponse("/app/compliance/salary-import?" + urlencode(params) + "#patronal-reop", status_code=303)


@app.post("/app/compliance/salary-import/approve-pending")
def approve_pending_salary_import(
    company_id: Annotated[int, Form()],
    period: Annotated[str, Form()],
    authority: Annotated[str, Form()] = "REOP",
    payment_code: Annotated[str, Form()] = "",
    confirmed: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Approve only current, export-ready salary calculations, never historical MOV/LIQ.

    The user must explicitly authorize this operation. Each calculation is
    revalidated and tested against the same official export data requirements
    before saving approval. An invalid record stays unchanged; no file is
    submitted, and historical imported EmployeeEvent records remain untouched.
    """
    from .approved_salary_import import (
        approved_salary_records, salary_excluded_records,
    )

    company = company_allowed(db, user, company_id)
    if confirmed != "si":
        raise HTTPException(422, "Confirmá la revisión documental antes de aprobar salarios.")
    if authority not in {"REOP", "REI"}:
        raise HTTPException(422, "Organismo de exportación inválido.")
    if not re.fullmatch(r"(19|20)\d{2}-(0[1-9]|1[0-2])", period or ""):
        raise HTTPException(422, "Seleccioná un período válido AAAA-MM.")
    if authority == "REOP" and payment_code not in {"auto", "1", "2", "3", "4"}:
        raise HTTPException(422, "Seleccioná una forma de pago real para verificar REOP.")

    # Re-fetch the selected company/period on the server; do not trust employee
    # IDs or calculation IDs from a submitted form.
    candidates = salary_excluded_records(db, company.id, period, authority=authority)
    approved_count = 0
    blocked_count = 0
    for row in candidates[:100]:
        item = db.get(CalculationRecord, row["calculation_id"])
        if (
            item is None
            or item.company_id != company.id
            or item.reference_period != period
            or item.employee_id != row["employee_id"]
            or item.calculation_type not in {"salary", "suite_salary"}
            or item.status not in {"Borrador", "Revisar"}
        ):
            blocked_count += 1
            continue
        if db.scalar(
            select(FinalSettlement.id).where(FinalSettlement.calculation_record_id == item.id)
        ):
            blocked_count += 1
            continue
        original_status = item.status
        try:
            _revalidate_calculation_before_approval(item, db)
            item.status = "Aprobado"
            db.flush()
            # Reuse the official export's actual checks: attendance, hours,
            # IPS, salary components and saved net must be consistent.
            prepared, warnings, _ = approved_salary_records(
                db, company, period, authority=authority,
                employee_id=item.employee_id, payment_code=payment_code,
            )
            if warnings or len(prepared) != 1:
                item.status = original_status
                db.flush()
                blocked_count += 1
                continue
        except HTTPException:
            item.status = original_status
            db.flush()
            blocked_count += 1
            continue
        write_audit(
            db, user, "aprobar", "calculo", str(item.id),
            f"Revalidación y aprobación para {authority} · empresa {company.id} · período {period}. "
            "No se envió al portal ni se registró comprobante de pago.",
        )
        approved_count += 1

    if len(candidates) > 100:
        blocked_count += len(candidates) - 100
    db.commit()
    from urllib.parse import urlencode
    return RedirectResponse(
        "/app/compliance/salary-import?" + urlencode({
            "company_id": company.id,
            "period": period,
            "authority": authority,
            "payment_code": payment_code,
            "source_type": "approved",
            "auto_approved": approved_count,
            "auto_blocked": blocked_count,
        }), status_code=303,
    )


@app.post("/app/compliance/salary-import/mov-details")
def save_historical_mov_export_detail(
    event_id: Annotated[int, Form()],
    company_id: Annotated[int, Form()],
    period: Annotated[str, Form()],
    authority: Annotated[str, Form()] = "REOP",
    payment_code: Annotated[str, Form()] = "",
    source_hash: Annotated[str, Form()] = "",
    days_worked: Annotated[str, Form()] = "",
    days_paid: Annotated[str, Form()] = "",
    hours_worked: Annotated[str, Form()] = "",
    pay_basis: Annotated[str, Form()] = "",
    ips_base: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    confirmed: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Document original MOV export facts; do not edit the imported event itself."""
    from datetime import UTC, datetime
    from .legacy_salary_mov_import import EVENT_TYPE, event_data
    from .models import HistoricalMovExportDetail, EmployeeEvent

    company = company_allowed(db, user, company_id)
    event = db.get(EmployeeEvent, event_id)
    if not event or event.event_type != EVENT_TYPE or event.employee.company_id != company.id:
        raise HTTPException(404, "Movimiento MOV no encontrado en esta empresa.")
    info = event_data(event.detail) or {}
    if info.get("period") != period or event.effective_date.strftime("%Y-%m") != period:
        raise HTTPException(409, "El período o el MOV ya no coinciden.")
    if not source_hash or source_hash != info.get("source_hash"):
        raise HTTPException(409, "El archivo de origen cambió: actualizá la vista previa.")
    if authority not in {"REOP", "REI"}:
        raise HTTPException(422, "Organismo no válido.")
    if confirmed != "si" or not 12 <= len(notes.strip()) <= 1000:
        raise HTTPException(422, "Confirmá el respaldo y registrá una observación de 12 a 1000 caracteres.")
    if pay_basis not in {"monthly", "daily", ""}:
        raise HTTPException(422, "Modalidad salarial no válida.")

    def optional_integer(value, label, maximum):
        if not value.strip():
            return None
        if not re.fullmatch(r"\d+", value.strip()):
            raise HTTPException(422, f"{label}: ingresá un número entero no negativo.")
        n = int(value)
        if n > maximum:
            raise HTTPException(422, f"{label}: el máximo admitido es {maximum}.")
        return n

    worked = optional_integer(days_worked, "Jornadas efectivas", 31)
    paid = optional_integer(days_paid, "Días remunerados", 31)
    base = optional_integer(ips_base, "Base IPS", 2_147_483_647)
    hours = None
    if hours_worked.strip():
        try:
            hours = Decimal(hours_worked.strip())
            if not hours.is_finite() or hours < 0 or hours > 744 or -hours.as_tuple().exponent > 2:
                raise ValueError
        except (ValueError, ArithmeticError):
            raise HTTPException(422, "Horas trabajadas fuera de rango o con más de dos decimales.") from None

    detail = db.scalar(select(HistoricalMovExportDetail).where(
        HistoricalMovExportDetail.event_id == event.id,
        HistoricalMovExportDetail.company_id == company.id,
    ))
    if detail is None:
        detail = HistoricalMovExportDetail(
            studio_id=company.studio_id, company_id=company.id,
            employee_id=event.employee_id, event_id=event.id, source_hash=source_hash,
        )
        db.add(detail)
    detail.source_hash = source_hash
    detail.days_worked = worked
    detail.days_paid = paid
    detail.hours_worked = hours
    detail.pay_basis = pay_basis or None
    detail.ips_base = base
    detail.notes = notes.strip()
    detail.updated_at = datetime.now(UTC)
    detail.updated_by = user.email
    write_audit(db, user, "complementar_mov", "mov_exportacion", str(event.id),
                f"Se documentaron jornadas, horas, modalidad o base IPS en MOV {period}; "
                f"origen SHA256={source_hash}; respaldo: {detail.notes}. No se modificó MOV ni se presentó al organismo.")
    db.commit()
    from urllib.parse import urlencode
    return RedirectResponse(
        "/app/compliance/salary-import?" + urlencode({
            "company_id": company.id, "period": period, "authority": authority,
            "source_type": "mov", "payment_code": payment_code,
            "mov_details_saved": event.id,
        }), status_code=303,
    )


@app.post("/app/compliance/salary-import/details")
def save_salary_import_details(
    calculation_id: Annotated[int, Form()],
    authority: Annotated[str, Form()] = "REOP",
    period_start: Annotated[str, Form()] = "",
    period_end: Annotated[str, Form()] = "",
    days_worked: Annotated[int, Form()] = 0,
    hours_worked: Annotated[Decimal, Form()] = Decimal("0"),
    payment_method: Annotated[str, Form()] = "",
    confirmed: Annotated[str, Form()] = "",
    override_existing: Annotated[str, Form()] = "",
    return_to: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Completar jornadas reales sin alterar los importes del cálculo aprobado."""
    from calendar import monthrange
    from .approved_salary_import import APPROVED, SALARY_TYPES, calculation_fingerprint
    from .salary_data import approved_salary, attendance_data

    if confirmed != "si":
        raise HTTPException(400, "Confirmá que los datos de asistencia y pago son reales.")
    item = db.get(CalculationRecord, calculation_id)
    if item is None:
        raise HTTPException(404, "Cálculo no encontrado.")
    company = company_allowed(db, user, item.company_id)
    if item.calculation_type not in SALARY_TYPES or item.status not in APPROVED or item.employee_id is None:
        raise HTTPException(409, "Seleccioná un cálculo salarial aprobado y vinculado a un funcionario.")
    latest = approved_salary(db, company.id, item.employee_id, item.reference_period)
    if not latest or latest.id != item.id:
        raise HTTPException(409, "Existe una versión más reciente de la liquidación. Revisá el último cálculo.")
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", item.reference_period or ""):
        raise HTTPException(422, "El período salarial no es válido.")
    try:
        start, end = date.fromisoformat(period_start), date.fromisoformat(period_end)
        anchor = date.fromisoformat(item.reference_period + "-01")
    except ValueError as exc:
        raise HTTPException(422, "Ingresá fechas del período válidas.") from exc
    last_day = date(anchor.year, anchor.month, monthrange(anchor.year, anchor.month)[1])
    employee = db.get(Employee, item.employee_id)
    if employee is not None and not employee.ips_contributor:
        raise HTTPException(422, "Este funcionario tiene IPS No y no corresponde a la exportación REOP/REI.")
    if (
        start < anchor or end > last_day or end < start or employee is None
        or start < employee.admission_date
        or (employee.termination_date and end > employee.termination_date)
    ):
        raise HTTPException(422, "El rango de pago debe pertenecer al período y al vínculo laboral.")
    if not (0 <= days_worked <= 31):
        raise HTTPException(422, "Las jornadas reales deben estar entre 0 y 31.")
    if not hours_worked.is_finite() or not (Decimal("0") <= hours_worked <= Decimal("744")):
        raise HTTPException(422, "Las horas trabajadas deben estar entre 0 y 744.")
    payment_method = clean_text(payment_method, max_length=100)
    detail = db.scalar(select(SalaryImportDetail).where(
        SalaryImportDetail.calculation_record_id == item.id,
        SalaryImportDetail.company_id == company.id,
    ))
    current = attendance_data(db, item)
    if authority not in {"REOP", "REI"}:
        raise HTTPException(422, "Organismo no válido.")
    if authority == "REI":
        # Preserve attendance already recorded even when no annex exists yet.
        try:
            hours_worked = Decimal(str(current.get("hours_worked") or "0"))
            if not hours_worked.is_finite() or not Decimal("0") <= hours_worked <= Decimal("744"):
                raise ValueError
        except (ValueError, ArithmeticError):
            raise HTTPException(409, "Las horas guardadas son inválidas. Revisá el cálculo antes de completar el anexo.") from None
        payment_method = str(current.get("payment_method") or "")
    elif not payment_method:
        raise HTTPException(422, "Completá la forma de pago real para REOP.")
    changes = dict(days_worked=days_worked, period_start=start.isoformat(), period_end=end.isoformat())
    if authority == "REOP":
        changes.update(hours_worked=hours_worked, payment_method=payment_method)
    for key, value in changes.items():
        previous = current.get(key)
        if previous in (None, "") or override_existing == "on":
            continue
        try:
            changed = Decimal(str(previous)) != Decimal(str(value)) if key in {"days_worked", "hours_worked"} else str(previous) != str(value)
        except (ValueError, ArithmeticError):
            changed = True
        if changed:
            raise HTTPException(409, "Activá Modificar datos registrados para reemplazar la asistencia existente.")
    if detail is None:
        detail = SalaryImportDetail(company_id=company.id, calculation_record_id=item.id)
        db.add(detail)
    detail.source_sha256 = calculation_fingerprint(item)
    detail.period_start, detail.period_end = start, end
    detail.days_worked, detail.hours_worked = days_worked, hours_worked
    detail.payment_method, detail.updated_by = payment_method, user.email
    write_audit(
        db, user, "actualizar_jornada_declarativa", "calculo", str(item.id),
        f"Período {item.reference_period} · {start} a {end} · jornadas {days_worked} · horas {hours_worked}",
    )
    db.commit()
    system = authority if authority in {"REOP", "REI"} else "REOP"
    if return_to and len(return_to) <= 3000:
        from urllib.parse import parse_qs, urlencode, urlsplit
        target = urlsplit(return_to)
        query = parse_qs(target.query)
        if (not target.scheme and not target.netloc and target.path == "/app/compliance/salary-import"
            and query.get("company_id") == [str(company.id)] and query.get("period") == [item.reference_period]):
            allowed = {"company_id", "period", "authority", "source_type", "employee_id",
                       "payment_code", "other_category", "rei_category", "name_order"}
            values = {key: value[0] for key, value in query.items() if key in allowed}
            values["details_saved"] = "1"
            return RedirectResponse(target.path + "?" + urlencode(values), status_code=303)
    return RedirectResponse(
        f"/app/compliance/salary-import?company_id={company.id}&period={item.reference_period}"
        f"&authority={system}&source_type=approved&employee_id={item.employee_id}&details_saved=1", status_code=303,
    )


def _salary_export_batch(db: Session, user: User, batch_id: int, *, lock: bool = False):
    query = select(IntegrationBatch).where(
        IntegrationBatch.id == batch_id,
        IntegrationBatch.company_id.in_(company_ids_for_user(db, user)),
        IntegrationBatch.created_by == user.email,
        IntegrationBatch.batch_type == "Importación de salarios",
    )
    if lock:
        query = query.with_for_update()
    batch = db.scalar(query)
    if batch is None:
        raise HTTPException(404, "Lote salarial no encontrado.")
    return batch


@app.post("/app/compliance/salary-import/batches/{batch_id}/progress")
async def save_salary_batch_progress(
    batch_id: int, request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    from .salary_import_view import checked_progress
    from .reop_month import import_observed
    batch = _salary_export_batch(db, user, batch_id, lock=True)
    if batch.authority != "REOP":
        raise HTTPException(422, "El seguimiento corresponde a REOP.")
    try:
        progress = checked_progress(await _json_object(request), batch.item_count)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    payload = json_dict(batch.payload_json)
    previous = payload.get("assistant_progress") or {}
    if previous.get("phase") != "imported" and progress != previous:
        payload["assistant_progress"] = progress
        if import_observed(progress) or import_observed(previous):
            payload["assistant_import_observed"] = True
        payload["assistant_observed_at"] = datetime.now(UTC).isoformat()
        batch.payload_json = json.dumps(payload, ensure_ascii=False)
        db.commit()
    return {"saved": True}


@app.post("/app/compliance/salary-import/export")
def salary_import_export(
    company_id: Annotated[int, Form()],
    period: Annotated[str, Form()],
    authority: Annotated[str, Form()],
    payment_code: Annotated[str, Form()] = "",
    other_category: Annotated[str, Form()] = "",
    rei_category: Annotated[str, Form()] = "",
    name_order: Annotated[str, Form()] = "",
    source_type: Annotated[str, Form()] = "auto",
    employee_id: Annotated[int | None, Form()] = None,
    confirmed: Annotated[str, Form()] = "",
    accept_partial: Annotated[str, Form()] = "",
    delivery: Annotated[str, Form()] = "download",
    reop_review: Annotated[str, Form()] = "",
    reuse_batch_id: Annotated[int | None, Form()] = None,
    settings_batch_id: Annotated[int | None, Form()] = None,
    ledger_digest: Annotated[str, Form()] = "",
    only_missing: Annotated[bool, Form()] = False,
    missing_patronal: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    """Entrega un archivo auditado para descargar o adjuntar desde Chrome."""
    from .official_salary_import import (
        MIME_REI, MIME_REOP, SalaryImportError, build_rei_txt,
        build_reop_xlsx, prepare_import,
    )
    from .reop_assistant import REOP_ASSISTANT_MAX_BYTES, reop_assistant_patronal, reop_assistant_review
    from .reop_ledger import select_delivery
    from .reop_month import read_month, payment_settings, submitted_documents

    if delivery not in {"download", "reop-browser"} or (delivery == "reop-browser" and authority != "REOP"):
        raise HTTPException(422, "Modo de entrega no válido para este organismo.")
    if confirmed != "si":
        raise HTTPException(400, "Confirmá la revisión antes de generar la planilla.")
    company = company_allowed(db, user, company_id)
    month = read_month(db, company.id, period) if authority == "REOP" else None
    payments = payment_settings(db, company.id, period, month, employee_id) if authority == "REOP" else {}
    if settings_batch_id is not None:
        saved = db.scalar(select(IntegrationBatch).where(IntegrationBatch.id == settings_batch_id,
            IntegrationBatch.company_id == company.id, IntegrationBatch.period == period,
            IntegrationBatch.authority == "REOP", IntegrationBatch.batch_type == "Importación de salarios"))
        if not saved or authority != "REOP":
            raise HTTPException(404, "Lote salarial no encontrado.")
        stored = json_dict(saved.payload_json)
        payments = {"default": stored.get("payment_code"), "overrides": stored.get("payment_overrides") or {},
                    "apply_group": bool(stored.get("apply_group"))}
    overrides = payments.get("overrides")
    apply_group = bool(payments.get("apply_group") and payments.get("default") == payment_code)
    if employee_id is not None:
        chosen = db.get(Employee, employee_id)
        if chosen is None or chosen.company_id != company.id:
            raise HTTPException(404, "Funcionario ajeno a la empresa.")
        if not chosen.ips_contributor:
            raise HTTPException(422, "Solo se exportan funcionarios con IPS Sí en Mantenimientos → Funcionarios.")
        if authority == "REI" and (chosen.status or "").strip().casefold() != "activo":
            raise HTTPException(422, "REI requiere un funcionario activo con IPS Sí.")
    try:
        rows, errors = prepare_import(
            db, company, period, authority, payment_code=payment_code,
            other_category=other_category, rei_category=rei_category,
            name_order=name_order, source_type=source_type, employee_id=employee_id, payment_overrides=overrides, apply_group=apply_group,
        )
    except SalaryImportError as exc:
        raise HTTPException(409, detail=" | ".join(exc.errors[:12])) from exc
    if errors:
        raise HTTPException(409, detail="Hay datos pendientes: " + " | ".join(errors[:12]))
    if only_missing or delivery == "reop-browser":
        if authority != "REOP":
            raise HTTPException(422, "El control de comunicaciones corresponde a REOP.")
        try:
            rows = select_delivery(rows, month.snapshots if month else {}, only_missing, ledger_digest,
                                   submitted=submitted_documents(db, company.id, period, storage), missing_patronal=missing_patronal)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    from .approved_salary_import import choose_salary_source, salary_excluded_records
    effective_source = choose_salary_source(
        db, company.id, period, source_type, employee_id=employee_id, authority=authority
    )
    exclusions = (
        salary_excluded_records(db, company.id, period, authority=authority)
        if effective_source == "approved" and employee_id is None else []
    )
    if exclusions and accept_partial != "si":
        raise HTTPException(
            409,
            f"Hay {len(exclusions)} legajo(s) sin cálculo aprobado que se excluirán. "
            "Confirmá explícitamente la declaración parcial o exportá un trabajador individual.",
        )
    if authority == "REI" and name_order not in {"apellido_primero", "nombre_primero"}:
        raise HTTPException(409, "Se requiere confirmar el orden de nombres del REI.")
    patronal = ""
    if only_missing or delivery == "reop-browser":
        patronal = reop_assistant_patronal(rows)
        if not patronal:
            raise HTTPException(409, "La carga con Chrome requiere una sola patronal por lote.")
        if reop_review != reop_assistant_review(rows, exclusions, effective_source):
            raise HTTPException(409, "Los datos pueden haber cambiado. Volvé a pulsar «Verificar archivo» y revisá la planilla.")
        if delivery != "reop-browser":
            patronal = ""
    review_hash = reop_assistant_review(rows, exclusions, effective_source)
    reused = reuse_batch_id is not None
    if reused:
        batch = _salary_export_batch(db, user, reuse_batch_id, lock=True)
        payload = json_dict(batch.payload_json)
        if (batch.company_id != company.id or batch.authority != authority or batch.period != period
            or payload.get("employee_scope_id") != employee_id or payload.get("review_hash") != review_hash
            or bool(payload.get("only_missing")) != only_missing):
            raise HTTPException(409, "El lote guardado corresponde a otros datos. Volvé a verificar la planilla.")
        if delivery == "reop-browser" and (
            batch.status != "Generado" or batch.receipt_file_name
            or payload.get("assistant_import_observed")
            or (payload.get("assistant_progress") or {}).get("phase") == "imported"
        ):
            raise HTTPException(409, "El lote ya tiene un resultado. Revisalo en REOP antes de realizar otra carga.")
        if batch.file_bytes is not None:
            content = bytes(batch.file_bytes)
        elif batch.storage_key and storage.exists(batch.storage_key):
            content = storage.get(batch.storage_key)
        else:
            raise HTTPException(404, "El archivo del lote no está disponible.")
        if hashlib.sha256(content).hexdigest() != batch.file_sha256:
            raise HTTPException(409, "El archivo guardado difiere de su huella.")
    else:
        content = build_reop_xlsx(rows) if authority == "REOP" else build_rei_txt(rows)
    if patronal and len(content) > REOP_ASSISTANT_MAX_BYTES:
        raise HTTPException(413, "La planilla supera los 5 MB del asistente. Usá «Descargar Excel REOP».")
    media = MIME_REOP if authority == "REOP" else MIME_REI
    extension = "xlsx" if authority == "REOP" else "txt"
    safe_ruc = re.sub(r"[^A-Za-z0-9_-]+", "-", company.ruc or str(company.id))
    scope = f"_legajo-{employee_id}" if employee_id is not None else ""
    suffix = "_faltantes" if only_missing else ""
    file_name = f"{authority.lower()}_salarios_{safe_ruc}_{period}{scope}{suffix}.{extension}"
    if not reused:
        batch = register_batch(
            db, company=company, authority=authority, batch_type="Importación de salarios",
            period=period, content=content, created_by=user.email,
        )
        batch.file_name = file_name
        batch.item_count = len(rows)
    payload = json_dict(batch.payload_json) if reused else {
        "source_type": effective_source,
        "employee_scope_id": employee_id,
        "excluded_calculation_ids": [item["calculation_id"] for item in exclusions],
        "partial_export_confirmed": bool(exclusions),
        "format": "REOP-32-col-2025" if authority == "REOP" else "REI-txt-referencia-2016",
        "delivery": delivery,
        "payment_code": payment_code if authority == "REOP" else None,
        "payment_overrides": overrides or {},
        "apply_group": apply_group,
        "only_missing": only_missing,
        "missing_patronal": missing_patronal if only_missing else "",
        "reop_documents": [[str(row[0]), str(row[1])] for row in rows] if authority == "REOP" else [],
        "other_category": other_category if authority == "REOP" else None,
        "name_order": name_order if authority == "REI" else None,
        "rei_category": rei_category if authority == "REI" else None,
        "status_note": "Exportación local para revisión; no presentación oficial.",
        "review_hash": review_hash,
    }
    if patronal and not payload.get("assistant_resume_key"):
        payload["assistant_resume_key"] = secrets.token_urlsafe(32)
    batch.payload_json = json.dumps(payload, ensure_ascii=False)
    if not reused:
        key = f"integrations/{company.id}/salary-import/batch-{batch.id}.{extension}"
        storage.put(key, content, media)
        batch.storage_key = key
        batch.file_bytes = content if settings.storage_backend == "local" else None
    write_audit(
        db, user, "reutilizar_importacion_salarios" if reused else "exportar_importacion_salarios",
        "lote_integracion", str(batch.id),
        f"{authority} · {period} · {len(rows)} empleados · SHA-256 {batch.file_sha256}",
    )
    db.commit()
    headers = {"Content-Disposition": f'attachment; filename="{file_name}"',
               "Cache-Control": "no-store", "X-Integration-Batch-Id": str(batch.id)}
    if patronal:
        headers.update({"X-REOP-Patronal": patronal, "X-REOP-Period": period,
                        "X-REOP-Rows": str(len(rows)), "X-REOP-SHA256": batch.file_sha256,
                        "X-REOP-Resume-Key": payload["assistant_resume_key"]})
    return Response(
        content=content, media_type=media, headers=headers,
    )


@app.get("/app/compliance/export/reop-annual.xlsx")
def show_reop_annual_export(
    company_id: int,
    year: int | None = None,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    suffix = f"&year={year}" if year is not None else ""
    return RedirectResponse(
        f"/app/compliance?company_id={company.id}&tab=controls{suffix}#resumen-anual",
        status_code=303,
    )


@app.post("/app/compliance/export/reop-annual.xlsx")
def export_reop_annual(
    company_id: Annotated[int, Form()],
    year: Annotated[int, Form()],
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    company = company_allowed(db, user, company_id)
    if not 2000 <= year <= current_paraguay_date().year:
        raise HTTPException(400, "Seleccioná un ejercicio válido.")
    content = build_reop_annual_workbook(db, company, year)
    batch = register_batch(
        db,
        company=company,
        authority="REOP",
        batch_type="Resumen anual interno",
        period=str(year),
        content=content,
        created_by=user.email,
    )
    batch.file_name = f"resumen_laboral_{year}_lote-{batch.id}.xlsx"
    key = f"integrations/{company.id}/annual/{batch.file_name}"
    storage.put(key, content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    batch.storage_key = key
    # The configured local backend is not a durable file store on Render free.
    batch.file_bytes = content if settings.storage_backend == "local" else None
    write_audit(db, user, "exportar", "resumen_laboral_anual", str(batch.id), str(year))
    db.commit()
    return RedirectResponse(
        f"/app/compliance?company_id={company.id}&tab=batches&batch_id={batch.id}&created_batch=1",
        status_code=303,
    )


@app.get("/app/compliance/batches/{batch_id}/download")
def download_integration_batch(
    batch_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    batch = db.get(IntegrationBatch, batch_id)
    if not batch or batch.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if batch.file_bytes is not None:
        content = bytes(batch.file_bytes)
    elif batch.storage_key and storage.exists(batch.storage_key):
        content = storage.get(batch.storage_key)
    else:
        root = UPLOAD_DIR.resolve()
        candidate = (UPLOAD_DIR / batch.storage_key).resolve() if batch.storage_key else root
        if not batch.storage_key or root not in candidate.parents or not candidate.is_file():
            raise HTTPException(404, "El archivo del lote no está disponible.")
        content = candidate.read_bytes()
    if batch.file_sha256 and hashlib.sha256(content).hexdigest() != batch.file_sha256:
        raise HTTPException(409, "El archivo almacenado difiere de la huella registrada para este lote.")
    write_audit(db, user, "descargar", "lote_integracion", str(batch.id), batch.file_name)
    extension = Path(batch.file_name).suffix.lower()
    media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    if extension == ".txt":
        media_type = "text/plain; charset=windows-1252"
    elif extension == ".csv":
        encoding = json_dict(batch.payload_json).get("csv_encoding")
        media_type = "text/csv; charset=windows-1252" if encoding == "cp1252" else "text/csv; charset=utf-8"
    db.commit()
    return StreamingResponse(
        io.BytesIO(content),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{safe_filename(batch.file_name)}"',
                 "Cache-Control": "no-store"},
    )


@app.post("/app/compliance/batches/{batch_id}/receipt")
async def upload_integration_receipt(
    batch_id: int,
    status_value: Annotated[str, Form(alias="status")] = "Presentado",
    external_reference: Annotated[str, Form()] = "",
    result_detail: Annotated[str, Form()] = "",
    return_to_center: Annotated[str, Form()] = "",
    receipt: UploadFile | None = File(None),
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    batch = db.get(IntegrationBatch, batch_id, with_for_update=True)
    if not batch or batch.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    if status_value not in {"Presentado", "Aceptado", "Observado", "Rechazado"}:
        raise HTTPException(400, "Estado inválido.")
    if batch.batch_type == "Resumen anual interno":
        raise HTTPException(409, "El resumen anual interno se archiva en Digit Laboral. Los libros oficiales se confirman en REOP.")
    if status_value not in INTEGRATION_BATCH_STATUS_TRANSITIONS.get(batch.status, set()):
        raise HTTPException(409, f"No se puede cambiar el lote de {batch.status} a {status_value}.")
    reference_value = clean_text(external_reference, max_length=160) or batch.external_reference
    content: bytes | None = None
    content_type = ""
    extension = ""
    if receipt and receipt.filename:
        content = await receipt.read(MAX_UPLOAD_SIZE + 1)
        if len(content) > MAX_UPLOAD_SIZE:
            raise HTTPException(413, "El comprobante supera el máximo permitido.")
        if not content:
            raise HTTPException(400, "El archivo de comprobante está vacío.")
        content_type = (receipt.content_type or "application/octet-stream").lower()
        signatures = {
            "application/pdf": (b"%PDF-", "pdf"),
            "image/png": (b"\x89PNG\r\n\x1a\n", "png"),
            "image/jpeg": (b"\xff\xd8\xff", "jpg"),
        }
        if content_type not in signatures:
            raise HTTPException(415, "El comprobante debe ser PDF, PNG o JPG.")
        signature, extension = signatures[content_type]
        if not content.startswith(signature):
            raise HTTPException(415, "El contenido no corresponde al tipo de comprobante declarado.")
    linked_events = list(db.scalars(
        select(ComplianceEvent).where(ComplianceEvent.batch_id == batch.id, ComplianceEvent.company_id == batch.company_id)
        .order_by(ComplianceEvent.id).with_for_update()
    ))
    has_receipt = bool(
        batch.receipt_storage_key or batch.receipt_bytes is not None or
        any(event.receipt_storage_key for event in linked_events)
    )
    if not reference_value and content is None and not has_receipt:
        raise HTTPException(400, "Registrá la referencia del portal o adjuntá el comprobante.")
    for event in linked_events:
        if not can_transition_compliance_status(event.status, status_value):
            raise HTTPException(409, f"La comunicación #{event.id} no admite el cambio de estado solicitado.")

    receipt_key = ""
    if content is not None:
        receipt_key = f"integrations/{batch.company_id}/receipts/batch-{batch.id}.{extension}"
        if has_receipt:
            receipt_key = f"integrations/{batch.company_id}/receipts/batch-{batch.id}-{hashlib.sha256(content).hexdigest()}.{extension}"
        storage.put(receipt_key, content, content_type)
        batch.receipt_storage_key = receipt_key
        batch.receipt_bytes = content if settings.storage_backend == "local" else None
        batch.receipt_content_type = content_type
        batch.receipt_file_name = safe_filename(receipt.filename or f"comprobante-lote-{batch.id}.{extension}")

    previous_batch_status = batch.status
    now = datetime.now(UTC)
    batch.status = status_value
    batch.external_reference = reference_value
    clean_result_detail = clean_text(result_detail, max_length=3000)
    if status_value in {"Observado", "Rechazado"}:
        batch.error_message = clean_result_detail or batch.error_message or f"Revisá el resultado en {batch.authority} antes de preparar un nuevo intento."
    elif status_value in {"Presentado", "Aceptado"}:
        batch.error_message = ""
    if status_value == "Presentado" and previous_batch_status != "Presentado":
        batch.submitted_at = now
    if status_value == "Aceptado" and previous_batch_status != "Aceptado":
        batch.approved_by = user.email
    for event in linked_events:
        previous_event_status = event.status
        event.status = status_value
        event.external_reference = reference_value
        if receipt_key:
            event.receipt_storage_key = receipt_key
        if status_value == "Presentado" and previous_event_status != "Presentado":
            event.submitted_at = now
        if status_value == "Aceptado" and previous_event_status != "Aceptado":
            event.approved_by = user.email
    audit_detail = status_value
    if clean_result_detail:
        audit_detail += f" · {clean_result_detail[:500]}"
    write_audit(db, user, "registrar", "comprobante_integracion", str(batch.id), audit_detail)
    db.commit()
    if batch.calculation_record_id and return_to_center != "si":
        return RedirectResponse(
            f"/app/reports/liquidaciones-salarios/{batch.calculation_record_id}?reop_batch={batch.id}&receipt=1",
            status_code=303,
        )
    return RedirectResponse(
        f"/app/compliance?company_id={batch.company_id}&tab=batches&batch_id={batch.id}&receipt=1",
        status_code=303,
    )


@app.post("/app/compliance/events/{event_id}/retry")
def retry_compliance_event(
    event_id: int,
    batch_id: Annotated[int, Form()],
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    batch = db.get(IntegrationBatch, batch_id, with_for_update=True)
    if not batch or batch.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)
    event = db.get(ComplianceEvent, event_id, with_for_update=True)
    if not event or event.company_id != batch.company_id or event.batch_id != batch.id:
        raise HTTPException(404)
    if batch.status not in {"Observado", "Rechazado"} or event.status != batch.status:
        raise HTTPException(409, "Solo se puede corregir una comunicación de un lote observado o rechazado.")
    if event.receipt_storage_key and not batch.receipt_storage_key:
        batch.receipt_storage_key = event.receipt_storage_key
    event.batch_id = None
    event.status = "Borrador"
    event.external_reference = ""
    event.receipt_storage_key = ""
    event.submitted_at = None
    event.approved_by = ""
    write_audit(db, user, "reabrir", "comunicacion_oficial", str(event.id), f"Lote anterior #{batch.id} · {batch.status}")
    db.commit()
    return RedirectResponse(
        f"/app/compliance?company_id={event.company_id}&authority={event.authority}&event_id={event.id}&reopened=1",
        status_code=303,
    )


@app.get("/app/compliance/batches/{batch_id}/receipt")
def download_integration_batch_receipt(
    batch_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    batch = db.get(IntegrationBatch, batch_id)
    if not batch or batch.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404)

    receipt_key = batch.receipt_storage_key or ""
    download_name = batch.receipt_file_name or ""
    if batch.receipt_bytes is not None:
        content = bytes(batch.receipt_bytes)
        content_type = batch.receipt_content_type or "application/octet-stream"
        extension = Path(download_name).suffix.lower().lstrip(".")
    else:
        linked_key = db.scalar(
            select(ComplianceEvent.receipt_storage_key)
            .where(ComplianceEvent.batch_id == batch.id, ComplianceEvent.receipt_storage_key != "")
            .order_by(ComplianceEvent.id.desc())
            .limit(1)
        )
        candidates = [
            receipt_key,
            linked_key or "",
            *(f"integrations/{batch.company_id}/receipts/batch-{batch.id}.{ext}" for ext in ("pdf", "png", "jpg")),
        ]
        selected_key = ""
        content = b""
        root = UPLOAD_DIR.resolve()
        for key in candidates:
            if not key:
                continue
            if storage.exists(key):
                selected_key = key
                content = storage.get(key)
                break
            local_candidate = (UPLOAD_DIR / key).resolve()
            if root in local_candidate.parents and local_candidate.is_file():
                selected_key = key
                content = local_candidate.read_bytes()
                break
        if not selected_key:
            raise HTTPException(404, "El comprobante del lote no está disponible.")
        receipt_key = selected_key
        extension = Path(download_name or receipt_key).suffix.lower().lstrip(".")
        content_type = batch.receipt_content_type if batch.receipt_storage_key else ""
        if not content_type:
            content_type = {
                "pdf": "application/pdf",
                "png": "image/png",
                "jpg": "image/jpeg",
                "jpeg": "image/jpeg",
            }.get(extension, "application/octet-stream")
    if not download_name:
        extension = extension or receipt_key.lower().rsplit(".", 1)[-1]
        download_name = f"comprobante-lote-{batch.id}.{extension or 'bin'}"
    write_audit(db, user, "descargar", "comprobante_integracion", str(batch.id), batch.file_name)
    db.commit()
    return StreamingResponse(
        io.BytesIO(content),
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{safe_filename(download_name)}"'},
    )

@app.get("/app/labor-code", response_class=HTMLResponse)
def labor_code_page(
    request: Request, q: str = "", book: str = "", title: str = "", chapter: str = "",
    status_filter: str = "", article: str = "", page: int = 1,
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    sync_error = ""
    if request.query_params.get("sync_error") == "1":
        sync_error = "No se pudo completar la actualización. Se conservó la biblioteca anterior."
    count = db.scalar(select(func.count(LaborArticle.id))) or 0
    if count < 400:
        try:
            sync_labor_code(db, force=True)
        except Exception:
            db.rollback()
            sync_error = "No se pudo sincronizar ahora. Se conservó la biblioteca anterior."

    records = list(db.scalars(select(LaborArticle)))
    records.sort(key=lambda item: article_sort_key(item.article_number))
    all_items = [_labor_article_view(item) for item in records]
    outline = _labor_outline(all_items)
    books = list(OrderedDict((item["book_code"], item["book_name"]) for item in all_items if item["book_code"]).items())
    titles = list(OrderedDict((item["title_code"], item["title_name"]) for item in all_items if item["title_code"] and (not book or item["book_code"] == book)).items())
    chapters = list(OrderedDict((item["chapter_code"], item["chapter_name"]) for item in all_items if item["chapter_code"] and (not book or item["book_code"] == book) and (not title or item["title_code"] == title)).items())
    query_norm = normalize_search(q)
    article_norm = normalize_search(article).replace("articulo", "").replace("art.", "").strip()
    filtered = []
    for item in all_items:
        if book and item["book_code"] != book: continue
        if title and item["title_code"] != title: continue
        if chapter and item["chapter_code"] != chapter: continue
        if status_filter == "vigente" and item["is_repealed"]: continue
        if status_filter == "modificado" and not item["is_modified"]: continue
        if status_filter == "derogado" and not item["is_repealed"]: continue
        searchable = " ".join(str(item.get(key, "")) for key in ("number","body","heading","book_name","title_name","chapter_name","content_status","amendment_note","law_number"))
        if query_norm and query_norm not in normalize_search(searchable): continue
        if article_norm and article_norm != normalize_search(item["number"]): continue
        filtered.append(item)
    per_page = 20
    total = len(filtered)
    pages = max(1, math.ceil(total / per_page))
    page = min(max(1, page), pages)
    offset = (page - 1) * per_page
    visible = filtered[offset:offset + per_page]
    stats = {
        "total": len(all_items), "modified": sum(item["is_modified"] for item in all_items),
        "repealed": sum(item["is_repealed"] for item in all_items), "books": len(outline),
        "reviewed_at": max((item["reviewed_at"] for item in all_items if item["reviewed_at"]), default=None),
    }
    return render(
        request, "labor_code_v17.html", db, user,
        articles=visible, outline=outline, books=books, titles=titles, chapters=chapters,
        q=q, selected_book=book, selected_title=title, selected_chapter=chapter,
        status_filter=status_filter, article_query=article, page=page, pages=pages, total=total,
        result_start=offset + 1, result_end=offset + len(visible), stats=stats,
        source_registry=SOURCE_REGISTRY, sync_error=sync_error, synced=request.query_params.get("synced") == "1",
    )


@app.post("/app/labor-code/sync")
def labor_code_sync_action(
    confirm: Annotated[str, Form()] = "",
    user: User = Depends(require_user), db: Session = Depends(get_db),
):
    if user.role not in {"administrador", "contador", "superadmin"}:
        raise HTTPException(403, "No tiene permiso para actualizar la biblioteca jurídica.")
    if confirm != "sync":
        raise HTTPException(400, "Confirmación inválida.")
    try:
        result = sync_labor_code(db, force=True)
        write_audit(db, user, "sincronizar", "codigo_laboral", "Ley 213/1993", f"{result.article_count} artículos; {result.modified_count} modificados; {result.repealed_count} derogados")
        db.commit()
        return RedirectResponse("/app/labor-code?synced=1", status_code=303)
    except Exception:
        db.rollback()
        return RedirectResponse("/app/labor-code?sync_error=1", status_code=303)


@app.get("/app/parameters", response_class=HTMLResponse)
def parameters_page(request: Request, user: User = Depends(require_roles("administrador")), db: Session = Depends(get_db)):
    parameters = list(db.scalars(select(LaborParameter).where(LaborParameter.active.is_(True)).order_by(LaborParameter.label)))
    return render(request, "parameters.html", db, user, parameters=parameters)


def _audit_filtered_query(
    studio_id: int | None,
    *,
    q: str = "",
    user_email: str = "",
    action: str = "",
    entity: str = "",
    date_from: str = "",
    date_to: str = "",
):
    query = select(AuditLog).where(AuditLog.studio_id == studio_id) if studio_id else select(AuditLog).where(False)
    search = clean_text(q, max_length=160)
    if search:
        pattern = f"%{search}%"
        query = query.where(or_(
            AuditLog.user_email.ilike(pattern),
            AuditLog.action.ilike(pattern),
            AuditLog.entity.ilike(pattern),
            AuditLog.entity_id.ilike(pattern),
            AuditLog.detail.ilike(pattern),
        ))
    for column, raw in (
        (AuditLog.user_email, user_email),
        (AuditLog.action, action),
        (AuditLog.entity, entity),
    ):
        value = clean_text(raw, max_length=180)
        if value:
            query = query.where(column.ilike(f"%{value}%"))
    start_date = _parse_optional_form_date(date_from, "fecha inicial")
    end_date = _parse_optional_form_date(date_to, "fecha final")
    if start_date and end_date and end_date < start_date:
        raise HTTPException(400, "La fecha final no puede ser anterior a la fecha inicial.")
    if start_date:
        query = query.where(AuditLog.created_at >= datetime.combine(start_date, datetime.min.time()))
    if end_date:
        query = query.where(AuditLog.created_at <= datetime.combine(end_date, datetime.max.time()))
    return query


@app.get("/app/audit", response_class=HTMLResponse)
def audit_page(
    request: Request,
    q: str = "",
    user_email: str = "",
    action: str = "",
    entity: str = "",
    date_from: str = "",
    date_to: str = "",
    page: int = 1,
    user: User = Depends(require_roles("administrador")),
    db: Session = Depends(get_db),
):
    query = _audit_filtered_query(
        user.studio_id, q=q, user_email=user_email, action=action, entity=entity,
        date_from=date_from, date_to=date_to,
    )
    total_count = db.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
    page_size = 50
    total_pages = max(1, (total_count + page_size - 1) // page_size)
    current_page = max(1, min(page, total_pages))
    logs = list(db.scalars(
        query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .limit(page_size).offset((current_page - 1) * page_size)
    ))
    filters = {
        "q": clean_text(q, max_length=160),
        "user_email": clean_text(user_email, max_length=180),
        "action": clean_text(action, max_length=120),
        "entity": clean_text(entity, max_length=80),
        "date_from": date_from,
        "date_to": date_to,
    }
    return render(
        request, "audit.html", db, user, logs=logs, filters=filters,
        total_count=total_count, current_page=current_page, total_pages=total_pages,
        page_size=page_size,
    )


@app.get("/app/audit/integrity", response_class=HTMLResponse)
def integrity_audit_page(request: Request, company_id: OptionalQueryId = None,
                         period: str = "", category: str = "", severity: str = "", page: int = 1,
                         user: User = Depends(require_roles("administrador")), db: Session = Depends(get_db)):
    from .integrity_audit import scan_company, CATEGORIES, SEVERITIES
    company_ids = company_ids_for_user(db, user)
    companies = seed_choices(db, select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name),
                             Company, request=request) if company_ids else []
    today = current_paraguay_date()
    period = period or today.strftime("%Y-%m")
    if category and category not in CATEGORIES or severity and severity not in SEVERITIES:
        raise HTTPException(422, "Filtro de auditoría inválido.")
    company = company_allowed(db, user, company_id) if company_id is not None else None
    report = None
    findings = []
    pager = None
    if company is not None:
        try:
            report = scan_company(db, company.id, period, today)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        findings = [r for r in report["findings"] if (not category or r["category"] == category)
                    and (not severity or r["severity"] == severity)]
        pager = Pagination("/app/audit/integrity", len(findings), page, 50,
                           {"company_id":company.id,"period":period,"category":category,"severity":severity})
        findings = findings[pager.offset:pager.offset+pager.page_size]
    return render(request, "integrity_audit.html", db, user, companies=companies, selected_company=company,
                  period=period, category=category, severity=severity, categories=CATEGORIES,
                  severities=SEVERITIES, report=report, findings=findings, pager=pager)


@app.get("/app/audit/export.csv")
def export_audit_csv(
    q: str = "",
    user_email: str = "",
    action: str = "",
    entity: str = "",
    date_from: str = "",
    date_to: str = "",
    user: User = Depends(require_roles("administrador")),
    db: Session = Depends(get_db),
):
    query = _audit_filtered_query(
        user.studio_id, q=q, user_email=user_email, action=action, entity=entity,
        date_from=date_from, date_to=date_to,
    )
    items = list(db.scalars(query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Fecha", "Usuario", "Acción", "Entidad", "ID", "Detalle"])
    for item in items:
        writer.writerow([_csv_safe_cell(value) for value in [
            item.created_at.strftime("%d/%m/%Y %H:%M"),
            item.user_email,
            item.action,
            item.entity,
            item.entity_id or "",
            item.detail or "",
        ]])
    write_audit(db, user, "exportar", "auditoria", str(user.studio_id or ""), f"{len(items)} movimientos")
    db.commit()
    output_name = safe_download_name("Auditoria Digit Laboral", date.today().isoformat(), "csv")
    return StreamingResponse(
        iter(["\ufeff" + output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(output_name)}"},
    )


@app.get("/app/export/studio.zip")
def export_studio_backup(
    user: User = Depends(require_roles("administrador")), db: Session = Depends(get_db),
):
    studio = db.get(Studio, user.studio_id)
    if not studio:
        raise HTTPException(404)
    payload = build_studio_export(db, studio, UPLOAD_DIR)
    filename = safe_download_name(f"Respaldo completo {studio.name} {date.today().isoformat()}", "", "zip")
    write_audit(db, user, "exportar", "respaldo_estudio", str(studio.id), filename)
    db.commit()
    return StreamingResponse(
        io.BytesIO(payload), media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/app/export/employees.csv")
def export_employees(user: User = Depends(require_user), db: Session = Depends(get_db)):
    company_ids = company_ids_for_user(db, user)
    employees = db.execute(
        select(Employee, salary_amount_on(current_paraguay_date()))
        .where(Employee.company_id.in_(company_ids)).order_by(Employee.full_name)
    ) if company_ids else ()
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Empresa", "RUC", "Funcionario", "Documento", "Cargo", "Ingreso", "Salario", "IPS", "Estado"])
    for item, current_salary in employees:
        writer.writerow([_csv_safe_cell(value) for value in [item.company.legal_name, item.company.ruc, item.full_name, item.document_number, item.position, item.admission_date.isoformat(), current_salary, "Sí" if item.ips_contributor else "No", item.status]])
    data = output.getvalue().encode("utf-8-sig")
    return StreamingResponse(io.BytesIO(data), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=funcionarios_digit_laboral.csv"})


@app.get("/admin", response_class=HTMLResponse)
def admin_dashboard(request: Request, user: User = Depends(require_roles("superadmin")), db: Session = Depends(get_db)):
    studios = list(db.scalars(select(Studio).order_by(Studio.created_at.desc())))
    requests_list = list(db.scalars(select(ActivationRequest).order_by(ActivationRequest.created_at.desc())))
    total_companies = db.scalar(select(func.count(Company.id))) or 0
    total_users = db.scalar(select(func.count(User.id))) or 0
    payments = list(db.scalars(select(StudioPayment).order_by(StudioPayment.payment_date.desc(), StudioPayment.id.desc()).limit(100)))
    monthly_revenue = sum(item.amount for item in payments if item.payment_date.year == date.today().year and item.payment_date.month == date.today().month and item.status == "Confirmado")
    return render(request, "admin.html", db, user, studios=studios, requests_list=requests_list, total_companies=total_companies, total_users=total_users, payments=payments, monthly_revenue=monthly_revenue)


@app.post("/admin/studios")
def admin_create_studio(
    name: Annotated[str, Form()],
    owner_name: Annotated[str, Form()],
    owner_email: Annotated[str, Form()],
    temporary_password: Annotated[str, Form()],
    plan_name: Annotated[str, Form()] = "Inicial",
    company_limit: Annotated[int, Form()] = 5,
    phone: Annotated[str, Form()] = "",
    user: User = Depends(require_roles("superadmin")),
    db: Session = Depends(get_db),
):
    strength_error = password_strength_error(temporary_password)
    if strength_error:
        return RedirectResponse(f"/admin?password_error={quote(strength_error)}", status_code=303)
    studio = Studio(name=name.strip(), phone=phone.strip(), plan_name=plan_name, company_limit=max(1, company_limit), payment_status="Activo")
    db.add(studio)
    try:
        db.flush()
        owner = User(studio_id=studio.id, full_name=owner_name.strip(), email=owner_email.strip().lower(), password_hash=hash_password(temporary_password), role="administrador", must_change_password=True)
        db.add(owner)
        db.flush()
        get_or_create_security(db, owner)
    except IntegrityError:
        db.rollback()
        return RedirectResponse("/admin?duplicate=1", status_code=303)
    write_audit(db, user, "crear", "estudio", str(studio.id), studio.name)
    db.commit()
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/studios/{studio_id}/status")
def admin_studio_status(
    studio_id: int,
    active: Annotated[str, Form()],
    payment_status: Annotated[str, Form()],
    company_limit: Annotated[int, Form()],
    user: User = Depends(require_roles("superadmin")),
    db: Session = Depends(get_db),
):
    studio = db.get(Studio, studio_id)
    if not studio:
        raise HTTPException(404)
    studio.active = active == "true"
    studio.payment_status = payment_status
    studio.company_limit = max(1, company_limit)
    write_audit(db, user, "actualizar", "estudio", str(studio.id), f"{payment_status} / {company_limit}")
    db.commit()
    return RedirectResponse("/admin", status_code=303)


@app.post("/admin/studios/{studio_id}/payments")
def admin_add_payment(
    studio_id: int, amount: Annotated[int, Form()], period: Annotated[str, Form()],
    payment_date: Annotated[date, Form()], method: Annotated[str, Form()] = "Transferencia",
    reference: Annotated[str, Form()] = "", status_value: Annotated[str, Form(alias="status")] = "Confirmado",
    notes: Annotated[str, Form()] = "", user: User = Depends(require_roles("superadmin")),
    db: Session = Depends(get_db),
):
    studio = db.get(Studio, studio_id)
    if not studio:
        raise HTTPException(404)
    item = StudioPayment(
        studio_id=studio.id, amount=max(0, amount), period=period.strip(), payment_date=payment_date,
        method=method.strip(), reference=reference.strip(), status=status_value, notes=notes.strip(),
    )
    db.add(item)
    if status_value == "Confirmado":
        studio.payment_status = "Activo"
        studio.active = True
    write_audit(db, user, "registrar", "pago_estudio", str(studio.id), f"Gs. {format_gs(item.amount)} · {item.period}")
    db.commit()
    return RedirectResponse("/admin?payment=1", status_code=303)


@app.post("/admin/activation/{request_id}/status")
def admin_activation_status(
    request_id: int,
    status_value: Annotated[str, Form(alias="status")],
    user: User = Depends(require_roles("superadmin")),
    db: Session = Depends(get_db),
):
    item = db.get(ActivationRequest, request_id)
    if not item:
        raise HTTPException(404)
    item.status = status_value
    write_audit(db, user, "actualizar", "solicitud_activacion", str(item.id), status_value)
    db.commit()
    return RedirectResponse("/admin", status_code=303)


@app.get("/health")
def health():
    return {"status": "ok", "app": settings.app_name, "environment": settings.environment, "version": APP_VERSION}


@app.get("/health/live")
def health_live():
    return {"status": "alive", "version": APP_VERSION}


@app.get("/health/ready")
def health_ready(db: Session = Depends(get_db)):
    checks = {"database": "ok", "migrations": "ok", "storage": settings.storage_backend}
    try:
        db.execute(select(func.count(User.id)))
        migration_revision = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
        if not migration_revision:
            checks["migrations"] = "missing"
    except Exception as exc:
        logger.exception("Readiness check failed")
        return JSONResponse(
            {"status": "not_ready", "checks": {**checks, "database": "error"}, "detail": str(exc)[:180]},
            status_code=503,
        )
    warnings = [*settings.production_issues(), *postgres_rls_role_issues()]
    return {"status": "ready" if not warnings else "degraded", "checks": checks, "warnings": warnings, "version": APP_VERSION}



# REST resources for annual vacation balances and aguinaldo records already exposed in the UI.
VACATION_API_STATUSES = {"Pendiente", "Aprobada", "Completada", "Cancelada"}
AGUINALDO_API_STATUSES = {"Borrador", "Revisar", "Aprobado", "Pagado", "Anulado"}


def _employee_in_user_scope(db: Session, user: User, employee_id: int) -> Employee:
    employee = db.get(Employee, employee_id)
    if not employee or employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Funcionario no encontrado.")
    return employee


def _vacation_api_record(item: Vacation) -> dict:
    return {
        "id": item.id,
        "company_id": item.employee.company_id,
        "employee_id": item.employee_id,
        "employee_name": item.employee.full_name,
        "period_year": item.period_year,
        "entitled_days": item.entitled_days,
        "used_days": item.used_days,
        "balance_days": item.entitled_days - item.used_days,
        "start_date": item.start_date.isoformat() if item.start_date else None,
        "end_date": item.end_date.isoformat() if item.end_date else None,
        "status": item.status,
        "notes": item.notes or "",
        "paid_amount": item.paid_amount,
        "payment_date": item.payment_date.isoformat() if item.payment_date else None,
        "created_at": item.created_at.isoformat() if item.created_at else None,
    }


def _aguinaldo_api_record(item: Aguinaldo) -> dict:
    return {
        "id": item.id,
        "company_id": item.employee.company_id,
        "employee_id": item.employee_id,
        "employee_name": item.employee.full_name,
        "year": item.year,
        "total_remunerations": item.total_remunerations,
        "calculated_amount": item.calculated_amount,
        "status": item.status,
        "notes": item.notes or "",
        "created_at": item.created_at.isoformat() if item.created_at else None,
    }


def _api_date(value, label: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise HTTPException(422, f"{label} debe ser una fecha válida en formato AAAA-MM-DD.") from None


def _api_int(value, label: str, *, minimum: int = 0, maximum: int = 2147483647) -> int:
    if isinstance(value, bool):
        raise HTTPException(422, f"{label} debe ser un número entero.")
    try:
        result = int(str(value))
    except (TypeError, ValueError):
        raise HTTPException(422, f"{label} debe ser un número entero.") from None
    if str(value).strip() not in {str(result), f"+{result}"} or not minimum <= result <= maximum:
        raise HTTPException(422, f"{label} debe estar entre {minimum} y {maximum}.")
    return result


@app.get("/api/vacations")
def api_list_vacations(
    company_id: int | None = None,
    employee_id: int | None = None,
    year: int | None = None,
    limit: int = 100,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    if not 1 <= limit <= 500:
        raise HTTPException(422, "El límite debe estar entre 1 y 500.")
    query = select(Vacation).join(Employee).where(Employee.company_id.in_(company_ids)) if company_ids else select(Vacation).where(False)
    if company_id:
        if company_id not in company_ids:
            raise HTTPException(404, "Empresa no encontrada.")
        query = query.where(Employee.company_id == company_id)
    if employee_id:
        employee = _employee_in_user_scope(db, user, employee_id)
        if company_id and employee.company_id != company_id:
            raise HTTPException(422, "El funcionario no pertenece a la empresa indicada.")
        query = query.where(Vacation.employee_id == employee_id)
    if year is not None:
        query = query.where(Vacation.period_year == year)
    items = list(db.scalars(query.order_by(Vacation.period_year.desc(), Vacation.created_at.desc()).limit(limit)))
    return {"items": [_vacation_api_record(item) for item in items], "count": len(items), "limit": limit}


@app.post("/api/vacations", status_code=201)
async def api_create_vacation(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(400, "Se esperaba un cuerpo JSON válido.") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "El cuerpo debe ser un objeto JSON.")
    employee = _employee_in_user_scope(db, user, _api_int(payload.get("employee_id"), "employee_id", minimum=1))
    employee = db.scalar(select(Employee).where(Employee.id==employee.id,
        Employee.company_id.in_(company_ids_for_user(db,user))).with_for_update().execution_options(populate_existing=True))
    if employee is None:
        raise HTTPException(404,"Funcionario no encontrado.")
    today = current_paraguay_date()
    year = _api_int(payload.get("period_year", today.year), "period_year", minimum=1990, maximum=today.year + 2)
    entitled = _api_int(payload.get("entitled_days", 0), "entitled_days", maximum=365)
    used = _api_int(payload.get("used_days", 0), "used_days", maximum=365)
    if used > entitled:
        raise HTTPException(422, "Los días utilizados no pueden superar los días concedidos.")
    start = _api_date(payload.get("start_date"), "start_date")
    end = _api_date(payload.get("end_date"), "end_date")
    if bool(start) != bool(end):
        raise HTTPException(422, "Ingresá ambas fechas del periodo de vacaciones.")
    if start and end and end < start:
        raise HTTPException(422, "La fecha de fin no puede ser anterior a la fecha de inicio.")
    status_value = str(payload.get("status") or "Pendiente").strip()
    if status_value not in VACATION_API_STATUSES - {"Cancelada"}:
        raise HTTPException(422, "El estado de vacaciones no es válido para un nuevo registro.")
    notes = str(payload.get("notes") or "").strip()
    if len(notes) > 3000:
        raise HTTPException(422, "Las observaciones superan el máximo de 3.000 caracteres.")
    payment_amount = None
    payment_on = _api_date(payload.get("payment_date"), "payment_date")
    if payload.get("paid_amount") not in (None, ""):
        payment_amount = _api_int(payload["paid_amount"], "paid_amount", minimum=1, maximum=1000000000000)
        if payment_on is None:
            raise HTTPException(422, "La fecha real del pago vacacional es obligatoria.")
    from .vacation_control import duplicate_go
    if duplicate_go(db, employee.id, start, end, status_value):
        raise HTTPException(409, "Ya existe un goce aprobado o completado con las mismas fechas.")
    item = Vacation(employee_id=employee.id, period_year=year, entitled_days=entitled, used_days=used,
                    start_date=start, end_date=end, status=status_value, notes=notes,
                    paid_amount=payment_amount, payment_date=payment_on)
    from .models import EmploymentVacationLink
    from .vacation_control import current_vacation_link
    try:
        vacation_link_id=current_vacation_link(db,employee,item)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    db.add(item)
    db.flush()
    if vacation_link_id is not None:
        db.add(EmploymentVacationLink(employment_period_id=vacation_link_id,vacation_id=item.id,
            reason="Movimiento nuevo registrado en el vínculo vigente por API",created_by=user.email))
    if start:
        from .vacation_planning import document_snapshot
        return_date = _api_date(payload.get("return_date"), "return_date")
        planned = _api_date(payload.get("planned_payment_date"), "planned_payment_date")
        notice = _api_date(payload.get("notice_date"), "notice_date")
        if (return_date and return_date <= end) or (planned and planned >= start):
            raise HTTPException(422, "Revisá el reintegro posterior al descanso y el pago previsto antes del inicio.")
        paper = document_snapshot(db, employee, item, today, return_date=return_date, planned_payment_date=planned)
        ensure_compliance_event(
            db, company_id=employee.company_id, employee_id=employee.id, branch_id=employee.branch_id,
            authority="REOP", event_type="Vacaciones", event_date=start, due_date=None,
            payload={"vacation_id": item.id, "period_year": year, "end_date": end.isoformat() if end else "",
                     "start_date": start.isoformat(), "notice_date": notice.isoformat() if notice else "", **paper,
                     "paid_amount": item.paid_amount, "payment_date": item.payment_date.isoformat() if item.payment_date else "",
                     **({"employment_period_id": vacation_link_id} if vacation_link_id is not None else {})},
            created_by=user.email, source_key=f"vacation:{item.id}:reop",
        )
    write_audit(db, user, "crear_api", "vacaciones", str(item.id), employee.full_name)
    db.commit()
    db.refresh(item)
    return JSONResponse(_vacation_api_record(item), status_code=201)


@app.patch("/api/vacations/{vacation_id}")
async def api_update_vacation(
    vacation_id: int,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = db.get(Vacation, vacation_id)
    if not item or item.employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Registro de vacaciones no encontrado.")
    if item.status == "Cancelada":
        raise HTTPException(409, "El registro está cancelado.")
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(400, "Se esperaba un cuerpo JSON válido.") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "El cuerpo debe ser un objeto JSON.")
    year = _api_int(payload.get("period_year", item.period_year), "period_year", minimum=1990, maximum=current_paraguay_date().year + 2)
    entitled = _api_int(payload.get("entitled_days", item.entitled_days), "entitled_days", maximum=365)
    used = _api_int(payload.get("used_days", item.used_days), "used_days", maximum=365)
    if used > entitled:
        raise HTTPException(422, "Los días utilizados no pueden superar los días concedidos.")
    start = _api_date(payload.get("start_date", item.start_date), "start_date")
    end = _api_date(payload.get("end_date", item.end_date), "end_date")
    if bool(start) != bool(end) or (start and end and end < start):
        raise HTTPException(422, "Revisá el rango de fechas del periodo de vacaciones.")
    status_value = str(payload.get("status", item.status)).strip()
    if status_value not in VACATION_API_STATUSES:
        raise HTTPException(422, "El estado de vacaciones no es válido.")
    notes = str(payload.get("notes", item.notes or "")).strip()
    if len(notes) > 3000:
        raise HTTPException(422, "Las observaciones superan el máximo de 3.000 caracteres.")
    paid_amount=item.paid_amount
    payment_date=item.payment_date
    if "paid_amount" in payload:
        amount_value = payload["paid_amount"]
        paid_amount = (_api_int(amount_value, "paid_amount", maximum=1000000000000)
                            if amount_value is not None else None)
    if "payment_date" in payload:
        payment_date = _api_date(payload["payment_date"], "payment_date")
    if paid_amount and not payment_date:
        raise HTTPException(422, "La fecha de pago es obligatoria cuando hay pago vacacional.")
    from types import SimpleNamespace
    from .vacation_control import duplicate_go, validate_vacation_api_change
    try:
        validate_vacation_api_change(db,item,SimpleNamespace(period_year=year,start_date=start,end_date=end,status=status_value))
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    if duplicate_go(db, item.employee_id, start, end, status_value, exclude_id=item.id):
        raise HTTPException(409, "Ya existe otro goce aprobado o completado con las mismas fechas.")
    rescheduled = (item.period_year, item.start_date, item.end_date) != (year, start, end)
    item.paid_amount,item.payment_date=paid_amount,payment_date
    item.period_year, item.entitled_days, item.used_days = year, entitled, used
    item.start_date, item.end_date, item.status, item.notes = start, end, status_value, notes
    from .vacation_salary_link import synchronize_vacation_draft
    if rescheduled:
        from .vacation_planning import document_snapshot, event_for_vacation
        draft = event_for_vacation(db, item)
        if draft and draft.status == "Borrador":
            details = json_dict(draft.payload_json)
            details.update(document_snapshot(db, item.employee, item, current_paraguay_date(),
                category=details.get("wage_category", "general_day"),
                minimum_manual=details.get("minimum_manual", 0), daily_rate=details.get("daily_rate", 0)))
            details["notice_date"] = ""
            draft.payload_json = json.dumps(details, ensure_ascii=False)
    synchronize_vacation_draft(db, item, item.employee.company_id)
    write_audit(db, user, "actualizar_api", "vacaciones", str(item.id), f"{item.employee.full_name} · {status_value}")
    db.commit()
    db.refresh(item)
    return _vacation_api_record(item)


@app.delete("/api/vacations/{vacation_id}", status_code=204)
def api_cancel_vacation(
    vacation_id: int,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = db.get(Vacation, vacation_id)
    if not item or item.employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Registro de vacaciones no encontrado.")
    if item.status == "Completada":
        raise HTTPException(409, "No se puede cancelar un periodo completado; conservá la trazabilidad.")
    from .vacation_control import validate_vacation_api_change
    try:
        validate_vacation_api_change(db,item,item)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from None
    item.status = "Cancelada"
    write_audit(db, user, "cancelar_api", "vacaciones", str(item.id), item.employee.full_name)
    db.commit()
    return Response(status_code=204)


@app.get("/api/aguinaldos")
def api_list_aguinaldos(
    company_id: int | None = None,
    employee_id: int | None = None,
    year: int | None = None,
    limit: int = 100,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    company_ids = company_ids_for_user(db, user)
    if not 1 <= limit <= 500:
        raise HTTPException(422, "El límite debe estar entre 1 y 500.")
    query = select(Aguinaldo).join(Employee).where(Employee.company_id.in_(company_ids)) if company_ids else select(Aguinaldo).where(False)
    if company_id:
        if company_id not in company_ids:
            raise HTTPException(404, "Empresa no encontrada.")
        query = query.where(Employee.company_id == company_id)
    if employee_id:
        employee = _employee_in_user_scope(db, user, employee_id)
        if company_id and employee.company_id != company_id:
            raise HTTPException(422, "El funcionario no pertenece a la empresa indicada.")
        query = query.where(Aguinaldo.employee_id == employee_id)
    if year is not None:
        query = query.where(Aguinaldo.year == year)
    items = list(db.scalars(query.order_by(Aguinaldo.year.desc(), Aguinaldo.created_at.desc()).limit(limit)))
    return {"items": [_aguinaldo_api_record(item) for item in items], "count": len(items), "limit": limit}


@app.post("/api/aguinaldos", status_code=201)
async def api_create_aguinaldo(
    request: Request,
    user: User = Depends(require_roles("administrador", "contador", "auxiliar")),
    db: Session = Depends(get_db),
):
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(400, "Se esperaba un cuerpo JSON válido.") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "El cuerpo debe ser un objeto JSON.")
    employee = _employee_in_user_scope(db, user, _api_int(payload.get("employee_id"), "employee_id", minimum=1))
    today = current_paraguay_date()
    year = _api_int(payload.get("year", today.year), "year", minimum=1900, maximum=2100)
    total = _api_int(payload.get("total_remunerations"), "total_remunerations", maximum=2147483647)
    notes = str(payload.get("notes") or "").strip()
    if len(notes) > 3000:
        raise HTTPException(422, "Las observaciones superan el máximo de 3.000 caracteres.")
    item = Aguinaldo(employee_id=employee.id, year=year, total_remunerations=total,
                     calculated_amount=round_gs(total / 12), notes=notes, status="Borrador")
    db.add(item)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Ya existe un cálculo de aguinaldo para ese funcionario y año.") from None
    ensure_compliance_event(
        db, company_id=employee.company_id, employee_id=employee.id, branch_id=employee.branch_id,
        authority="REOP", event_type="Aguinaldo", event_date=date(year, 12, 31), due_date=None,
        payload={"aguinaldo_id": item.id, "year": year, "amount": item.calculated_amount},
        created_by=user.email, source_key=f"aguinaldo:{item.id}:reop",
    )
    write_audit(db, user, "crear_api", "aguinaldo", str(item.id), employee.full_name)
    db.commit()
    db.refresh(item)
    return JSONResponse(_aguinaldo_api_record(item), status_code=201)


@app.patch("/api/aguinaldos/{aguinaldo_id}")
async def api_update_aguinaldo(
    aguinaldo_id: int,
    request: Request,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = db.get(Aguinaldo, aguinaldo_id)
    if not item or item.employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Registro de aguinaldo no encontrado.")
    if item.status in {"Pagado", "Anulado"}:
        raise HTTPException(409, "El registro fue cerrado; no se puede modificar.")
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(400, "Se esperaba un cuerpo JSON válido.") from None
    if not isinstance(payload, dict):
        raise HTTPException(422, "El cuerpo debe ser un objeto JSON.")
    year = _api_int(payload.get("year", item.year), "year", minimum=1900, maximum=2100)
    total = item.total_remunerations
    if "total_remunerations" in payload:
        total = _api_int(payload["total_remunerations"], "total_remunerations", maximum=2147483647)
    status_value = str(payload.get("status", item.status)).strip()
    if status_value not in AGUINALDO_API_STATUSES:
        raise HTTPException(422, "El estado del aguinaldo no es válido.")
    notes = str(payload.get("notes", item.notes or "")).strip()
    if len(notes) > 3000:
        raise HTTPException(422, "Las observaciones superan el máximo de 3.000 caracteres.")
    duplicate = db.scalar(select(Aguinaldo.id).where(
        Aguinaldo.employee_id == item.employee_id, Aguinaldo.year == year, Aguinaldo.id != item.id
    ))
    if duplicate:
        raise HTTPException(409, "Ya existe un cálculo de aguinaldo para ese funcionario y año.")
    item.year, item.total_remunerations = year, total
    if total is not None:
        item.calculated_amount = round_gs(total / 12)
    item.status, item.notes = status_value, notes
    write_audit(db, user, "actualizar_api", "aguinaldo", str(item.id), f"{item.employee.full_name} · {status_value}")
    db.commit()
    db.refresh(item)
    return _aguinaldo_api_record(item)


@app.delete("/api/aguinaldos/{aguinaldo_id}", status_code=204)
def api_cancel_aguinaldo(
    aguinaldo_id: int,
    user: User = Depends(require_roles("administrador", "contador")),
    db: Session = Depends(get_db),
):
    item = db.get(Aguinaldo, aguinaldo_id)
    if not item or item.employee.company_id not in company_ids_for_user(db, user):
        raise HTTPException(404, "Registro de aguinaldo no encontrado.")
    if item.status == "Pagado":
        raise HTTPException(409, "No se puede anular un aguinaldo marcado como pagado.")
    item.status = "Anulado"
    write_audit(db, user, "anular_api", "aguinaldo", str(item.id), item.employee.full_name)
    db.commit()
    return Response(status_code=204)



# Register the existing professional calculation engine only after core helpers are defined.
from .calculator_routes import router as calculator_router
app.include_router(calculator_router)
from .employee_exit_routes import router as employee_exit_router
app.include_router(employee_exit_router)
from .employee_deletion_routes import router as employee_deletion_router
app.include_router(employee_deletion_router)
from .employee_company_change_routes import router as employee_company_change_router
app.include_router(employee_company_change_router)
from .test_dossier_cleanup_routes import router as test_dossier_cleanup_router
app.include_router(test_dossier_cleanup_router)

from .entity_select_routes import router as entity_select_router
app.include_router(entity_select_router)

# Isolated, administrator-only post-import correction wizard.
from .post_import_reactivation_routes import router as post_import_reactivation_router
app.include_router(post_import_reactivation_router)

# Importación REOP al cálculo salarial, sin sobrescribir liquidaciones.
from .reop_salary_ingest_routes import router as reop_salary_ingest_router
app.include_router(reop_salary_ingest_router)
from .rei_movement_routes import router as rei_movement_router
app.include_router(rei_movement_router)

# Lectura de planillas IPS en el navegador del usuario; conciliación sin escritura.
from .portal_reconciliation_routes import router as portal_reconciliation_router
app.include_router(portal_reconciliation_router)
from .reop_month_routes import router as reop_month_router
app.include_router(reop_month_router)

# Importador salarial histórico MOV: se registra tras construir autenticación y dependencias.
from .legacy_salary_mov_routes import register_routes as register_mov_routes
register_mov_routes(
    app, import_dir=IMPORT_DIR, render=render, get_db=get_db,
    require_user=require_user, require_roles=require_roles,
    company_ids_for_user=company_ids_for_user, write_audit=write_audit,
)

# Importación LSLIQ dentro de Liquidación final; mantiene el mismo historial y legajo.
from .legacy_liq_routes import register_liq_routes
register_liq_routes(
    app, import_dir=IMPORT_DIR, render=render, get_db=get_db,
    require_roles=require_roles, company_ids_for_user=company_ids_for_user,
    write_audit=write_audit,
)


# Certificados > Protocolos y Declaraciones MTESS (modelo y trazabilidad independiente).
from .mtess_protocols import register_mtess_routes
register_mtess_routes(
    app, render=render, require_roles=require_roles,
    company_allowed=company_allowed,
    company_ids_for_user=company_ids_for_user,
    get_db=get_db, write_audit=write_audit,
)

# Victoria: indicadores agregados autenticados.
from .victoria_bridge import register_victoria_bridge
register_victoria_bridge(app, get_db=get_db, require_roles=require_roles,
    company_ids_for_user=company_ids_for_user, pending_statuses=PENDING_COMPLIANCE_STATUSES,
    secret_key=settings.secret_key)
