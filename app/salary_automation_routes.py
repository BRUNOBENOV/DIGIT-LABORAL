"""Monthly salary preparation. Amounts, employee scope and state come from the server."""
from __future__ import annotations

import json
import re
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import main as core
from . import salary_automation as automation
from .entity_selects import seed_choices
from .models import Company, User

PATH = "/app/salarios/automatizar"
router = APIRouter()
Operator = Annotated[User, Depends(core.require_roles("administrador", "contador", "auxiliar"))]
Database = Annotated[Session, Depends(core.get_db)]
PRIVATE = {"Cache-Control": "private, no-store"}


def mapping(raw, *, tokens=False):
    def unique(entries):
        obj = dict(entries)
        if len(entries) != len(obj):
            raise ValueError
        return obj
    try:
        if len(raw) > 60000:
            raise ValueError
        obj = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(obj, dict) or len(obj) > automation.PAGE_SIZE:
            raise ValueError
        output = {}
        for key, value in obj.items():
            if not re.fullmatch(r"[1-9][0-9]{0,17}", key):
                raise ValueError
            if tokens and (not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value)):
                raise ValueError
            output[int(key)] = value if tokens else automation.edits(value)
        return output
    except (ValueError, TypeError, RecursionError) as exc:
        message = str(exc) if not isinstance(exc, (json.JSONDecodeError, RecursionError, TypeError)) else ""
        raise HTTPException(422, message or "Revisá los datos y la selección del lote.") from None


@router.get(PATH)
def workspace(request: Request, user: Operator, db: Database, company_id: int | None = None, period: str = ""):
    if company_id:
        core.company_allowed(db, user, company_id)
    if not period:
        period = (core.current_paraguay_date().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    try:
        automation.bounds(period)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    choices = seed_choices(db, select(Company).where(
        Company.id.in_(core.company_ids_for_user(db, user)), Company.status != "Archivada"
    ).order_by(Company.legal_name), Company, selected_ids=[company_id])
    response = core.render(request, "salary_automation.html", db, user, companies=choices, company_id=company_id,
                           period=period, methods=automation.METHODS, regimes=automation.REGIMES,
                           bonuses=automation.BONUSES, today_month=core.current_paraguay_date().strftime("%Y-%m"))
    response.headers.update(PRIVATE)
    return response


@router.post(PATH)
def prepare(request: Request, user: Operator, db: Database, company_id: int = Form(...), period: str = Form(...),
            action: str = Form("preview"), page: int = Form(1), search: str = Form(""),
            options: str = Form("{}"), selection: str = Form("{}"), confirmed: str = Form(""),
            payroll_token: str = Form("")):
    if action not in {"preview", "save", "approve", "payroll"} or page < 1 or len(search) > 100:
        raise HTTPException(422, "Revisá la operación solicitada.")
    try:
        automation.bounds(period)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    company = core.company_allowed(db, user, company_id)
    write = action != "preview"
    if write and confirmed != "yes":
        raise HTTPException(422, "Revisá y confirmá los datos antes de continuar.")
    if action in {"approve", "payroll"} and user.role not in {"administrador", "contador"}:
        raise HTTPException(403, "Se requiere un contador o administrador.")
    selected = mapping(selection, tokens=True)
    changes = mapping(options)
    if action in {"save", "approve"} and not selected:
        raise HTTPException(422, "Seleccioná al menos un funcionario.")
    if write:
        company = db.scalar(select(Company).where(Company.id == company_id).with_for_update()
                            .execution_options(populate_existing=True))
        if not company or company_id not in core.company_ids_for_user(db, user):
            raise HTTPException(404)
    analysis, proposals = automation.analyze(db, company, period, page=page, search=search,
                                            overrides=changes, lock=write)
    if changes.keys() - {r["id"] for r in analysis["rows"]}:
        raise HTTPException(409, "Cambió el grupo de funcionarios. Actualizá el mes.")
    if not write:
        return JSONResponse(jsonable_encoder(analysis), headers=PRIVATE)
    if analysis["guards"]:
        raise HTTPException(409, "El período está protegido. Actualizá la consulta.")
    if action == "payroll":
        if not analysis["can_consolidate"] or search or changes or selected:
            raise HTTPException(409, "Completá la revisión de todos los salarios antes de crear la nómina.")
        if not analysis["can_approve"]:
            raise HTTPException(409, "El período no terminó.")
        if payroll_token != analysis["payroll_token"]:
            raise HTTPException(409, "Los importes o el grupo de aprobados cambiaron. Volvé a analizar.")
        try:
            payroll_id = automation.consolidate(db, user, company, period, analysis["payroll_net"])
        except (ValueError, TypeError, KeyError, ArithmeticError, IntegrityError) as exc:
            db.rollback()
            raise HTTPException(409, str(exc) if isinstance(exc, ValueError) else
                                "Revisá los recibos y sus respaldos antes de consolidar.") from None
        return JSONResponse({"payroll_id": payroll_id}, headers=PRIVATE)
    try:
        saved = automation.commit_selected(db, user, company, period, proposals, selected, action)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Cambió un dato al guardar. Volvé a analizar el mes.") from None
    return JSONResponse({"saved": saved, "action": action}, headers=PRIVATE)


core.app.include_router(router)
