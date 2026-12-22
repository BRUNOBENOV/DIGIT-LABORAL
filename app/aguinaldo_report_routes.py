"""Reports -> Liquidación Aguinaldo: list, view, print and download identical PDFs."""
from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import main as core
from .aguinaldo_receipt_pdf import build_aguinaldo_receipt_pdf, build_aguinaldo_receipts
from .receipt_brand import company_logo
from .aguinaldo_receipt_service import (
    PAYMENT_METHODS, read_payment_detail, read_record, receipt_model, report_rows,
)
from .models import AguinaldoReceiptDetail, Company, Employee, User

router = APIRouter()
BASE = "/app/reports/liquidaciones-aguinaldo"


def _record_for_user(db, user, source_kind, record_id):
    result = read_record(db, core.company_ids_for_user(db, user), source_kind, record_id)
    if result is None:
        raise HTTPException(404, "Liquidación de aguinaldo no encontrada en tu estudio.")
    return result


def _model(db, user, source_kind, record_id):
    item, employee, company = _record_for_user(db, user, source_kind, record_id)
    detail = read_payment_detail(db, source_kind, record_id, company.id, employee.id)
    return receipt_model(item, employee, company, source_kind, detail), item, detail


@router.get(BASE)
def aguinaldo_report_index(
    request: Request, company_id: int | None = None, employee_id: int | None = None,
    q: str = "", status: str = "", year: int | None = None,
    page: int = 1, page_size: int = 25,
    user: User = Depends(core.require_user), db: Session = Depends(core.get_db),
):
    company_ids = core.company_ids_for_user(db, user)
    if company_id is not None and company_id not in company_ids:
        raise HTTPException(404, "Empresa no encontrada.")
    if employee_id is not None:
        employee = db.get(Employee, employee_id)
        if not employee or employee.company_id not in company_ids or (company_id and employee.company_id != company_id):
            raise HTTPException(404, "Funcionario no encontrado.")
    if year is not None and not 1900 <= year <= 2100:
        raise HTTPException(422, "El ejercicio debe estar entre 1900 y 2100.")
    records = report_rows(db, company_ids, company_id=company_id, employee_id=employee_id,
                          q=q, status=status, year=year, page=page, page_size=page_size)
    company_query = select(Company).where(Company.id.in_(company_ids)).order_by(Company.legal_name)
    companies = core.seed_choices(db, company_query, Company, request=request) if company_ids else []
    response = core.render(request, "aguinaldo_report_index.html", db, user,
        records=records, companies=companies,
        filters={"company_id": company_id, "employee_id": employee_id,
                 "q": q, "status": status, "year": year},
        pager=core.Pagination(BASE, records["total"], records["page"], records["page_size"], {
            "company_id": company_id, "employee_id": employee_id,
            "q": q, "status": status, "year": year,
        }),
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.get("/app/compliance/aguinaldo-import")
@router.get(BASE + "/reop")
def aguinaldo_reop_prepare(
    request: Request, company_id: int, year: int,
    employee_id: int | None = None,
    user: User = Depends(core.require_user), db: Session = Depends(core.get_db),
):
    from .aguinaldo_reop import prepare_rows
    company = db.get(Company, company_id)
    if not company or company.id not in core.company_ids_for_user(db,user):
        raise HTTPException(404,"Empresa no encontrada.")
    if not 1900 <= year <= core.current_paraguay_date().year:
        raise HTTPException(422,"Revisá el ejercicio.")
    if employee_id is not None:
        worker=db.get(Employee,employee_id)
        if not worker or worker.company_id!=company.id:
            raise HTTPException(404,"Funcionario no encontrado.")
    rows=prepare_rows(db,company,year,core.current_paraguay_date(),employee_id)
    groups={}
    for row in rows:
        groups.setdefault(row["patronal"],[]).append(row)
    from .reop_assistant import REOP_ASSISTANT_ID, REOP_ASSISTANT_VERSION
    response=core.render(request,"aguinaldo_reop_prepare.html",db,user,
        reop_assistant_id=REOP_ASSISTANT_ID,reop_assistant_version=REOP_ASSISTANT_VERSION,
        company=company,year=year,employee_id=employee_id,groups=groups,
        ready_count=sum(row["ready"] for row in rows), total=len(rows),
        ready_amount=sum(row["amount"] for row in rows if row["ready"]))
    response.headers["Cache-Control"]="private, no-store"
    return response


@router.post(BASE + "/reop/excel")
def aguinaldo_reop_excel(
    company_id: Annotated[int, Form()], year: Annotated[int, Form()],
    patronal: Annotated[str, Form()], template: UploadFile = File(...),
    employee_id: Annotated[int | None, Form()] = None,
    handoff: Annotated[str, Form()] = "",
    user: User = Depends(core.require_roles("administrador","contador")),
    db: Session = Depends(core.get_db),
):
    from .aguinaldo_reop import prepare_rows, fill_template
    company = db.get(Company,company_id)
    if not company or company.id not in core.company_ids_for_user(db,user):
        raise HTTPException(404,"Empresa no encontrada.")
    if not 1900 <= year <= core.current_paraguay_date().year:
        raise HTTPException(422,"Revisá el ejercicio.")
    if employee_id is not None:
        worker=db.get(Employee,employee_id)
        if not worker or worker.company_id!=company.id:
            raise HTTPException(404,"Funcionario no encontrado.")
    rows=[r for r in prepare_rows(db,company,year,core.current_paraguay_date(),employee_id)
          if r["ready"] and r["patronal"]==patronal]
    try:
        if not (template.filename or "").lower().endswith(".xlsx"):
            raise ValueError("Seleccioná el modelo oficial XLSX vacío.")
        payload=fill_template(template.file.read(2_000_001),rows,patronal,year)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from None
    core.write_audit(db,user,"preparar_excel_reop_aguinaldo","aguinaldo",str(company.id),
        json.dumps({"year":year,"patronal":patronal,"records":[r["code"] for r in rows]},ensure_ascii=False))
    db.commit()
    if handoff == "reop":
        import base64
        from hashlib import sha256
        from fastapi.responses import JSONResponse
        return JSONResponse({"patronal":patronal,"year":year,"rows":len(rows),
            "filename":f"Aguinaldo-{patronal}-{year}.xlsx","base64":base64.b64encode(payload).decode("ascii"),
            "sha256":sha256(payload).hexdigest()},headers={"Cache-Control":"private, no-store"})
    return Response(payload,media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":f'attachment; filename="Aguinaldo-{patronal}-{year}.xlsx"',"Cache-Control":"private, no-store"})


@router.post(BASE + "/reop/import")
def aguinaldo_import_xlsx(
    company_id: Annotated[int, Form()], year: Annotated[int, Form()],
    spreadsheet: UploadFile = File(...),
    assume_cash: Annotated[str, Form()] = "",
    confirm: Annotated[str, Form()] = "",
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    from .aguinaldo_xlsx_import import parse_bonus_xlsx, import_bonus_drafts
    company = db.get(Company, company_id)
    if not company or company.id not in core.company_ids_for_user(db,user):
        raise HTTPException(404, "Empresa no encontrada.")
    today = core.current_paraguay_date()
    if not 1900 <= year <= today.year or confirm != "yes":
        raise HTTPException(422, "Confirmá la carga como borradores y revisá el ejercicio.")
    try:
        if not (spreadsheet.filename or "").lower().endswith(".xlsx"):
            raise ValueError("Seleccioná una planilla XLSX.")
        rows = parse_bonus_xlsx(spreadsheet.file.read(2_000_001), year, today, assume_cash == "yes")
        ids, warnings = import_bonus_drafts(db, company, rows, year, user.email)
        core.write_audit(db, user, "importar_aguinaldos_xlsx", "aguinaldo", str(company.id),
            json.dumps({"year": year, "ids": ids, "warnings": warnings}, ensure_ascii=False))
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "El lote entró en conflicto con registros existentes; no se guardó.") from None
    return RedirectResponse(f"{BASE}/reop?company_id={company.id}&year={year}&imported={len(ids)}&warnings={warnings}", status_code=303)




@router.post(BASE + "/reop/approve")
async def approve_imported_aguinaldos(
    request: Request,
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    from .models import Aguinaldo
    from .aguinaldo_reop import prepare_rows
    form = await request.form()
    try:
        company_id = int(str(form.get("company_id", "")))
        year = int(str(form.get("year", "")))
        ids = [int(str(value)) for value in form.getlist("record_ids")]
    except (TypeError, ValueError):
        raise HTTPException(422, "Selección de aguinaldos inválida.") from None
    today = core.current_paraguay_date()
    if not 1900 <= year <= today.year or not 1 <= len(ids) <= 100 or len(set(ids)) != len(ids):
        raise HTTPException(422, "Seleccioná hasta 100 aguinaldos distintos de un ejercicio válido.")
    if form.get("confirm") != "yes":
        raise HTTPException(422, "Confirmá la revisión de los importes y pagos previos.")
    company = db.get(Company, company_id)
    if not company or company.id not in core.company_ids_for_user(db, user):
        raise HTTPException(404, "Empresa no encontrada.")
    # Serialize updates of selected employees and annual records, then recheck
    # eligibility across the complete company/year rather than trusting the UI.
    workers = list(db.scalars(select(Employee).join(Aguinaldo, Aguinaldo.employee_id == Employee.id)
        .where(Employee.company_id == company_id, Aguinaldo.year == year, Aguinaldo.id.in_(ids))
        .order_by(Employee.id).with_for_update(of=Employee)))
    items = list(db.scalars(select(Aguinaldo).where(Aguinaldo.employee_id.in_([w.id for w in workers]),
        Aguinaldo.year == year, Aguinaldo.id.in_(ids)).order_by(Aguinaldo.id).with_for_update()))
    if len(items) != len(ids):
        raise HTTPException(404, "No se encontró todo el lote en la empresa y ejercicio seleccionados.")
    rows = {r["id"]: r for r in prepare_rows(db, company, year, today)
            if r["source_kind"] == "registro" and r["batch_approvable"]}
    if any(item.id not in rows for item in items):
        raise HTTPException(409, "El lote contiene registros no aptos, duplicados o egresos. No se aprobó ningún registro.")
    for item in items:
        item.status = "Aprobado"
        worker = next(w for w in workers if w.id == item.employee_id)
        core.ensure_compliance_event(db, company_id=company_id, employee_id=worker.id,
            branch_id=worker.branch_id, authority="REOP", event_type="Aguinaldo",
            event_date=date(year, 12, 31), due_date=None,
            payload={"aguinaldo_id": item.id, "year": year, "amount": item.calculated_amount},
            created_by=user.email, source_key=f"aguinaldo:{item.id}:reop")
    core.write_audit(db, user, "aprobar_lote_aguinaldo", "aguinaldo", str(company_id),
        json.dumps({"year": year, "ids": ids, "amount": sum(item.calculated_amount for item in items)}, ensure_ascii=False))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Hubo un conflicto; no se aprobó el lote.") from None
    return RedirectResponse(f"{BASE}/reop?company_id={company_id}&year={year}&approved={len(items)}", status_code=303)


@router.get(BASE + "/recibos.zip")
@router.get(BASE + "/recibos.pdf")
def aguinaldo_receipt_zip(
    request: Request, company_id: int, year: int,
    user: User = Depends(core.require_user), db: Session = Depends(core.get_db),
):
    """Download approved, documented receipts without changing their state."""
    from io import BytesIO
    from zipfile import ZipFile, ZIP_DEFLATED
    import re
    import unicodedata
    from .aguinaldo_reop import prepare_rows
    company = db.get(Company, company_id)
    if not company or company.id not in core.company_ids_for_user(db, user):
        raise HTTPException(404, "Empresa no encontrada.")
    if not 1900 <= year <= core.current_paraguay_date().year:
        raise HTTPException(422, "Revisá el ejercicio.")
    rows = [row for row in prepare_rows(db, company, year, core.current_paraguay_date()) if row["ready"]]
    if not rows:
        raise HTTPException(422, "No hay aguinaldos aprobados con datos de pago listos.")
    if len(rows) > 250:
        raise HTTPException(422, "El lote supera 250 recibos; descargá los recibos individualmente.")
    def safe_name(value):
        value = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode("ascii")
        return re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-_")[:90] or "Aguinaldo"
    logo = company_logo(company)
    if request.url.path.endswith("/recibos.pdf"):
        pdf = build_aguinaldo_receipts(rows, logo=logo)
        core.write_audit(db, user, "imprimir_lote_aguinaldo", "aguinaldo", str(company.id),
                         json.dumps({"year": year, "records": [row["code"] for row in rows]}))
        db.commit()
        name = f"{safe_name(company.legal_name)}-Aguinaldos-{year}.pdf"
        return Response(pdf, media_type="application/pdf", headers={
            "Content-Disposition": f'inline; filename="{name}"',
            "Cache-Control": "private, no-store",
        })
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        used = set()
        for row in rows:
            stem = safe_name(row["employee_name"])
            name = stem + ".pdf"
            if name.casefold() in used:
                name = f"{stem}-{row['code']}.pdf"
            while name.casefold() in used:
                name = "_" + name
            used.add(name.casefold())
            pdf = build_aguinaldo_receipt_pdf(row, logo=logo, a4=True)
            if not pdf.startswith(b"%PDF"):
                raise HTTPException(500, "No se pudo generar un recibo válido.")
            archive.writestr(name, pdf)
    core.write_audit(db, user, "descargar_zip_aguinaldo", "aguinaldo", str(company.id),
                     json.dumps({"year": year, "records": [row["code"] for row in rows]}, ensure_ascii=False))
    db.commit()
    name = f"{safe_name(company.legal_name)}-Aguinaldos-{year}.zip"
    return Response(stream.getvalue(), media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "private, no-store",
    })


@router.get(BASE + "/{source_kind}/{record_id}")
def aguinaldo_report_detail(
    source_kind: str, record_id: int, request: Request,
    user: User = Depends(core.require_user), db: Session = Depends(core.get_db),
):
    model, item, detail = _model(db, user, source_kind, record_id)
    response = core.render(request, "aguinaldo_report_detail.html", db, user,
        model=model, record=item, payment_detail=detail, payment_methods=PAYMENT_METHODS,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@router.post(BASE + "/{source_kind}/{record_id}/payment")
def aguinaldo_report_payment(
    source_kind: str, record_id: int,
    payment_method: Annotated[str, Form()] = "",
    payment_date: Annotated[str, Form()] = "",
    user: User = Depends(core.require_roles("administrador", "contador")),
    db: Session = Depends(core.get_db),
):
    item, employee, company = _record_for_user(db, user, source_kind, record_id)
    if (item.status or "").lower() == "anulado":
        raise HTTPException(409, "El registro está anulado; no admite modificaciones.")
    if payment_method not in PAYMENT_METHODS:
        raise HTTPException(422, "La forma de pago seleccionada no es válida.")
    try:
        parsed_payment_date = date.fromisoformat(payment_date) if payment_date else None
    except (ValueError, TypeError):
        raise HTTPException(422, "La fecha de pago debe tener formato AAAA-MM-DD.") from None
    payment_date = parsed_payment_date
    if bool(payment_method) != bool(payment_date):
        raise HTTPException(422, "Para registrar un pago indicá tanto la forma como la fecha real; dejá ambos campos vacíos si no fue pagado.")
    if payment_date and payment_date > core.current_paraguay_date():
        raise HTTPException(422, "La fecha real de pago no puede ser futura.")
    detail = read_payment_detail(db, source_kind, record_id, company.id, employee.id)
    if not detail:
        detail = AguinaldoReceiptDetail(
            source_kind=source_kind, source_id=item.id,
            company_id=company.id, employee_id=employee.id,
        )
        db.add(detail)
    previous = {
        "payment_method": detail.payment_method or "",
        "payment_date": detail.payment_date.isoformat() if detail.payment_date else None,
    }
    detail.payment_method = payment_method
    detail.payment_date = payment_date
    detail.updated_by = user.email
    detail.updated_at = datetime.now(UTC)
    core.write_audit(db, user, "actualizar_datos_recibo_aguinaldo", "aguinaldo",
                     f"{source_kind}:{item.id}",
                     json.dumps({
                         "previous": previous,
                         "current": {"payment_method": payment_method,
                                     "payment_date": payment_date.isoformat() if payment_date else None},
                     }, ensure_ascii=False))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Los datos del recibo cambiaron simultáneamente; revisá y volvé a intentar.") from None
    return RedirectResponse(f"{BASE}/{source_kind}/{record_id}?datos_guardados=1", status_code=303)


@router.get(BASE + "/{source_kind}/{record_id}/pdf")
def aguinaldo_report_pdf(
    source_kind: str, record_id: int, vista: bool = False, a4: bool = False,
    user: User = Depends(core.require_user), db: Session = Depends(core.get_db),
):
    model, _item, _detail = _model(db, user, source_kind, record_id)
    payload = build_aguinaldo_receipt_pdf(model, logo=company_logo(db.get(Company, model["company_id"])), a4=a4)
    if not payload.startswith(b"%PDF"):
        raise HTTPException(500, "No se pudo generar un archivo PDF válido.")
    if not vista:
        core.write_audit(db, user, "descarga_pdf_liquidacion_aguinaldo",
                         "aguinaldo", f"{source_kind}:{record_id}",
                         json.dumps({"code": model["code"], "year": model["exercise"],
                                     "amount": model["amount"], "status": model["status"]}, ensure_ascii=False))
        db.commit()
    disposition = "inline" if vista else "attachment"
    name = f"Digit-Laboral-Aguinaldo-{model['code']}{'-ANULADO' if model['annulled'] else ''}.pdf"
    return Response(content=payload, media_type="application/pdf", headers={
        "Content-Disposition": f'{disposition}; filename="{name}"',
        "Cache-Control": "private, no-store",
    })
