"""Read-only audit of persisted data, not a recalculation or legal approval."""
from collections import Counter, defaultdict
from calendar import monthrange
from datetime import date
from decimal import Decimal
import re

from sqlalchemy import select
from sqlalchemy.orm import defer

from .labor_calculator import amount
from .models import (Employee, Payroll, PayrollLine, CalculationRecord, SalaryImportDetail,
                     Vacation, EmployeeExit, FinalSettlement, IntegrationBatch, ComplianceEvent)
from .salary_data import APPROVED, SALARY_TYPES, calculation_fingerprint, object_json, select_salary_versions
from .reop_month import import_observed

CATEGORIES = {
    "employees": "Funcionarios", "payroll": "Nóminas", "salary": "Liquidaciones salariales",
    "vacation": "Vacaciones", "exit": "Egresos y liquidaciones finales", "compliance": "REOP / IPS",
}
SEVERITIES = {"critical": "Crítica", "review": "Revisar"}
ORDER = {"critical": 0, "review": 1}


def payroll_issues(line):
    """Use the same persisted component identities as recalculate_payroll."""
    earnings = [line.base_salary, line.overtime, line.commissions, line.bonuses, line.other_income]
    deductions = [line.ips_employee, line.absences_discount, line.advances, line.other_discount]
    results = []
    if any(x < 0 for x in earnings + deductions + [line.gross, line.total_discounts, line.net]):
        results.append(("critical", "PAY_NEGATIVE", "Hay importes negativos en la línea."))
    if sum(earnings) != line.gross:
        results.append(("critical", "PAY_GROSS", "El bruto guardado no coincide con la suma de haberes."))
    if sum(deductions) != line.total_discounts or line.gross-line.total_discounts != line.net:
        results.append(("critical", "PAY_NET", "Los descuentos o el neto no coinciden con los componentes guardados."))
    if line.ips_base is not None and line.ips_rate is not None:
        rate = Decimal(str(line.ips_rate))
        if line.ips_base < 0 or not rate.is_finite() or not 0 <= rate <= 100:
            results.append(("critical", "IPS_INVALID", "Base o tasa IPS fuera de rango."))
        elif amount(Decimal(line.ips_base)*rate/100) != line.ips_employee:
            results.append(("critical", "IPS_AMOUNT", "Aporte IPS distinto del importe resultante de la base y tasa guardadas."))
        if line.ips_base != line.gross and not (line.ips_basis_note or "").strip():
            results.append(("review", "IPS_BASIS_NOTE", "Base IPS distinta del bruto sin criterio documentado."))
    elif line.ips_employee:
        results.append(("review", "IPS_BASIS_MISSING", "Existe aporte IPS sin base o tasa histórica documentada."))
    if line.other_discount and not (line.other_discount_note or "").strip():
        results.append(("review", "PAY_DISCOUNT_NOTE", "Otros descuentos sin respaldo registrado."))
    return results


def scan_company(db, company_id, period, today):
    """All checks use one authorized company; payroll/salary/integration use selected month.
    Employment and vacation controls use the current historical records of that company.
    """
    if not re.fullmatch(r"20\d{2}-(0[1-9]|1[0-2])", period):
        raise ValueError("Seleccioná un mes válido.")
    year, month = map(int, period.split("-"))
    first, last = date(year, month, 1), date(year, month, monthrange(year, month)[1])
    findings, coverage = [], Counter()

    def flag(category, severity, code, label, detail, url):
        findings.append(dict(category=category, severity=severity, code=code,
                             label=label, detail=detail, url=url))

    workers = {e.id: e for e in db.scalars(select(Employee).where(Employee.company_id == company_id))}
    def worker_name(eid):
        return workers[eid].full_name if eid in workers else "Legajo no vinculado a esta empresa"

    doc_groups = defaultdict(list)
    for e in workers.values():
        coverage["employees"] += 1
        if e.status == "Archivado":
            continue
        url = f"/app/employees/{e.id}"
        key = re.sub(r"[.\s-]", "", e.document_number or "")
        if key and key.isascii() and key.isdigit():
            doc_groups[key].append(e)
        if not (e.document_number or "").strip():
            flag("employees","review","EMP_CI",e.full_name,"Cédula sin completar.",url)
        if e.termination_date and e.termination_date < e.admission_date:
            flag("employees","critical","EMP_DATES",e.full_name,"Egreso anterior al ingreso.",url)
        if e.status == "Activo" and e.termination_date and e.termination_date <= today:
            flag("employees","critical","EMP_ACTIVE_EXIT",e.full_name,"Estado activo con fecha de egreso efectiva; revisar vínculo.",url)
        if e.status == "Desvinculado" and not e.termination_date:
            flag("employees","review","EMP_EXIT_DATE",e.full_name,"Desvinculado sin fecha de egreso registrada.",url)
        if e.status == "Activo" and e.base_salary <= 0:
            flag("employees","review","EMP_SALARY",e.full_name,"Salario base no positivo; revisar modalidad salarial y ficha.",url)
    for group in doc_groups.values():
        if len(group) > 1:
            for e in group:
                flag("employees","review","EMP_DUP_CI",e.full_name,"Cédula numérica compartida por varios legajos de esta empresa; revisar reingresos.",f"/app/employees/{e.id}")

    payroll = db.scalar(select(Payroll).where(Payroll.company_id == company_id, Payroll.period == period))
    lines = {}
    if payroll:
        url = f"/app/payrolls/{payroll.id}"
        totals = [0,0,0,0]
        for line in db.scalars(select(PayrollLine).where(PayrollLine.payroll_id == payroll.id)):
            coverage["payroll"] += 1
            lines[line.employee_id] = line
            label = worker_name(line.employee_id)
            if line.employee_id not in workers:
                flag("payroll","critical","PAY_LINK",label,"Línea salarial no vinculada a un legajo de esta empresa.",url)
            for severity, code, detail in payroll_issues(line):
                flag("payroll",severity,code,label,detail,url)
            for i, value in enumerate((line.gross,line.ips_employee,line.total_discounts,line.net)):
                totals[i] += value
        if totals != [payroll.total_gross,payroll.total_ips_employee,payroll.total_discounts,payroll.total_net]:
            flag("payroll","critical","PAY_TOTAL","Nómina "+period,"Los totales de cabecera no coinciden con la suma de líneas.",url)
    calc_rows = list(db.scalars(select(CalculationRecord).where(CalculationRecord.company_id == company_id,
        CalculationRecord.reference_period == period, CalculationRecord.calculation_type.in_(SALARY_TYPES))
        .order_by(CalculationRecord.created_at.desc(),CalculationRecord.id.desc())))
    latest = select_salary_versions(calc_rows)
    approved = {eid:c for eid,c in latest.items() if c.status in APPROVED}
    details = {d.calculation_record_id:d for d in db.scalars(select(SalaryImportDetail).where(
        SalaryImportDetail.company_id == company_id, SalaryImportDetail.calculation_record_id.in_([c.id for c in approved.values()])))}
    for eid, c in approved.items():
        coverage["salary"] += 1
        label = worker_name(eid)
        url = f"/app/liquidaciones?tipo=salary&company_id={company_id}&employee_id={eid}"
        if eid not in workers:
            flag("salary","critical","SAL_LINK",label,"Cálculo aprobado no vinculado a un legajo de esta empresa.",f"/app/liquidaciones?tipo=salary&company_id={company_id}")
            continue
        stored = object_json(c.result_json)
        gross, net, discounts = (stored.get(k) for k in ("gross","net","discounts"))
        if type(net) is int and (net < 0 or net != c.amount):
            flag("salary","critical","SAL_NET",label,"Neto del resultado distinto del importe guardado o negativo.",url)
        if all(type(x) is int for x in (gross,net,discounts)) and (min(gross,net,discounts)<0 or gross-discounts!=net):
            flag("salary","critical","SAL_ARITHMETIC",label,"Bruto menos descuentos no coincide con neto.",url)
        detail = details.get(c.id)
        if detail and detail.source_sha256 != calculation_fingerprint(c):
            flag("salary","review","SAL_STALE_ANNEX",label,"El anexo declarativo no corresponde a la huella del cálculo aprobado vigente.",url)
        line = lines.get(eid)
        if payroll and payroll.status == "Cerrada" and line and type(gross) is int and (gross != line.gross or (type(net) is int and net != line.net)):
            flag("salary","review","SAL_PAYROLL_DIFF",label,"Diferencia entre cálculo aprobado y nómina cerrada. Verificar cuál es el origen oficial; no sumar ambos.",url)
    for c in calc_rows:
        if c.employee_id is None and c.status in APPROVED:
            flag("salary","review","SAL_NO_WORKER",f"Cálculo #{c.id}","Cálculo aprobado sin funcionario asociado.",f"/app/liquidaciones?tipo=salary&company_id={company_id}")

    vacation_groups = defaultdict(list)
    for v in db.scalars(select(Vacation).where(Vacation.employee_id.in_(select(Employee.id).where(Employee.company_id==company_id)))):
        coverage["vacation"] += 1
        if v.status in {"Cancelada","Anulada","Rechazada"}:
            continue
        label, url = worker_name(v.employee_id), f"/app/vacations/{v.id}"
        if v.entitled_days < 0 or not 0 <= v.used_days <= v.entitled_days:
            flag("vacation","critical","VAC_DAYS",label,"Días utilizados fuera del rango concedido.",url)
        if v.start_date and v.end_date and v.start_date > v.end_date:
            flag("vacation","critical","VAC_DATES",label,"Fechas de goce invertidas.",url)
        if v.status == "Completada" and (not v.paid_amount or not v.payment_date):
            flag("vacation","review","VAC_PAYMENT",label,"Goce completado sin importe y fecha de pago documentados.",url)
        if v.status != "Completada" and v.used_days:
            flag("vacation","review","VAC_USED",label,"Días utilizados en registro no completado.",url)
        if v.status in {"Completada","Aprobada"} and v.start_date and v.end_date and v.start_date<=v.end_date:
            vacation_groups[v.employee_id].append(v)
    for eid, group in vacation_groups.items():
        max_end = None
        for v in sorted(group,key=lambda v:(v.start_date,v.end_date,v.id)):
            if max_end and v.start_date <= max_end:
                flag("vacation","review","VAC_OVERLAP",worker_name(eid),"Goce superpuesto con otro movimiento; revisar fraccionamiento o duplicidad.",f"/app/vacations/{v.id}")
            max_end = max(max_end,v.end_date) if max_end else v.end_date

    exits = {e.id:e for e in db.scalars(select(EmployeeExit).where(EmployeeExit.company_id==company_id))}
    for e in exits.values():
        coverage["exit"] += 1
        if e.status=="Programado" and e.effective_date<=today:
            flag("exit","review","EXIT_DUE",worker_name(e.employee_id),"Egreso programado cuya fecha ya llegó; verificar estado.",f"/app/employees/{e.employee_id}" if e.employee_id in workers else f"/app/employees?company_id={company_id}")
        if e.employee_id not in workers:
            flag("exit","critical","EXIT_LINK","Egreso #"+str(e.id),"El legajo del egreso no corresponde a la empresa.",f"/app/employees?company_id={company_id}")
    settlements = list(db.scalars(select(FinalSettlement).where(FinalSettlement.company_id==company_id)))
    linked_calcs = {c.id:c for c in db.scalars(select(CalculationRecord).where(
        CalculationRecord.company_id==company_id, CalculationRecord.id.in_([s.calculation_record_id for s in settlements if s.calculation_record_id])))}
    for s in settlements:
        coverage["exit"] += 1
        url,label=f"/app/final-settlements/{s.id}",worker_name(s.employee_id)
        exit_row=exits.get(s.employee_exit_id)
        if s.employee_id not in workers or not exit_row or exit_row.employee_id!=s.employee_id:
            flag("exit","critical","SET_LINK",label,"Liquidación final no coincide con el legajo o egreso asociado.",url)
        if s.status in {"Aprobada","Pagada"}:
            calc=linked_calcs.get(s.calculation_record_id)
            if not calc or calc.employee_id!=s.employee_id or s.approved_amount is None or calc.amount!=s.approved_amount or calc.status not in APPROVED:
                flag("exit","critical","SET_APPROVAL",label,"Liquidación aprobada sin cálculo vigente coincidente.",url)
        if s.status=="Pagada" and (s.payment_amount!=s.approved_amount or not s.payment_date or not s.receipt_document_id):
            flag("exit","critical","SET_PAYMENT",label,"Pago no coincide con el importe aprobado o falta fecha/comprobante.",url)

    batches = db.scalars(select(IntegrationBatch).options(defer(IntegrationBatch.file_bytes),defer(IntegrationBatch.receipt_bytes))
        .where(IntegrationBatch.company_id==company_id,IntegrationBatch.period==period,IntegrationBatch.authority.in_(("REOP","REI"))))
    for b in batches:
        coverage["compliance"] += 1
        url=f"/app/compliance/salary-import?company_id={company_id}&period={period}&authority={b.authority}"
        payload=object_json(b.payload_json)
        if b.status=="Rechazado":
            flag("compliance","review","BATCH_REJECTED",f"{b.authority} · lote #{b.id}","Lote rechazado; revisar motivo y rectificación.",url)
        if b.authority=="REOP" and b.status=="Generado" and (payload.get("assistant_import_observed") or import_observed(payload.get("assistant_progress"))):
            flag("compliance","review","BATCH_OBSERVED",f"REOP · lote #{b.id}","Importación observada: comprobar listado oficial y conservar comprobante antes de reenviar.",url)
    from .compliance_deadlines import projected
    from .compliance_service import PENDING_COMPLIANCE_STATUSES
    for e, estimate in projected(db, ComplianceEvent.company_id == company_id,
            ComplianceEvent.event_date >= first, ComplianceEvent.event_date <= last,
            ComplianceEvent.status.in_((*PENDING_COMPLIANCE_STATUSES, "Pendiente"))):
        if not estimate.due or estimate.due >= today:
            continue
        coverage["compliance"] += 1
        flag("compliance","review","EVENT_DUE",f"{e.authority} · {e.event_type}","Fecha prevista superada en comunicación no cerrada.",f"/app/compliance?company_id={company_id}")

    findings.sort(key=lambda r:(ORDER[r["severity"]],r["category"],r["code"],r["label"],r["url"]))
    return dict(findings=findings, counts=Counter(r["severity"] for r in findings),
                categories=Counter(r["category"] for r in findings),coverage=coverage)
