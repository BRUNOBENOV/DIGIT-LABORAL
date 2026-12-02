"""Bound a professional salary calculation to a single effective link.

Days paid remain explicit accounting evidence, not an automatic count of
calendar days. No change to the calculation engine's existing divisor/rate.
"""
from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation


def partial_interval(period, month_start, month_end):
    first=max(month_start,period.admission_date)
    last=min(month_end,period.termination_date or month_end)
    return (first,last) if first!=month_start or last!=month_end else None


def verify_partial_salary(period, month_start, month_end, data):
    interval=partial_interval(period,month_start,month_end)
    if interval is None:
        return None
    first,last=interval
    if first>last:
        raise ValueError("El vínculo no coincide con el mes liquidado.")
    if (str(data.get("period_start") or "")!=first.isoformat()
            or str(data.get("period_end") or "")!=last.isoformat()):
        raise ValueError(f"Indicá el período efectivo completo del vínculo: {first:%d/%m/%Y} al {last:%d/%m/%Y}.")
    basis=str(data.get("pay_basis") or "monthly")
    calendar_days=(last-first).days+1
    # For monthly workers keep the existing divisor 30. In February a
    # commercial payroll can contain up to 30 nominal days, not only 28/29.
    nominal_max=min(30,calendar_days+max(0,30-monthrange(month_start.year,month_start.month)[1]))
    if basis not in {"monthly","daily"}:
        raise ValueError("Seleccioná la modalidad remunerativa.")
    maximum=calendar_days if basis=="daily" else nominal_max
    def explicit_days(key,limit):
        try:
            value=Decimal(str(data.get(key) or ""))
            if not value.is_finite() or value!=value.to_integral_value() or not 0<=value<=limit:
                raise ValueError
        except (InvalidOperation,ValueError):
            raise ValueError(f"Confirmá {key=='days_paid' and 'los días remunerados' or 'las jornadas trabajadas'} dentro del vínculo (0 a {limit}).") from None
        return int(value)
    paid=explicit_days("days_paid",maximum)
    worked=explicit_days("days_worked",calendar_days)
    if data.get("partial_link_reviewed")!="on" or not 12<=len(str(data.get("partial_link_evidence") or "").strip())<=500:
        raise ValueError("Confirmá los días y consigná su respaldo documental; no se presumen jornadas.")
    return dict(employment_period_id=period.id,start=first.isoformat(),end=last.isoformat(),
                calendar_days=calendar_days,days_paid=paid,days_worked=worked,pay_basis=basis,
                reason=str(data["partial_link_evidence"]).strip())
