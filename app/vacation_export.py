"""Read-only reconciliation for paid vacation, the REOP salary and monthly REI.

An internal offset is never an official deduction. Only a confirmed ordinary
allocation can be removed from both sides of a salary. Keep the full IPS base
and the part already withheld on the vacation receipt independently traceable.
"""
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from .models import Vacation
from .vacation_payment_offset import LABEL, salary_offsets
from .vacation_planning import business_day


def _split(db, employee, period, rows, paid, salary, rate):
    """Require actual vacation dates and whole commercial salary days to agree."""
    first = date.fromisoformat(period + "-01")
    last = first.replace(day=monthrange(first.year, first.month)[1])
    if not rows or type(paid) is not int or not 1 <= paid <= 30 or salary <= 0:
        raise ValueError("Faltan días o importes comprobados para separar las vacaciones.")
    grants = list(db.scalars(select(Vacation).where(
        Vacation.employee_id == employee.id, Vacation.status.in_(("Aprobada", "Completada")),
        Vacation.start_date <= last, Vacation.end_date >= first)))
    by_id = {v.id: v for v in grants}
    if set(by_id) != {r["vacation_id"] for r in rows}:
        raise ValueError("Hay vacaciones sin conciliar en el mismo período salarial.")
    used = set()
    days = total = credit = 0
    for row in rows:
        v = by_id[row["vacation_id"]]
        start, end = max(v.start_date, first), min(v.end_date, last)
        dates = {start + timedelta(days=n) for n in range((end - start).days + 1)}
        count = sum(1 for day in dates if business_day(day))
        if not count or used & dates or abs(Decimal(salary) * count / 30 - row["amount"]) > 1:
            raise ValueError("Fechas o importe vacacional incompatibles con el salario mensual.")
        used.update(dates)
        days += count
        total += row["amount"]
        credit += row.get("ips_withheld", 0)
    if days > paid or abs(Decimal(salary) * days / 30 - total) > 1 or (credit and Decimal(str(rate)) != 9):
        raise ValueError("Los días o el IPS de las vacaciones no coinciden con el salario.")
    return dict(amount=total, credit=credit, salary_days=paid-days, vacation_days=days,
                vacation_ids=sorted(by_id))


def approved_split(db, item, employee, inputs, result):
    deductions = [row for row in result.get("deductions") or [] if isinstance(row, dict) and row.get("label") == LABEL]
    if result.get("vacation_separate_pending"):
        raise ValueError("El pago vacacional está pendiente de conciliación.")
    if not (deductions or result.get("vacation_payment_provenance") or inputs.get("vacation_paid_offset")
            or inputs.get("vacation_ips_withheld") or result.get("vacation_ips_withheld")):
        return None
    rows = salary_offsets(db, employee, item.reference_period)
    if (inputs.get("pay_basis", "monthly") != "monthly" or inputs.get("month") != item.reference_period
            or not rows or rows != result.get("vacation_payment_provenance") or len(deductions) != 1):
        raise ValueError("Falta el respaldo vigente de la remuneración vacacional ya abonada.")
    split = _split(db, employee, item.reference_period, rows, int(inputs["days_paid"]), int(inputs["salary"]),
                   inputs.get("ips_rate"))
    if (split["amount"] != int(inputs["vacation_paid_offset"]) or split["amount"] != deductions[0].get("amount")
            or split["credit"] != int(inputs.get("vacation_ips_withheld") or 0)
            or split["credit"] != int(result.get("vacation_ips_withheld") or 0)):
        raise ValueError("La imputación vacacional o la retención IPS difiere del recibo.")
    return split


def payroll_split(db, payroll, employee, line, detail):
    from .payroll_automatic_adjustments import vacation_discount, vacation_ips_credit, verify_line
    if not (vacation_discount(line) or vacation_ips_credit(line)):
        return None
    verify_line(db, payroll, line)
    rows = salary_offsets(db, employee, payroll.period)
    split = _split(db, employee, payroll.period, rows, getattr(detail, "days_paid", None),
                   line.base_salary, line.ips_rate)
    if (line.other_discount != split["amount"] or vacation_ips_credit(line) != split["credit"]
            or line.absences_discount):
        raise ValueError("Conciliá la nómina y los días con vacaciones antes de exportar.")
    return split


def salary_only(row, split, net, *, payroll):
    """Transform a new 32-column row only after checking the original totals."""
    if row[9] <= split["amount"] or split["salary_days"] <= 0:
        raise ValueError("Sin salario ordinario restante. Revisá la comunicación de vacaciones por separado.")
    corrected = row.copy()
    corrected[5] = split["salary_days"]
    corrected[9] -= split["amount"]
    if payroll:
        corrected[28:30] = [0, None]
    if sum(corrected[9:24]) - sum(corrected[k] for k in (24, 25, 26, 28, 30)) != net:
        raise ValueError("La separación vacacional no conserva el neto aprobado.")
    return corrected


def individual_handoff(db, item, employee, inputs, result, payload):
    split = approved_split(db, item, employee, inputs, result)
    if not split:
        return
    base = [e for e in payload["earnings"] if e["label"] == "Salario del período"]
    if (len(base) != 1 or base[0]["amount"] <= split["amount"] or split["salary_days"] <= 0
            or payload["days_worked"] not in (str(inputs["days_paid"]), str(split["salary_days"]))):
        raise ValueError("Revisá el sueldo y los días de la comunicación separada de vacaciones.")
    base[0]["amount"] -= split["amount"]
    base[0]["formula"] = "Salario del período menos remuneración vacacional ordinaria documentada"
    payload.update(days_worked=str(split["salary_days"]), gross=payload["gross"] - split["amount"],
                   discounts=payload["discounts"] - split["amount"], vacation_split=split,
                   deductions=[r for r in payload["deductions"] if r["label"] != LABEL])



def vacation_workbook(db, company, period, source, employee_id=None):
    """Separate assistance workbook, not an invented MTESS import format.

    Resolución MTESS 991/2024, art. 17. A multi-month grant appears once, in
    its starting month. The control sheet tracks only the monthly allocations.
    """
    from io import BytesIO
    from openpyxl import Workbook
    from .approved_salary_import import approved_employee_choices
    from .models import Employee, Payroll, PayrollLine
    from .official_salary_import import _patronal
    from .reop_salary_service import _safe_excel_text, _style_sheet
    from .salary_data import object_json
    from .salary_month_defaults import current_date
    from .vacation_planning import event_for_vacation
    from .vacation_salary_link import vacation_links_for_period

    if source == "approved":
        workers = approved_employee_choices(db, company.id, period)
    elif source == "payroll":
        workers = db.scalars(select(Employee).join(PayrollLine).join(Payroll).where(
            Employee.company_id == company.id, Payroll.company_id == company.id,
            Employee.ips_contributor.is_(True), Payroll.period == period,
            Payroll.status == "Cerrada", Payroll.closed_at.is_not(None)))
    else:
        raise ValueError("Seleccioná un origen salarial válido.")
    by_id = {w.id: w for w in workers if employee_id is None or w.id == employee_id}
    links = vacation_links_for_period(db, company.id, period, employee_ids=list(by_id))
    if not links:
        raise ValueError("No hay vacaciones vinculadas a salarios aprobados o nóminas cerradas para esta selección.")

    book = Workbook()
    grants = book.active
    grants.title = "Vacaciones para revisión"
    grants.append(["Patronal MTESS", "Cédula", "Funcionario", "Vacación", "Período", "Solicitud",
                   "Comunicación al trabajador", "Inicio", "Fin", "Fecha de pago", "Medio",
                   "Remuneración abonada (Gs.)", "Observaciones", "Revisar antes de comunicar"])
    ledger = book.create_sheet("Conciliación mensual")
    ledger.append(["Vacación", "Cédula", "Funcionario", "Mes", "Mes de inicio", "Ordinario imputado (Gs.)",
                   "IPS ya retenido (Gs.)", "Estado en Digit", "Control"])
    allocations, ends = {}, {}
    today = current_date()
    for link in links:
        worker = by_id[link["employee_id"]]
        item = db.get(Vacation, link["id"])
        if worker.id in ends and item.start_date <= ends[worker.id]:
            raise ValueError(f"Vacaciones superpuestas en el legajo {worker.id}. Conciliá antes de exportar.")
        ends[worker.id] = item.end_date
        if worker.id not in allocations:
            allocations[worker.id] = {r["vacation_id"]: r for r in salary_offsets(db, worker, period)}
        row = allocations[worker.id].get(item.id, {})
        event = event_for_vacation(db, item)
        data = object_json(event.payload_json) if event else {}
        status = event.status if event else "Sin comunicación"
        start_period = item.start_date.strftime("%Y-%m")
        text = _safe_excel_text
        identity = [text(worker.document_number), text(worker.full_name)]
        if not item.paid_amount or item.paid_amount < 0 or not item.payment_date or item.payment_date > today:
            note = "Pago pendiente de confirmar"
        elif not event or event.event_type != "Vacaciones" or status != "Borrador":
            note = "Revisar comunicación existente. No repetir el pago."
        elif start_period != period:
            note = "Continuación del mes de inicio. No repetir el pago."
        else:
            patronal = _patronal(db, company, worker, "REOP")
            if not patronal or not worker.document_number:
                raise ValueError("Completá la patronal MTESS y la cédula para comunicar las vacaciones.")
            for key, expected in (("vacation_id", item.id), ("period_year", item.period_year),
                                  ("start_date", item.start_date.isoformat()), ("end_date", item.end_date.isoformat()),
                                  ("paid_amount", item.paid_amount), ("payment_date", item.payment_date.isoformat())):
                if data.get(key) not in (None, "", expected):
                    raise ValueError(f"El respaldo de las vacaciones #{item.id} cambió. Revisá la comunicación.")
            missing = []
            if not data.get("notice_date"):
                missing.append("Fecha de comunicación")
            if data.get("applicant") == "Trabajador" and not data.get("request_date"):
                missing.append("Fecha de solicitud")
            grants.append([text(patronal), *identity, item.id, item.period_year, text(data.get("request_date")),
                           text(data.get("notice_date")), item.start_date, item.end_date, item.payment_date,
                           text(data.get("payment_method")), item.paid_amount, text(item.notes),
                           ", ".join(missing) or "Verificar recibo y notificación"])
            note = "Pago único del período de inicio"
        ledger.append([item.id, *identity, period, start_period, row.get("amount"),
                       row.get("ips_withheld", 0) if row else None, text(status), note])
    for sheet in book:
        _style_sheet(sheet)
        sheet.auto_filter.ref = sheet.dimensions
        sheet.row_dimensions[1].height = 34
        sheet.sheet_view.showGridLines = False
        for cells in sheet.iter_rows(min_row=2):
            for cell in cells:
                if isinstance(cell.value, date):
                    cell.number_format = "dd/mm/yyyy"
                elif type(cell.value) is int and "(Gs.)" in sheet.cell(1, cell.column).value:
                    cell.number_format = "#,##0"
    output = BytesIO()
    book.save(output)
    return output.getvalue()
