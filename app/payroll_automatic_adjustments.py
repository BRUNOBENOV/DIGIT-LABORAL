"""Reconcile ordinary monthly payroll lines without guessing or replacing manual data.

The compact marker occupies the existing discount note only on system-managed
lines. The source fingerprint is rechecked before closing; no closed row is
changed and official REOP mapping of vacation offsets remains separate.
"""
from calendar import monthrange
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
import re
from sqlalchemy import select
from .models import EmployeeComplianceProfile, Employee, PayrollComplianceDetail
from .salary_data import approved_salary, official_salary_period_submitted
from .salary_novelties import salary_novelties
from .vacation_payment_offset import salary_offsets
from .payroll_calendar import monthly_profile_candidate, monthly_salary_type
from .employment_period_service import periods_for_employee, payroll_period_intersections

PREFIX="DL-AUTO:"
PATTERN=re.compile(r"^DL-AUTO:([a-f0-9]{64}):(\d+):(\d+):(\d+)(?::(\d+))?$")

def marker(line):
    match=PATTERN.fullmatch(str(getattr(line,"other_discount_note","") or ""))
    return (match[1],*(int(x) for x in match.groups()[1:4])) if match else None


def vacation_ips_credit(line):
    match=PATTERN.fullmatch(str(getattr(line,"other_discount_note","") or ""))
    return int(match[5] or 0) if match else 0

def vacation_discount(line):
    saved=marker(line)
    return saved[1] if saved else 0

def rounded(value):
    return int(value.quantize(Decimal("1"),rounding=ROUND_HALF_UP))

def proposal(db,payroll,line):
    worker=line.employee
    if worker.company_id!=payroll.company_id:
        raise ValueError("Legajo fuera de la empresa.")
    saved=marker(line)
    start=date.fromisoformat(payroll.period+"-01")
    end=start.replace(day=monthrange(start.year,start.month)[1])
    from .salary_reconciliation import RECEIPT_NOTE, verify_rei_line
    if (line.ips_basis_note or "").startswith(RECEIPT_NOTE):
        try:
            verify_rei_line(db, line, approved_salary(db, payroll.company_id, worker.id, payroll.period))
        except (ArithmeticError, AttributeError, KeyError, TypeError) as exc:
            raise ValueError("Revisá la documentación del recibo REI antes de cerrar.") from exc
        return None
    data=salary_novelties(db,payroll.company_id,worker.id,payroll.period)
    if data.get("reposo_requires_review"):
        raise ValueError("Existe reposo pendiente de conciliación salarial. Revisá el registro antes de cerrar la nómina.")
    if approved_salary(db,payroll.company_id,worker.id,payroll.period):
        if saved:
            raise ValueError("Existe un salario individual aprobado; conciliar nómina.")
        return None
    if worker.admission_date>start or (worker.termination_date and worker.termination_date<end) or len(payroll_period_intersections(periods_for_employee(db,worker.id),start,end))>1:
        if saved or data.get("reposo_present"):
            raise ValueError("Vínculo parcial o mixto con reposo: conciliá el salario antes de cerrar.")
        return None
    profile=db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id==worker.id))
    monthly=monthly_profile_candidate(worker,profile) and (monthly_salary_type(worker.payment_frequency) or monthly_salary_type(getattr(profile,"salary_type",None)))
    if not monthly or "parcial" in str(worker.contract_type or "").casefold():
        if saved or data.get("reposo_present"):
            raise ValueError("Modalidad sin homologar con reposo: conciliá el salario antes de cerrar.")
        return None
    vac=salary_offsets(db,worker,payroll.period)
    advances=data["advance_proposal"]
    advance_rows=advances["rows"] if advances["can_auto_apply"] else []
    unpaid=data["suggested_paid_days"]
    from .labor_calculator import monthly_salary_amount
    absence=line.base_salary-monthly_salary_amount(line.base_salary,unpaid,"ips_truncate") if unpaid is not None else 0
    vacation=sum(r["amount"] for r in vac)
    advance=sum(r["amount"] for r in advance_rows)
    if not (saved or vacation or advance or absence):
        return None
    if not saved and (line.other_discount_note or line.other_discount or line.advances or line.absences_discount or
                      (line.ips_base is not None and line.ips_base!=(line.gross if worker.ips_contributor else 0)) or
                      (worker.ips_contributor and line.ips_basis_note)):
        raise ValueError("Hay descuentos o base IPS manuales; no se sustituyen automáticamente.")
    if saved and (line.other_discount,line.advances,line.absences_discount)!=saved[1:]:
        raise ValueError("Los descuentos automáticos fueron modificados; conciliá la línea.")
    if official_salary_period_submitted(db,payroll.company_id,payroll.period):
        raise ValueError("El período ya tiene presentación oficial.")
    gross=sum(getattr(line,key) for key in ("base_salary","overtime","commissions","bonuses","other_income"))
    base=gross-absence if worker.ips_contributor else 0
    rate=Decimal(str(line.ips_rate or 0))
    if worker.ips_contributor and line.ips_rate is None:
        raise ValueError("Falta tasa IPS guardada.")
    ips=rounded(Decimal(base)*rate/100)
    credit=sum(r.get("ips_withheld",0) for r in vac)
    if credit:
        if not worker.ips_contributor or rate != Decimal("9") or credit>ips or vacation>base:
            raise ValueError("IPS vacacional retenido incompatible con la base o régimen de esta nómina.")
        ips-=credit
    total=absence+vacation+advance+ips
    if total>gross:
        raise ValueError("Pagos y descuentos superan los haberes.")
    digest=sha256(json.dumps({"vac":vac,"adv":advance_rows,"absence":absence,
          "novelty":data["fingerprint"] if absence else "", "gross":gross,"base":base,"rate":str(rate)},sort_keys=True).encode()).hexdigest()
    note=f"{PREFIX}{digest}:{vacation}:{advance}:{absence}" + (f":{credit}" if credit else "")
    return dict(absences_discount=absence,advances=advance,other_discount=vacation,
                other_discount_note=note,ips_base=base,ips_employee=ips,total_discounts=total,net=gross-total,
                ips_basis_note=("Base mensual conservada; IPS obrero retenido en vacaciones: Gs. "+str(credit)) if credit else "Base IPS: haberes menos ausencias sin goce aprobadas." if absence and worker.ips_contributor else "")

def sync_line(db,payroll,line):
    if payroll.status=="Cerrada":
        return False
    db.scalar(select(Employee).where(Employee.id==line.employee_id).with_for_update())
    values=proposal(db,payroll,line)
    if not values:
        return False
    changed=any(getattr(line,k)!=v for k,v in values.items())
    if changed:
        detail=db.scalar(select(PayrollComplianceDetail).where(PayrollComplianceDetail.payroll_line_id==line.id))
        if detail and line.ips_base!=values["ips_base"]:
            # A saved detail may use a reviewed employer contribution; do not infer a new rate.
            raise ValueError("La base IPS cambió y existe asistencia guardada. Revisá la línea antes de actualizar el aporte patronal.")
        for key,value in values.items():
            setattr(line,key,value)
    return changed

def verify_line(db,payroll,line):
    values=proposal(db,payroll,line)
    if values and any(getattr(line,k)!=v for k,v in values.items()):
        raise ValueError("Novedades o pagos cambiaron; actualizá la nómina antes de cerrar.")
