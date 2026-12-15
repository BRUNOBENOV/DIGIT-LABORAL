"""Internal reconciliation of documented ordinary vacation payments.

Never infer a payment or apply the additional portion of double vacation pay.
For expressly reconciled double pay, only the ordinary portion is allocated.
Official REOP exports need their separate concept reconciliation.
"""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import select
import json

from .models import Vacation, ComplianceEvent, EmployeeComplianceProfile
from .vacation_planning import business_day, proposal
from .payroll_calendar import monthly_profile_candidate, daytime_shift, has_night_schedule

LABEL = "Remuneración vacacional ya abonada"


def allocate(amount, start, end):
    if not start or not end or not 0 <= (end-start).days <= 730 or amount <= 0:
        raise ValueError("Fechas o importe vacacional inválidos.")
    days = defaultdict(int)
    cursor = start
    while cursor <= end:
        if business_day(cursor):
            days[cursor.strftime("%Y-%m")] += 1
        cursor += timedelta(days=1)
    if not days:
        raise ValueError("No hay días hábiles para distribuir el pago.")
    total = sum(days.values())
    result = {}
    used = cumulative = 0
    for month, count in sorted(days.items()):
        cumulative += count
        target = int((Decimal(amount)*cumulative/total).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        result[month] = target-used
        used = target
    return result


def ordinary_ips_credit(amount):
    """General regime 9%, commercial rounding to integer guaraníes."""
    return int((Decimal(amount) * Decimal("0.09")).quantize(
        Decimal("1"), rounding=ROUND_HALF_UP))


def payment_snapshot(db, item, payload, today, *, ordinary_ips_withheld=0, ips_evidence=""):
    employee = item.employee
    profile = db.scalar(select(EmployeeComplianceProfile).where(EmployeeComplianceProfile.employee_id==employee.id))
    if (item.status not in {"Aprobada","Completada"} or not item.payment_date or item.payment_date>today
            or not item.paid_amount or not item.start_date or not item.end_date
            or not profile or not monthly_profile_candidate(employee, profile)
            or not daytime_shift(profile.shift) or has_night_schedule(profile.work_schedule)
            or profile.daily_hours!=8 or profile.weekly_hours!=48):
        raise ValueError("La imputación automática requiere pago real y régimen mensual diurno confirmado de 48 horas.")
    p = proposal(db,employee,item.period_year,today,start=item.start_date,end=item.end_date,
        category=payload.get("wage_category","general_day"),minimum_manual=payload.get("minimum_manual",0),daily_rate=payload.get("daily_rate",0))
    if (p["factor"] not in {1,2} or p["legal_days"]<=0 or p["days"]!=item.entitled_days
            or not p["amount"] or item.paid_amount!=p["amount"]):
        raise ValueError("El pago no coincide con la remuneración calculada o el derecho no está verificado: requiere conciliación individual.")
    ordinary = int((Decimal(item.paid_amount)/p["factor"]).quantize(Decimal("1"),rounding=ROUND_HALF_UP))
    if ordinary_ips_withheld:
        if (not employee.ips_contributor or ordinary_ips_withheld != ordinary_ips_credit(ordinary)
                or len(str(ips_evidence).strip()) < 3):
            raise ValueError("Registrá el aporte obrero ordinario del 9% ya retenido y la referencia del comprobante; otros regímenes requieren revisión.")
    snapshot = {"vacation_id":item.id,"ordinary_amount":ordinary,"factor":p["factor"],"start":item.start_date.isoformat(),"end":item.end_date.isoformat(),
            "paid_amount":item.paid_amount,"payment_date":item.payment_date.isoformat(),
            "allocation":allocate(ordinary,item.start_date,item.end_date)}
    if ordinary_ips_withheld:
        snapshot.update(ordinary_ips_withheld=ordinary_ips_withheld,
            ips_evidence=str(ips_evidence).strip()[:200],
            ips_allocation=allocate(ordinary_ips_withheld,item.start_date,item.end_date))
    return snapshot


def salary_offsets(db, employee, month):
    if not employee:
        return []
    if not month:
        return []
    first = date.fromisoformat(month+"-01")
    from calendar import monthrange
    last = first.replace(day=monthrange(first.year,first.month)[1])
    events = db.scalars(select(ComplianceEvent).where(ComplianceEvent.company_id==employee.company_id,
        ComplianceEvent.employee_id==employee.id, ComplianceEvent.authority=="REOP",
        ComplianceEvent.event_type=="Vacaciones", ComplianceEvent.status!="Anulado"))
    result = []
    seen = set()
    for event in events:
        data = json.loads(event.payload_json or "{}")
        snapshot = data.get("salary_payment_allocation")
        if not snapshot:
            continue
        item = db.get(Vacation, snapshot["vacation_id"])
        if not item or item.employee_id!=employee.id:
            raise ValueError("Pago vacacional sin vínculo válido.")
        expected = snapshot.get("allocation",{}).get(month,0)
        if not expected and not (item.start_date and item.end_date and item.start_date<=last and item.end_date>=first):
            continue
        if (item.status not in {"Aprobada","Completada"} or snapshot["paid_amount"]!=item.paid_amount
                or not item.payment_date or item.payment_date.isoformat()!=snapshot["payment_date"]
                or not item.start_date or item.start_date.isoformat()!=snapshot["start"]
                or not item.end_date or item.end_date.isoformat()!=snapshot["end"]
                or snapshot.get("factor",1) not in {1,2}
                or snapshot.get("ordinary_amount",item.paid_amount)!=int((Decimal(item.paid_amount)/snapshot.get("factor",1)).quantize(Decimal("1"),rounding=ROUND_HALF_UP))
                or snapshot["allocation"]!=allocate(snapshot.get("ordinary_amount",item.paid_amount),item.start_date,item.end_date)):
            raise ValueError("Cambió el respaldo de un pago vacacional. Conciliá el movimiento antes de liquidar.")
        from .salary_month_defaults import current_date
        if item.payment_date > current_date():
            continue
        if expected:
            if item.id in seen:
                raise ValueError("Hay más de un respaldo de pago para la misma vacación; conciliá antes de liquidar.")
            seen.add(item.id)
            row = {"vacation_id":item.id,"amount":expected,"payment_date":snapshot["payment_date"]}
            withheld = snapshot.get("ordinary_ips_withheld", 0)
            if withheld:
                if (not employee.ips_contributor
                        or withheld != ordinary_ips_credit(snapshot["ordinary_amount"])
                        or not snapshot.get("ips_evidence")
                        or snapshot.get("ips_allocation") != allocate(withheld,item.start_date,item.end_date)):
                    raise ValueError("Cambió el respaldo del IPS retenido en vacaciones; conciliá antes de liquidar.")
                row["ips_withheld"] = snapshot["ips_allocation"].get(month, 0)
            result.append(row)
    return sorted(result,key=lambda row:row["vacation_id"])


def planned_salary_offsets(db, employee, month, confirmed=()):
    """Read-only ordinary vacation projection, never used in payroll deductions.

    A proposal is conditional on later payment reconciliation, not proof of
    payment or permission to alter an approved salary.
    """
    from calendar import monthrange
    from .salary_month_defaults import current_date
    from .vacation_planning import event_for_vacation
    if not employee or not month:
        return []
    first = date.fromisoformat(month + "-01")
    last = first.replace(day=monthrange(first.year, first.month)[1])
    today = current_date()
    profile = db.scalar(select(EmployeeComplianceProfile).where(
        EmployeeComplianceProfile.employee_id == employee.id))
    if (not profile or not monthly_profile_candidate(employee, profile)
            or not daytime_shift(profile.shift) or has_night_schedule(profile.work_schedule)
            or profile.daily_hours != 8 or profile.weekly_hours != 48):
        return []
    confirmed_ids = {row["vacation_id"] for row in confirmed}
    items = db.scalars(select(Vacation).where(
        Vacation.employee_id == employee.id,
        Vacation.status.in_(("Aprobada", "Completada")),
        Vacation.start_date <= last, Vacation.end_date >= first,
    ).order_by(Vacation.id)).all()
    result = []
    for item in items:
        if item.id in confirmed_ids:
            continue
        # Overlapping grants are not safe to project cumulatively.
        if any(other.id != item.id and other.start_date <= item.end_date
               and other.end_date >= item.start_date for other in items):
            continue
        event = event_for_vacation(db, item)
        if not event or event.status == "Anulado":
            continue
        try:
            payload = json.loads(event.payload_json or "{}")
            p = proposal(db, employee, item.period_year, today,
                start=item.start_date, end=item.end_date,
                category=payload.get("wage_category", "general_day"),
                minimum_manual=payload.get("minimum_manual", 0),
                daily_rate=payload.get("daily_rate", 0))
            if (p["factor"] not in {1, 2} or p["legal_days"] <= 0
                    or p["days"] != item.entitled_days or not p["amount"]
                    or p.get("entitlement_pending")
                    or (item.paid_amount not in (None, 0) and item.paid_amount != p["amount"])):
                continue
            ordinary = int((Decimal(p["amount"]) / p["factor"]).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP))
            amount = allocate(ordinary, item.start_date, item.end_date).get(month, 0)
            if amount:
                result.append({"vacation_id": item.id, "amount": amount,
                    "factor": p["factor"], "payment_date": (
                        item.payment_date.isoformat() if item.payment_date else None),
                    "future_payment": bool(item.payment_date and item.payment_date > today)})
        except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
            continue
    return result


def salary_proration_state(data, ordinary_amount, *, verified_absence_days=None):
    """Classify a monthly salary before applying a second vacation deduction.

    A reduced salary is not itself evidence of a vacation payment. Only
    documented unpaid absences justify automatically combining a reduced
    salary base with another vacation deduction.
    """
    if not ordinary_amount or data.get("pay_basis", "monthly") != "monthly":
        return "full"
    try:
        days = Decimal(str(data.get("days_paid") or "0"))
        salary = Decimal(str(data.get("salary") or "0"))
        if not days.is_finite() or not salary.is_finite() or salary <= 0 or not 0 <= days <= 30:
            return "review"
        if days == 30:
            return "full"
        if verified_absence_days is not None and days == Decimal(str(verified_absence_days)):
            return "absence"
        reduction = salary * (30-days) / 30
        if abs(reduction - Decimal(ordinary_amount)) <= 1:
            return "already_prorated"
        return "review"
    except (ValueError, TypeError, ArithmeticError):
        return "review"


def suggested_separate_salary_days(salary, ordinary_amount):
    """Return remaining commercial days only when the amount matches whole days.

    A salary change, non-standard basis or fractional discrepancy must not
    silently transform a vacation payment into fewer salaried days.
    """
    try:
        base = Decimal(str(salary))
        ordinary = Decimal(str(ordinary_amount))
        if not base.is_finite() or not ordinary.is_finite() or base <= 0 or not 0 < ordinary <= base:
            return None
        vacation_days = int((ordinary * 30 / base).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if not 1 <= vacation_days <= 30 or abs(base * vacation_days / 30 - ordinary) > 1:
            return None
        return 30 - vacation_days
    except (ValueError, TypeError, ArithmeticError):
        return None
