"""Projected reminders only. Explicit dates stay authoritative, including old records.

MTESS https://www.mtess.gov.py/?page_id=31365 and Res. 991/24 annex II, arts. 15, 55.
Emergency window https://www.mtess.gov.py/?p=37843
IPS https://portal.ips.gov.py/sistemas/ipsportal/contenido.php?c=295 and
https://portal.ips.gov.py/sistemas/ipsportal/archivos/archivos/1701698759.pdf
"""
from collections import defaultdict
from datetime import date, timedelta
from functools import lru_cache
import json
import re
from typing import NamedTuple

from sqlalchemy import and_, case, func, select

from .models import Branch, BranchComplianceProfile, Company, ComplianceEvent, Employee
from .national_holidays import national_holidays
from .payroll_calendar import HOLIDAYS_2026

REOP_30 = frozenset({
    "Entrada", "Salida", "Permiso", "Vacaciones", "Amonestación", "Apercibimiento",
    "Ausencia", "Suspensión", "Preaviso", "Abandono", "Guardería", "Sala de lactancia",
})
SETTLEMENT = "Liquidación final de haberes"
SALARIES = {"Liquidación salarial", SETTLEMENT}
IPS_DAYS = {"Servicio doméstico": 10, "0001 y 0002": 11, "0051 a 9999": 14,
            "Agricultura y ganadería (01 y 02)": 14, "0006 a 0008": 17, "0003 a 0005": 20}
DAY = timedelta(days=1)


class Deadline(NamedTuple):
    due: date | None
    rule: str


@lru_cache(maxsize=24)
def _non_working(year):
    return frozenset(HOLIDAYS_2026 if year == 2026 else national_holidays(year))


@lru_cache(maxsize=4096)
def _business_after(day, count):
    while count:
        day += DAY
        if day.weekday() < 5 and day not in _non_working(day.year):
            count -= 1
    return day


def _month(day, offset):
    year, month = divmod(day.month - 1 + offset, 12)
    return date(day.year + year, month + 1, 1)


def deadline(authority, kind, start, manual=None, patronal="", fields=None):
    """Use administrative working days, distinct from vacation entitlement days."""
    if manual:
        return Deadline(manual, "Fecha manual")
    if not start or not 2026 <= start.year <= 9997:
        return Deadline(None, "Verificá el calendario del período")
    fields = fields or {}
    if authority == "REI":
        if kind in ("Entrada", "Salida"):
            zone = fields.get("zona")
            if zone not in ("Urbana", "Rural"):
                return Deadline(None, "Indicá la zona urbana o rural del movimiento")
            days = 3 if zone == "Urbana" else 10
            return Deadline(_business_after(start, days), f"Zona {zone.lower()} · {days} días hábiles")
        if kind == "Reposo":
            return Deadline(_business_after(start, 30), "Reposo · 30 días hábiles")
        if kind == "Aportes":
            plan = fields.get("planilla")
            if isinstance(plan, str) and plan in IPS_DAYS:
                return Deadline(_month(start, 1).replace(day=IPS_DAYS[plan]), "Pago de aportes · " + plan)
            return Deadline(None, "Seleccioná la planilla de aportes")
        return Deadline(None, "Confirmá el plazo de declaración en REI. El calendario de pago es distinto")
    if authority != "REOP":
        return Deadline(None, "Verificá el sistema")
    if kind in REOP_30:
        due = _business_after(start, 30)
        rule = "30 días hábiles desde la habilitación" if kind in ("Guardería", "Sala de lactancia") else "30 días hábiles desde el inicio"
        if kind == "Permiso":
            rule += " · verificá el tipo de permiso"
    elif kind == "Accidente laboral":
        due, rule = start + 8 * DAY, "8 días corridos desde el accidente"
    elif kind in SALARIES:
        number = re.sub(r"[.\s]", "", patronal or "")
        if not re.fullmatch(r"[0-9]{1,20}", number):
            return Deadline(None, "Verificá el número patronal MTESS del establecimiento")
        limit = 10 + int(number[-1])
        due = _business_after(_month(start, 2) - DAY, limit)
        rule = f"Patronal terminada en {number[-1]} · día hábil {limit} del segundo mes siguiente"
    elif kind == "Aguinaldo":
        due = _business_after(date(start.year, 12, 31), 10)
        rule = "Aguinaldo anual · décimo día hábil del año siguiente"
    else:
        return Deadline(None, "Confirmá la fecha en REOP. El instructivo no fija un plazo específico")
    if date(2026, 12, 12) <= due <= date(2026, 12, 22):
        rule = f"Res. 1499/2026 · plazo base {due:%d/%m}, 10 días hábiles desde el fin de la suspensión"
        due = _business_after(date(2026, 12, 22), 10)
    return Deadline(due, rule)


def event_fields(raw):
    try:
        payload = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    value = payload.get("fields") if isinstance(payload, dict) else None
    return value if isinstance(value, dict) else {}


def projected(db, *scope):
    """Stream just the columns needed for a tenant-scoped deadline projection."""
    if not scope:
        raise ValueError("Se requiere el alcance de la consulta.")
    e = ComplianceEvent
    stmt = (select(e.id, e.company_id, Company.legal_name, e.authority, e.event_type,
                   e.event_date, e.due_date, e.status,
                   case((e.authority == "REI", e.payload_json), else_="").label("raw"),
                   func.coalesce(func.nullif(BranchComplianceProfile.mtess_employer_number, ""),
                                 Company.mtess_employer_number).label("patronal"))
            .select_from(e).join(Company, Company.id == e.company_id)
            .outerjoin(Employee, and_(Employee.id == e.employee_id, Employee.company_id == e.company_id))
            .outerjoin(Branch, and_(Branch.id == func.coalesce(e.branch_id, Employee.branch_id),
                                   Branch.company_id == e.company_id))
            .outerjoin(BranchComplianceProfile, BranchComplianceProfile.branch_id == Branch.id)
            .where(*scope))
    for row in db.execute(stmt.execution_options(yield_per=500)):
        yield row, deadline(row.authority, row.event_type, row.event_date, row.due_date,
                            row.patronal, event_fields(row.raw) if row.raw else None)


def counts_by_company(db, today, *scope):
    counts = defaultdict(lambda: [0, 0])
    for row, estimate in projected(db, *scope):
        totals = counts[row.company_id]
        totals[0] += 1
        if estimate.due and estimate.due < today:
            totals[1] += 1
    return dict(counts)
