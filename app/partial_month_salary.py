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
            raw=data.get(key)
            value=Decimal(str(raw)) if raw is not None and not isinstance(raw,bool) else Decimal("NaN")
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


def partial_payroll_issue(period, month_start, month_end, line, detail, item):
    """Return a blocking reason for a new partial payroll, without rewriting it."""
    from .salary_data import APPROVED, object_json
    interval=partial_interval(period,month_start,month_end)
    if interval is None:
        return None
    if (item is None or item.status not in APPROVED or item.source!="Centro laboral"
            or item.employee_id!=line.employee_id or period.employee_id!=line.employee_id):
        return "Mes parcial: primero guardá y aprobá la liquidación salarial del vínculo con respaldo de días."
    inputs=object_json(item.input_json)
    result=object_json(item.result_json)
    try:
        evidence=verify_partial_salary(period,month_start,month_end,inputs)
        if (str(inputs.get("employment_period_id"))!=str(period.id)
                or result.get("employment_period_id")!=period.id
                or result.get("partial_link_provenance")!=evidence
                or result.get("partial") or item.reference_period!=month_start.strftime("%Y-%m")
                or item.calculation_type!="suite_salary" or result.get("kind")!="salary"):
            raise ValueError
    except (ValueError,TypeError):
        return "Mes parcial: el cálculo aprobado no contiene un respaldo válido del vínculo. No se sustituye automáticamente."
    if (detail is None or detail.period_start!=interval[0] or detail.period_end!=interval[1]
            or detail.days_worked!=evidence["days_worked"]):
        return "Mes parcial: guardá las fechas y jornadas de asistencia que figuran en el recibo aprobado."
    for key in ("gross","discounts","net"):
        if type(result.get(key)) is not int:
            return "Mes parcial: importes del recibo aprobado incompletos."
    if (result["gross"]!=line.gross or result["discounts"]!=line.total_discounts
            or result["net"]!=line.net or item.amount!=line.net):
        return "Mes parcial: los importes de la nómina no coinciden con el recibo aprobado."
    # Equal totals alone cannot establish equal taxable bases or classifications.
    # Compare the saved concepts, never recompute the approved receipt.
    from .approved_salary_import import _professional_line
    errors=[]
    expected, complements=_professional_line(item,inputs,result,errors)
    if errors:
        return "Mes parcial: conceptos aprobados incompletos o inválidos."
    fields=("base_salary","overtime","commissions","bonuses","other_income",
            "absences_discount","advances","other_discount","ips_employee","ips_base","ips_rate")
    if any(getattr(line,k,None)!=getattr(expected,k) for k in fields):
        return "Mes parcial: los conceptos o la base y tasa IPS no coinciden con el recibo aprobado."
    try:
        hours=Decimal(str(inputs.get("hours_worked") or "0"))
        employer=result["employer_contribution"]
        if (not hours.is_finite() or not 0<=hours<=evidence["days_worked"]*24
                or hours!=hours.quantize(Decimal("0.01"))
                or type(employer) is not int or not 0<=employer<=2147483647):
            raise ValueError
    except (ValueError,TypeError,ArithmeticError,KeyError):
        return "Mes parcial: asistencia o aporte patronal del recibo inválido."
    if (getattr(detail,"hours_worked",None)!=hours
            or getattr(detail,"employer_ips",None)!=employer
            or any(getattr(detail,k,None)!=complements[k] for k in
                   ("overtime_day","overtime_night","night_surcharge","holidays","family_allowance"))):
        return "Mes parcial: la asistencia, el aporte patronal o los complementos difieren del recibo aprobado."
    return None


def approved_partial_payroll_values(period, employee, first, last, item):
    """Copy economic concepts from the approved snapshot, without recalculating."""
    from types import SimpleNamespace
    from .approved_salary_import import _professional_line, _saved_no_ips
    from .salary_data import object_json, APPROVED
    from .labor_calculator import amount
    if (not item or item.status not in APPROVED or item.company_id!=employee.company_id
            or item.employee_id!=employee.id or item.source!="Centro laboral"):
        raise ValueError("Primero aprobá el recibo individual del mes parcial.")
    inputs=object_json(item.input_json)
    result=object_json(item.result_json)
    evidence=verify_partial_salary(period,first,last,inputs)
    if evidence is None:
        raise ValueError("No es un período parcial.")
    errors=[]
    line,complements=_professional_line(item,inputs,result,errors)
    if errors:
        raise ValueError("Recibo parcial: "+"; ".join(errors))
    if bool(employee.ips_contributor)==_saved_no_ips(inputs):
        raise ValueError("La condición IPS del recibo difiere del vínculo vigente.")
    try:
        hours=Decimal(str(inputs.get("hours_worked") or "0"))
        if (not hours.is_finite() or not 0<=hours<=evidence["days_worked"]*24
                or hours!=hours.quantize(Decimal("0.01"))):
            raise ValueError
        rate=Decimal(str(line.ips_rate))
        if not rate.is_finite() or not 0<=rate<=100 or rate!=rate.quantize(Decimal("0.01")):
            raise ValueError
        if amount(Decimal(line.ips_base)*rate/100)!=line.ips_employee:
            raise ValueError
        employer=result["employer_contribution"]
        if type(employer) is not int or not 0<=employer<=2147483647:
            raise ValueError
        if not employee.ips_contributor and (line.ips_base or line.ips_employee or employer):
            raise ValueError
    except (ValueError,TypeError,ArithmeticError,KeyError):
        raise ValueError("El recibo parcial contiene base, aporte o asistencia incompatible.") from None
    values=dict(vars(line))
    values["employee_id"]=employee.id
    values["ips_basis_note"]=str(inputs.get("ips_reason") or f"Base del recibo aprobado #{item.id}")[:300]
    values["other_discount_note"]=values["other_discount_note"][:300]
    money=("base_salary","overtime","commissions","bonuses","other_income","absences_discount",
           "advances","other_discount","ips_employee","ips_base","gross","total_discounts","net")
    if any(type(values[k]) is not int or not 0<=values[k]<=2147483647 for k in money):
        raise ValueError("Importes fuera del rango de nómina.")
    if (sum(values[k] for k in money[:5])!=line.gross
            or sum(values[k] for k in ("ips_employee","absences_discount","advances","other_discount"))!=line.total_discounts
            or line.gross-line.total_discounts!=line.net):
        raise ValueError("Los conceptos del recibo parcial no concilian con sus totales.")
    details=dict(period_start=date.fromisoformat(evidence["start"]),period_end=date.fromisoformat(evidence["end"]),
        days_worked=evidence["days_worked"],hours_worked=hours,
        payment_method=str(inputs.get("payment_method") or "")[:60],employer_ips=employer,
        **{k:complements[k] for k in ("overtime_day","overtime_night","night_surcharge","holidays","family_allowance")})
    issue=partial_payroll_issue(period,first,last,SimpleNamespace(**values),SimpleNamespace(**details),item)
    if issue:
        raise ValueError(issue)
    return values,details
