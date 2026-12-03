"""Read-only reconciliation for explicit employment periods.

Prepared periods are simulated only when explicitly requested. No legacy
financial record is modified or attributed without evidence. A monthly payroll
line still has one employee key; split segments are not monetary allocations.
"""
from calendar import monthrange
from datetime import date, timedelta

from sqlalchemy import select

from .employment_period_service import periods_for_employee
from .labor_calculator import anniversary, seniority_projection
from .labor_rules import completed_years, vacation_entitlement_days
from .notice_scale import service_tenure
from .models import (ComplianceEvent, Employee, EmployeeExit, EmploymentPeriod, EmploymentPeriodSalary, EmploymentVacationLink,
                     FinalSettlement, Payroll, PayrollLine, Vacation)


def service_timeline(periods, today):
    """Calendar coverage of recorded effective relationships, not legal tenure.

    Count both boundary dates, exclude prepared links and future days.
    Refuse totals when historical intervals overlap or are inconsistent.
    """
    effective=sorted((p for p in periods if p.status in {"Cerrado","Vigente"}),
                     key=lambda p:(p.admission_date,p.id))
    rows, gaps, errors=[], [], []
    previous=None
    if sum(p.status=="Vigente" for p in effective)>1:
        errors.append("Hay más de un vínculo vigente.")
    for p in effective:
        end=p.termination_date
        if ((p.status=="Cerrado" and end is None)
                or (end is not None and end<p.admission_date)
                or (p.status=="Cerrado" and end>today)):
            errors.append(f"Vínculo #{p.id}: fechas efectivas incoherentes.")
            continue
        if p.admission_date>today:
            errors.append(f"Vínculo #{p.id}: ingreso efectivo posterior al corte.")
            continue
        last=min(end or today,today)
        if previous is not None:
            if p.admission_date<=previous:
                errors.append(f"Vínculo #{p.id}: superposición en el historial efectivo.")
            elif (p.admission_date-previous).days>1:
                gaps.append(dict(start=previous+timedelta(days=1),
                    end=p.admission_date-timedelta(days=1),
                    days=(p.admission_date-previous).days-1))
        rows.append(dict(period_id=p.id,start=p.admission_date,end=last,
                         days=(last-p.admission_date).days+1))
        previous=max(previous,last) if previous is not None else last
    return dict(rows=rows,gaps=gaps,errors=errors,
        effective_days=sum(r["days"] for r in rows) if rows and not errors else None,
        gap_days=sum(r["days"] for r in gaps) if rows and not errors else None,
        unresolved=sum(p.seniority_from is None for p in effective))


def monthly_segments(periods, salaries, year, month, *, include_prepared=False):
    start = date(year, month, 1)
    end = date(year, month, monthrange(year, month)[1])
    rows = []
    for period in sorted(periods, key=lambda p: (p.admission_date, p.id)):
        if period.status not in {"Vigente", "Cerrado"} and not (include_prepared and period.status == "Preparado"):
            continue
        first, last = max(start, period.admission_date), min(end, period.termination_date or end)
        if first > last:
            continue
        if rows and first <= rows[-1]["end"]:
            raise ValueError("Vínculos superpuestos; no se puede distribuir el mes.")
        ledger = sorted(salaries.get(period.id, []), key=lambda x: (x.effective_from, x.id))
        ledger = [x for x in ledger if period.admission_date <= x.effective_from <= last]
        boundaries = sorted({first, *(x.effective_from for x in ledger if first < x.effective_from <= last)})
        for index, begin in enumerate(boundaries):
            stop = boundaries[index + 1] - timedelta(days=1) if index + 1 < len(boundaries) else last
            change = next((x for x in reversed(ledger) if x.effective_from <= begin), None)
            rows.append(dict(period_id=period.id, status=period.status, start=begin, end=stop,
                             days=(stop-begin).days+1, salary=change.amount if change else None))
    return rows


def vacation_candidates(periods, vacation):
    """An anniversary and dated leave can narrow candidates, not prove payment."""
    result = []
    for p in periods:
        if p.status not in {"Cerrado", "Vigente"}:
            continue
        year_offset = vacation.period_year - p.admission_date.year
        if year_offset < 1 or year_offset > 200:
            continue
        acquired = anniversary(p.admission_date, year_offset)
        if p.termination_date and acquired > p.termination_date:
            continue
        if vacation.start_date and (vacation.start_date < acquired or
            (p.termination_date and vacation.start_date > p.termination_date)):
            continue
        if vacation.end_date and (vacation.end_date < acquired or
            (p.termination_date and vacation.end_date > p.termination_date)):
            continue
        result.append(p.id)
    return result


def review_periods(db, *, employee_id, allowed_company_ids, year, month, today):
    employee = db.scalar(select(Employee).where(
        Employee.id == employee_id, Employee.company_id.in_(allowed_company_ids)))
    if not employee:
        raise ValueError("Funcionario no encontrado.")
    periods = periods_for_employee(db, employee.id)
    timeline = service_timeline(periods,today)
    ids = [p.id for p in periods]
    salaries = {}
    if ids:
        for row in db.scalars(select(EmploymentPeriodSalary).where(
            EmploymentPeriodSalary.employment_period_id.in_(ids))):
            salaries.setdefault(row.employment_period_id, []).append(row)
    segment_errors=[]
    try:
        actual=monthly_segments(periods,salaries,year,month)
    except ValueError as exc:
        actual=[]
        segment_errors.append(str(exc))
    try:
        projected=monthly_segments(periods,salaries,year,month,include_prepared=True)
    except ValueError as exc:
        projected=[]
        if str(exc) not in segment_errors:
            segment_errors.append(str(exc))
    payroll = db.execute(select(PayrollLine, Payroll).join(Payroll, Payroll.id == PayrollLine.payroll_id)
        .where(PayrollLine.employee_id == employee.id, Payroll.company_id == employee.company_id,
               Payroll.period == f"{year:04d}-{month:02d}")).first()
    vacation_rows = list(db.scalars(select(Vacation).where(Vacation.employee_id == employee.id)
        .order_by(Vacation.period_year.desc(), Vacation.id)))
    links = {x.vacation_id: x for x in db.scalars(select(EmploymentVacationLink).where(
        EmploymentVacationLink.employment_period_id.in_(ids)))} if ids else {}
    vacations = []
    for v in vacation_rows:
        candidates = vacation_candidates(periods, v)
        link = links.get(v.id)
        vacations.append(dict(id=v.id, year=v.period_year, status=v.status,
            candidates=candidates, linked_period=link.employment_period_id if link else None,
            link_valid=bool(link and link.employment_period_id in candidates),
            link_reason=link.reason if link else None))
    exits = {x.id: x for x in db.scalars(select(EmployeeExit).where(
        EmployeeExit.employee_id == employee.id, EmployeeExit.company_id == employee.company_id))}
    settlements = {x.employee_exit_id: x for x in db.scalars(select(FinalSettlement).where(
        FinalSettlement.employee_id == employee.id, FinalSettlement.company_id == employee.company_id))}
    communications = {x.source_key: x for x in db.scalars(select(ComplianceEvent).where(
        ComplianceEvent.employee_id == employee.id, ComplianceEvent.company_id == employee.company_id))}
    summaries = []
    for p in periods:
        reference = min(today, p.termination_date or today)
        tenure = service_tenure(p.seniority_from, reference) if (
            p.status != "Preparado" and p.seniority_from and p.admission_date <= reference) else None
        # Physical relationship duration is independent of recognized seniority.
        service_years = completed_years(p.admission_date, reference) if p.status != "Preparado" and p.admission_date<=reference else None
        vacation_reference = vacation_entitlement_days(p.seniority_from, reference).value if tenure else None
        # Reference only: earlier payments and vacation balances remain separate.
        legal_projection = seniority_projection(p.seniority_from, reference) if tenure else None
        linked_exit = exits.get(p.employee_exit_id)
        if linked_exit and (linked_exit.status != "Efectivo" or linked_exit.effective_date != p.termination_date):
            linked_exit = None
        settlement = settlements.get(linked_exit.id) if linked_exit else None
        notices = []
        for authority in ("REOP", "REI"):
            # IPS applicability is current, not historical evidence. Show both
            # authorities for reconciliation without deciding historical duties.
            entry_key = f"employee:{employee.id}:period:{p.id}:entry:{authority.lower()}"
            exit_key = f"employee:{employee.id}:exit-workflow:{linked_exit.id}:{authority.lower()}" if linked_exit else None
            notices.append(dict(authority=authority, entry_key=entry_key,
                entry_status=communications[entry_key].status if entry_key in communications else None,
                exit_status=communications[exit_key].status if exit_key in communications else None))
        readiness = None
        if p.status == "Preparado":
            readiness = rehire_readiness(db, employee=employee, periods=periods,
                proposed=p, salaries=salaries, vacations=vacations, today=today)
            from .rehire_activation import operational_issues
            readiness["operational_issues"] = operational_issues(db,employee,periods,p,today)
            readiness["activation_enabled"] = readiness["documentary_ready"] and not readiness["operational_issues"]
        entry_review = None
        if p.status in {"Preparado", "Vigente"}:
            from .rehire_communications import entry_preview
            entry_review = entry_preview(db, employee, p)
        summaries.append(dict(id=p.id, status=p.status, admission=p.admission_date, termination=p.termination_date,
            seniority_from=p.seniority_from, readiness=readiness, entry_review=entry_review,
            service_years=service_years, tenure=tenure, vacation_reference=vacation_reference,
            legal_projection=legal_projection,
            settlement_id=settlement.id if settlement else None,
            settlement_status=settlement.status if settlement else None,
            settlement_amount=settlement.approved_amount if settlement else None,
            notices=notices))
    from .payroll_period_reconciliation import reconciliation_state
    allocation = reconciliation_state(db, employee, payroll[0], payroll[1]) if payroll else None
    from .mixed_payroll_sources import employee_mixed_receipt_inventory
    mixed_receipts = employee_mixed_receipt_inventory(db, employee, periods, year, month)
    from .mixed_payroll_sources import matching_allocation_proposal
    allocation_proposal = matching_allocation_proposal(mixed_receipts, allocation)
    from .mixed_payroll_draft import prepare_mixed_payroll
    mixed_draft = prepare_mixed_payroll(mixed_receipts)
    return dict(employee=employee, periods=summaries, actual=actual, projected=projected, vacations=vacations,
                timeline=timeline, segment_errors=segment_errors,
                allocation_proposal=allocation_proposal,
                mixed_receipts=mixed_receipts, mixed_draft=mixed_draft,
                allocation=allocation,
                payroll_id=payroll[1].id if payroll else None,
                payroll_gross=payroll[0].gross if payroll else None,
                payroll_status=payroll[1].status if payroll else None)


def confirm_vacation_link(db, *, employee_id, allowed_company_ids, vacation_id, period_id, reason, actor):
    """Persist attribution only when the dates identify exactly one candidate.

    Caller commits and audits. No inferred entitlement or payment is recorded.
    Repeated confirmation is rejected rather than replacing prior evidence.
    """
    employee = db.scalar(select(Employee).where(Employee.id == employee_id,
        Employee.company_id.in_(allowed_company_ids)).with_for_update())
    if employee is None:
        raise ValueError("Funcionario no encontrado.")
    reason = reason.strip()
    if not 12 <= len(reason) <= 500:
        raise ValueError("Documentá el respaldo de la atribución (12 a 500 caracteres).")
    vacation = db.scalar(select(Vacation).where(Vacation.id == vacation_id,
        Vacation.employee_id == employee.id).with_for_update())
    if vacation is None:
        raise ValueError("Movimiento vacacional no encontrado.")
    if vacation.status in {"Anulada", "Rechazada", "Cancelada"}:
        raise ValueError("El movimiento no está operativo.")
    periods = periods_for_employee(db, employee.id)
    if vacation_candidates(periods, vacation) != [period_id]:
        raise ValueError("Las fechas no identifican de forma inequívoca el vínculo seleccionado.")
    if db.scalar(select(EmploymentVacationLink.id).where(
        EmploymentVacationLink.vacation_id == vacation.id)) is not None:
        raise ValueError("El movimiento ya tiene una atribución; no se reemplaza.")
    link = EmploymentVacationLink(employment_period_id=period_id, vacation_id=vacation.id,
        reason=reason, created_by=actor)
    db.add(link)
    db.flush()
    return link


def recognize_seniority(db, *, employee_id, allowed_company_ids, period_id, seniority_from, reason):
    """One explicit determination, never an implicit restart or accumulation.

    A proposal may record a recognition before activation. Its status and the
    original employee dates remain unchanged. Corrections need a distinct
    audited workflow; do not overwrite an existing determination.
    """
    employee = db.scalar(select(Employee).where(Employee.id == employee_id,
        Employee.company_id.in_(allowed_company_ids)).with_for_update().execution_options(populate_existing=True))
    if employee is None:
        raise ValueError("Funcionario no encontrado.")
    reason = reason.strip()
    if not 12 <= len(reason) <= 500:
        raise ValueError("Documentá el fundamento de antigüedad (12 a 500 caracteres).")
    period = db.scalar(select(EmploymentPeriod).where(
        EmploymentPeriod.id == period_id, EmploymentPeriod.employee_id == employee.id
    ).with_for_update().execution_options(populate_existing=True))
    if period is None:
        raise ValueError("Vínculo laboral no encontrado.")
    if period.seniority_from is not None:
        raise ValueError("La antigüedad ya fue determinada; no se sustituye desde esta pantalla.")
    if not isinstance(seniority_from, date) or seniority_from > period.admission_date:
        raise ValueError("La fecha reconocida no puede ser posterior al ingreso del vínculo.")
    if seniority_from.year < 1900 or (employee.birth_date and seniority_from <= employee.birth_date):
        raise ValueError("La fecha de antigüedad no es válida.")
    period.seniority_from = seniority_from
    db.flush()
    return period


def rehire_readiness(db, *, employee, periods, proposed, salaries, vacations, today):
    """Documentary preflight only; never grants permission to activate.

    Existing payroll lines and individual approved receipts can conflict
    with a backdated rehire even when the dates themselves are valid.
    """
    from .models import CalculationRecord
    blockers, warnings = [], []
    if employee.status != "Desvinculado" or employee.company.status == "Archivada":
        blockers.append("El legajo debe permanecer desvinculado en una empresa no archivada.")
    if proposed.employee_id != employee.id or proposed.status != "Preparado" or proposed.admission_date > today:
        blockers.append("La propuesta no corresponde a un reingreso válido.")
    others = [p for p in periods if p.id != proposed.id]
    if not others or any(p.status != "Cerrado" or not p.termination_date or
                         p.termination_date >= proposed.admission_date for p in others):
        blockers.append("Hay vínculos anteriores sin cierre o superpuestos.")
    else:
        previous = max(others, key=lambda p: p.termination_date)
        if (previous.admission_date != employee.admission_date or
                previous.termination_date != employee.termination_date):
            blockers.append("La ficha anterior ya no coincide con el último vínculo cerrado.")
        for p in others:
            exit_record = db.get(EmployeeExit, p.employee_exit_id) if p.employee_exit_id else None
            if (not exit_record or exit_record.employee_id != employee.id or
                    exit_record.company_id != employee.company_id or exit_record.status != "Efectivo" or
                    exit_record.effective_date != p.termination_date or exit_record.reason == "death"):
                blockers.append(f"Vínculo #{p.id}: egreso formal no verificable.")
                continue
            settlement = db.scalar(select(FinalSettlement).where(
                FinalSettlement.employee_exit_id == exit_record.id,
                FinalSettlement.employee_id == employee.id,
                FinalSettlement.company_id == employee.company_id))
            if not settlement or settlement.status != "Pagada":
                warnings.append(f"Vínculo #{p.id}: pago de liquidación no acreditado; conservar su trámite independiente.")
    # Check the entire effective history, not only the proposed month.
    blockers.extend(service_timeline(others,today)["errors"])
    if proposed.seniority_from is None:
        blockers.append("Falta reconocer documentalmente la antigüedad del nuevo vínculo.")
    initial = [s for s in salaries.get(proposed.id, []) if s.effective_from == proposed.admission_date and s.amount > 0]
    if len(initial) != 1:
        blockers.append("Falta un salario inicial positivo y único en el nuevo vínculo.")
    if any(not v["link_valid"] and v["status"] not in {"Anulada", "Rechazada", "Cancelada"} for v in vacations):
        blockers.append("Hay movimientos vacacionales sin atribución válida.")
    first_month = proposed.admission_date.strftime("%Y-%m")
    last_month = today.strftime("%Y-%m")
    payroll_conflicts = list(db.execute(select(Payroll.id, Payroll.period, Payroll.status)
        .join(PayrollLine, PayrollLine.payroll_id == Payroll.id).where(
            Payroll.company_id == employee.company_id, PayrollLine.employee_id == employee.id,
            Payroll.period >= first_month, Payroll.period <= last_month).order_by(Payroll.period)))
    if payroll_conflicts:
        blockers.append("Existen nóminas del funcionario en meses afectados: " +
            ", ".join(f"{r.period} (#{r.id}, {r.status})" for r in payroll_conflicts) + ". No se modificarán automáticamente.")
    receipts = list(db.scalars(select(CalculationRecord).where(
        CalculationRecord.company_id == employee.company_id,
        CalculationRecord.employee_id == employee.id,
        CalculationRecord.reference_period >= first_month,
        CalculationRecord.reference_period <= last_month,
        CalculationRecord.calculation_type.in_(("salary", "suite_salary")))))
    from .same_month_rehire import verified_prior_receipt, prior_same_month
    if prior_same_month(periods,proposed):
        try:
            prior_receipt=verified_prior_receipt(db,employee,periods,proposed)
            if prior_receipt:
                receipts=[r for r in receipts if r.id!=prior_receipt.id]
        except (ValueError,TypeError,ArithmeticError,KeyError) as exc:
            blockers.append("Reingreso en el mismo mes: "+str(exc))
    if receipts:
        blockers.append("Existen cálculos salariales en meses afectados: " +
            ", ".join(f"#{r.id} ({r.reference_period}, {r.status})" for r in receipts) + ". Requieren conciliación.")
    drafts = []
    for authority in ("REOP", "REI"):
        if authority == "REI" and not employee.ips_contributor:
            continue
        key = f"employee:{employee.id}:period:{proposed.id}:entry:{authority.lower()}"
        existing = db.scalar(select(ComplianceEvent).where(
            ComplianceEvent.company_id == employee.company_id, ComplianceEvent.authority == authority,
            ComplianceEvent.source_key == key))
        if existing:
            blockers.append(f"Ya existe una comunicación {authority} para este reingreso; revisar antes de generar otra.")
        drafts.append(dict(authority=authority, date=proposed.admission_date, source_key=key,
            existing_status=existing.status if existing else None))
    return dict(blockers=blockers, warnings=warnings, drafts=drafts,
                documentary_ready=not blockers, activation_enabled=False)
