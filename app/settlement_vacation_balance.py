"""Conservative, versioned proposal of acquired vacation balances for an exit."""
from collections import defaultdict
from datetime import date
import hashlib
import json
from sqlalchemy import select

from .labor_calculator import anniversary, completed_years, CalculationError
from .labor_rules import vacation_entitlement_days
from .models import Vacation, EmployeeEvent, FinalSettlement
from .legacy_vacation_import import EVENT_TYPE, event_legacy_data
from .vacation_integration import INACTIVE, is_integrated
from .unified_labor_history import vacation_period_dates


def match_legacy_vacation_sources(events, records, period_contexts):
    """Associate DOS evidence only with an exact, uniquely confirmed movement.

    Compare the recorded period, actual dates and days. Do not infer payment
    or attribute an unmatched source to the latest contract.
    """
    matched = {}
    errors = []
    claimed = set()
    for event in events:
        data = event_legacy_data(event) or {}
        matches = []
        for record in records:
            context = period_contexts.get(record.id, {})
            if context.get("state") != "Vínculo confirmado" or not context.get("period_id"):
                continue
            start, end = context.get("period_from"), context.get("period_to")
            if (start and end and record.status == "Completada"
                    and record.start_date and record.end_date and record.used_days > 0
                    and event.effective_date == record.start_date
                    and data.get("period_from") == start.isoformat()
                    and data.get("period_to") == end.isoformat()
                    and data.get("vacation_start") == record.start_date.isoformat()
                    and data.get("vacation_end") == record.end_date.isoformat()
                    and type(data.get("days")) is int and data["days"] == record.used_days):
                matches.append(record)
        if len(matches) != 1:
            errors.append(f"Respaldo DOS #{event.id} sin movimiento atribuido único; revisar antes de calcular.")
        elif matches[0].id in claimed:
            errors.append(f"Respaldo DOS #{event.id} duplica otro antecedente del mismo movimiento.")
        else:
            row = matches[0]
            claimed.add(row.id)
            matched[event.id] = (row.id, period_contexts[row.id]["period_id"])
    return matched, errors


def proposal(db, employee, end, reason, *, review_period_id=None):
    from .employment_period_service import require_legacy_period_scope, periods_for_employee
    # Explicit period selection is used only by the documentary review screen;
    # the existing approval path retains its compatibility gate.
    periods = periods_for_employee(db, employee.id) if review_period_id is not None else None
    if review_period_id is not None:
        from .models import EmployeeExit
        period = next((p for p in periods if p.id == review_period_id), None)
        if period is None or period.status != "Cerrado" or period.termination_date != end:
            raise ValueError("Seleccioná un vínculo cerrado con fecha de egreso coincidente.")
        record = db.get(EmployeeExit, period.employee_exit_id)
        if (not record or record.employee_id != employee.id or record.company_id != employee.company_id
                or record.status != "Efectivo" or record.effective_date != end or record.reason != reason):
            raise ValueError("El egreso formal no coincide con el vínculo seleccionado.")
        admission = period.admission_date
    else:
        period = require_legacy_period_scope(db, employee, employee.admission_date, end, exact=True)
        admission = employee.admission_date
    if end < admission:
        raise ValueError("Fecha de egreso anterior al ingreso.")
    records=list(db.scalars(select(Vacation).where(Vacation.employee_id==employee.id).order_by(Vacation.id)))
    events=list(db.scalars(select(EmployeeEvent).where(EmployeeEvent.employee_id==employee.id,
        EmployeeEvent.event_type==EVENT_TYPE).order_by(EmployeeEvent.id)))
    paid=list(db.scalars(select(FinalSettlement.id).where(FinalSettlement.employee_id==employee.id,
        FinalSettlement.company_id==employee.company_id,FinalSettlement.status=="Pagada")))
    errors=[]
    period_evidence=None
    scoped_legacy=None
    if period is not None:
        from .models import EmploymentVacationLink
        from .employment_period_review import vacation_candidates
        from .employment_period_service import periods_for_employee
        periods=periods_for_employee(db,employee.id)
        links={x.vacation_id:x for x in db.scalars(select(EmploymentVacationLink).where(
            EmploymentVacationLink.vacation_id.in_([r.id for r in records])))}
        period_evidence=[period.id,period.seniority_from,[]]
        if period.seniority_from is None:
            errors.append("La antigüedad del vínculo todavía no fue determinada documentalmente.")
        selected_records=[]
        for r in records:
            if r.status in INACTIVE:
                continue
            link=links.get(r.id)
            candidates=vacation_candidates(periods,r)
            if review_period_id is not None and link and link.employment_period_id != period.id and candidates==[link.employment_period_id]:
                continue
            if link is None or link.employment_period_id != period.id or candidates!=[period.id]:
                errors.append(f"Vacaciones #{r.id}: atribución al vínculo no confirmada o inconsistente.")
            else:
                period_evidence[2].append((link.id,link.vacation_id,link.employment_period_id,link.reason))
                selected_records.append(r)
        if review_period_id is not None:
            if events:
                from .vacation_control import record_period_contexts
                active_records=[r for r in records if r.status not in INACTIVE]
                contexts=record_period_contexts(db,active_records)
                matched,source_errors=match_legacy_vacation_sources(events,active_records,contexts)
                errors.extend(source_errors)
                scoped_legacy=matched
                # Include every attribution used to distinguish another
                # contract, so changes invalidate the reviewed proposal.
                period_evidence.append(sorted((eid,rid,pid,
                    links[rid].id,links[rid].reason,contexts[rid]["period_from"],
                    contexts[rid]["period_to"]) for eid,(rid,pid) in matched.items()))
            records=selected_records
            if period.seniority_from != admission:
                errors.append("La antigüedad reconocida difiere del ingreso o falta determinarla; revisar el régimen de vacaciones.")
            paid=list(db.scalars(select(FinalSettlement.id).where(
                FinalSettlement.employee_id==employee.id, FinalSettlement.company_id==employee.company_id,
                FinalSettlement.employee_exit_id==period.employee_exit_id, FinalSettlement.status=="Pagada")))
    if paid:
        errors.append("Hay una liquidación final pagada en el vínculo o legajo; revisar posibles compensaciones anteriores.")
    groups=defaultdict(list)
    active=[r for r in records if r.status not in INACTIVE]
    for r in active:
        groups[r.period_year].append(r)
    matched_operational=set()
    for event in events:
        if scoped_legacy is not None:
            # Scoped matching has already validated all events against
            # confirmed records of this employee, including other links.
            continue
        data=event_legacy_data(event) or {}
        marker=f"[vacation-source:{event.id}]"
        matches=[r for r in active if r.status=="Completada" and r.start_date and r.end_date
            and data.get("vacation_start")==r.start_date.isoformat() and data.get("vacation_end")==r.end_date.isoformat()
            and data.get("days")==r.used_days and r.used_days>0
            and tuple(data.get(k) for k in ("period_from","period_to"))==tuple(
                x.isoformat() if x else None for x in vacation_period_dates(employee,r.period_year))]
        if len(matches)!=1:
            errors.append(f"Respaldo #{event.id} sin movimiento operativo equivalente único.")
        elif matches[0].id in matched_operational:
            errors.append(f"Respaldo #{event.id} comparte movimiento con otro antecedente; revisar duplicación.")
        else:
            matched_operational.add(matches[0].id)
    seen=[]
    rows=[]
    for n in range(1,completed_years(admission,end)+1):
        acquired=anniversary(admission,n)
        deadline=anniversary(admission,years=n,months=6)
        minimum=int(vacation_entitlement_days(admission,acquired).value)
        group=groups.pop(acquired.year,[])
        grants=[r for r in group if not is_integrated(r)]
        used=0
        # A single explicit grant, or completed imported goce covering the full minimum.
        entitlement=max(minimum,grants[0].entitled_days) if len(grants)==1 else minimum
        if len(grants)>1 or (grants and grants[0].entitled_days<minimum):
            errors.append(f"{acquired.year}: concesiones múltiples o inferiores al mínimo; conciliar.")
        for r in group:
            if r.status!="Completada":
                errors.append(f"{acquired.year}: movimiento no completado; verificar saldo y goce.")
                continue
            if not 0<=r.used_days<=r.entitled_days:
                errors.append(f"{acquired.year}: días registrados incoherentes.")
                continue
            if r.used_days:
                if (not r.start_date or not r.end_date or r.start_date<acquired or
                    r.start_date>r.end_date or r.end_date>end or r.used_days>(r.end_date-r.start_date).days+1):
                    errors.append(f"{acquired.year}: fechas de goce incompatibles.")
                    continue
                if any(r.start_date<=b and r.end_date>=a for a,b in seen):
                    errors.append(f"{acquired.year}: fechas superpuestas.")
                seen.append((r.start_date,r.end_date))
                if not r.paid_amount or not r.payment_date or r.payment_date>end:
                    errors.append(f"{acquired.year}: remuneración vacacional sin respaldo de pago suficiente.")
                used+=r.used_days
        if not grants and used<minimum:
            errors.append(f"{acquired.year}: no hay concesión anual explícita ni goce completo documentado.")
        if used>entitlement:
            errors.append(f"{acquired.year}: días usados superiores a la concesión.")
        balance=max(0,entitlement-used)
        # The statutory double scenario is supported only for explicit dismissal;
        # other contested causes remain manual.
        double=balance if reason=="dismissal" and end>deadline else 0
        if balance and end>deadline and reason in {"justified","worker_justified","other"}:
            errors.append(f"{acquired.year}: revisar procedencia de compensación doble por causal.")
        rows.append(dict(year=acquired.year,acquired=acquired.isoformat(),deadline=deadline.isoformat(),
            entitlement=entitlement,used=used,simple=balance-double,double=double))
    if groups:
        errors.append("Hay movimientos asignados a años sin aniversario adquirido al egreso.")
    simple=sum(r["simple"] for r in rows);double=sum(r["double"] for r in rows)
    if max(simple,double)>365:
        errors.append("Saldo superior al límite del formulario; revisar individualmente.")
    payload=[employee.id,employee.company_id,admission.isoformat(),end.isoformat(),reason,
        rows,errors,paid,[(r.id,r.period_year,r.status,r.entitled_days,r.used_days,r.start_date,r.end_date,
        r.paid_amount,r.payment_date,r.notes) for r in records],[(e.id,e.detail) for e in events]]
    if period_evidence is not None:
        payload.append(period_evidence)
    return dict(rows=rows,errors=errors,simple=simple,double=double,available=not errors,
        fingerprint=hashlib.sha256(json.dumps(payload,default=str,sort_keys=True).encode()).hexdigest())


def verify_selection(db,employee,data,*,apply=False):
    if data.get("kind")!="settlement" or data.get("vacation_balance_confirmed")!="on":
        return None
    if not employee:
        raise CalculationError("Seleccioná un funcionario para aplicar el saldo.", "pending_days")
    try:
        end=date.fromisoformat(data.get("end_date",""))
        if data.get("start_date")!=employee.admission_date.isoformat():
            raise ValueError("La fecha de ingreso no coincide con el vínculo.")
        from .employment_period_service import periods_for_employee
        effective = [p for p in periods_for_employee(db,employee.id) if p.status in {"Cerrado","Vigente"}]
        selected = None
        if len(effective) > 1:
            selected = next((p for p in effective if str(p.id)==str(data.get("employment_period_id"))
                and p.status=="Cerrado" and str(p.employee_exit_id)==str(data.get("employee_exit_id"))
                and p.admission_date==employee.admission_date),None)
            if selected is None:
                raise ValueError("Falta identificar el vínculo cerrado del saldo vacacional.")
        result=proposal(db,employee,end,data.get("reason"),review_period_id=selected.id if selected else None)
    except (ValueError,TypeError) as exc:
        raise CalculationError(str(exc),"pending_days") from exc
    if not result["available"] or result["fingerprint"]!=data.get("vacation_balance_fingerprint"):
        raise CalculationError("El saldo vacacional cambió o no está conciliado. Actualizá la propuesta o revisá manualmente.","pending_days")
    evidence="Períodos con saldo doble: "+", ".join(str(r["year"]) for r in result["rows"] if r["double"])+"; goce y vencimientos revisados."
    if apply:
        data["pending_days"]=str(result["simple"])
        data["double_days"]=str(result["double"])
        data["vacation_double_confirmed"]="on" if result["double"] else ""
        data["vacation_double_evidence"]=evidence if result["double"] else ""
    elif (data.get("pending_days")!=str(result["simple"]) or data.get("double_days")!=str(result["double"])
          or (result["double"] and (data.get("vacation_double_confirmed")!="on" or data.get("vacation_double_evidence")!=evidence))):
        raise CalculationError("Los días guardados difieren del saldo confirmado.","pending_days")
    return result
