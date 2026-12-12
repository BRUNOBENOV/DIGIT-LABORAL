"""Integración mensual de novedades: evidencia, no deducciones presuntas."""
from datetime import date
import json

from sqlalchemy import select

from app.models import CalculationRecord, LaborOperation, Vacation
from app.salary_novelties import salary_novelties
from tests.test_labor_suite import web_case, salary, token  # noqa: F401


def add_novelty(db, company, employee, subtype, start, end, treatment="review",
                status="Aprobado", quantity=None):
    op = LaborOperation(
        company_id=company.id, employee_id=employee.id,
        operation_type="discipline", title=f"Registro {subtype}",
        effective_date=start, end_date=end, status=status,
        payload_json=json.dumps({
            "subtype": subtype, "pay_treatment": treatment, "quantity": quantity,
            "reason": "Prueba con respaldo", "authorized_by": "RRHH",
        }),
    )
    db.add(op)
    db.commit()
    return op


def test_approved_unpaid_absence_is_proposed_without_inventing_ordinary_hours(web_case):
    client, db, _, company, employee, _ = web_case
    # The shared fixture defaults admission to today's date; these are full-month cases.
    employee.admission_date = date(2024, 1, 1)
    db.commit()
    add_novelty(db, company, employee, "Suspensión", date(2026, 9, 14),
                date(2026, 9, 15), "unpaid")
    proposal = salary_novelties(db, company.id, employee.id, "2026-09")
    assert proposal["unpaid_days"] == 2
    assert proposal["suggested_paid_days"] == 28
    assert proposal["can_apply_paid_days"]
    assert proposal["observed_worked_days"] == 0
    assert proposal["observed_ordinary_hours"] == "0"
    response = client.get("/api/liquidaciones/novedades-salariales",
                          params={"company_id": company.id, "employee_id": employee.id, "period": "2026-09"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["fingerprint"] == proposal["fingerprint"]


def test_leave_reposo_and_vacations_require_review_without_double_counting(web_case):
    _, db, _, company, employee, _ = web_case
    add_novelty(db, company, employee, "Permiso", date(2026, 9, 12),
                date(2026, 9, 12), "review")
    add_novelty(db, company, employee, "Reposo", date(2026, 9, 13),
                date(2026, 9, 14), "ips")
    add_novelty(db, company, employee, "Suspensión", date(2026, 9, 15),
                date(2026, 9, 15), "unpaid")
    db.add(Vacation(employee_id=employee.id, period_year=2026,
                    entitled_days=12, used_days=3, status="Completada",
                    start_date=date(2026, 9, 14), end_date=date(2026, 9, 16)))
    db.commit()
    proposal = salary_novelties(db, company.id, employee.id, "2026-09")
    assert proposal["paid_leave_days"] == 3
    assert proposal["unpaid_days"] == 0  # La fecha conflictiva se excluye del descuento.
    assert not proposal["can_apply_paid_days"]
    assert proposal["requires_review"]
    assert any("a la vez" in note for note in proposal["warnings"])


def test_registered_suspension_or_partial_permission_never_deducts_salary(web_case):
    _, db, _, company, employee, _ = web_case
    add_novelty(db, company, employee, "Suspensión", date(2026, 9, 1),
                date(2026, 9, 2), "unpaid", status="Registrado")
    add_novelty(db, company, employee, "Permiso", date(2026, 9, 4),
                date(2026, 9, 4), "unpaid", quantity=2)
    proposal = salary_novelties(db, company.id, employee.id, "2026-09")
    assert proposal["unpaid_days"] == 0
    assert proposal["suggested_paid_days"] is None
    assert proposal["requires_review"]


def test_stale_novelty_snapshot_rejected_and_valid_monthly_salary_saved(web_case):
    client, db, _, company, employee, _ = web_case
    # The shared fixture defaults admission to today's date; these are full-month cases.
    employee.admission_date = date(2024, 1, 1)
    db.commit()
    op = add_novelty(db, company, employee, "Suspensión",
                     date(2026, 9, 14), date(2026, 9, 15), "unpaid")
    summary = salary_novelties(db, company.id, employee.id, "2026-09")
    data = {
        **salary(month="2026-09", days_paid="28"),
        "csrf_token": token(client), "company_id": str(company.id),
        "employee_id": str(employee.id), "novelties_applied": "on",
        "novelties_fingerprint": summary["fingerprint"],
    }
    changed = dict(data)
    op.status = "Anulado"
    db.commit()
    stale = client.post("/app/liquidaciones/guardar", data=changed, follow_redirects=False)
    assert stale.status_code == 422
    assert not db.scalars(select(CalculationRecord).where(
        CalculationRecord.calculation_type == "suite_salary")).all()
    op.status = "Aprobado"
    db.commit()
    proposal = salary_novelties(db, company.id, employee.id, "2026-09")
    data["novelties_fingerprint"] = proposal["fingerprint"]
    valid = client.post("/app/liquidaciones/guardar", data=data, follow_redirects=False)
    assert valid.status_code == 303, valid.text[:300]
    saved = db.scalar(select(CalculationRecord).where(
        CalculationRecord.calculation_type == "suite_salary"))
    assert json.loads(saved.input_json)["days_paid"] == "28"


def add_advance(db, company, employee, *, amount=150000, period="2026-09", status="Pendiente", day=date(2026, 9, 5)):
    op = LaborOperation(company_id=company.id, employee_id=employee.id,
        operation_type="advance", title="Anticipo de prueba", effective_date=day,
        amount=amount, status=status,
        payload_json=json.dumps({"deduction_period": period, "payment_method": "Efectivo"}))
    db.add(op)
    db.commit()
    return op


def test_advance_proposal_only_matches_explicit_period_and_pending_records(web_case):
    _, db, _, company, employee, _ = web_case
    first = add_advance(db, company, employee)
    add_advance(db, company, employee, amount=300000, period="2026-10")
    proposal = salary_novelties(db, company.id, employee.id, "2026-09")["advance_proposal"]
    assert proposal["can_apply"] and proposal["total"] == 150000
    assert [r["id"] for r in proposal["rows"]] == [first.id]
    add_advance(db, company, employee)
    proposal = salary_novelties(db, company.id, employee.id, "2026-09")["advance_proposal"]
    assert not proposal["can_apply"]
    assert any("duplicados" in w for w in proposal["warnings"])


def test_advance_draft_revalidates_and_does_not_change_original_status(web_case):
    client, db, _, company, employee, _ = web_case
    op = add_advance(db, company, employee)
    proposal = salary_novelties(db, company.id, employee.id, "2026-09")["advance_proposal"]
    data = salary(month="2026-09", advances="150000", discount_reason="Entrega de anticipo confirmada",
        company_id=str(company.id), employee_id=str(employee.id), csrf_token=token(client),
        advances_confirmed="on", advances_fingerprint=proposal["fingerprint"])
    saved = client.post("/app/liquidaciones/guardar", data=data, follow_redirects=False)
    assert saved.status_code == 303, saved.text[:400]
    record = db.scalar(select(CalculationRecord).where(CalculationRecord.calculation_type == "suite_salary"))
    assert json.loads(record.result_json)["advance_provenance"]["total"] == 150000
    assert op.status == "Pendiente"
    op.amount = 200000
    db.commit()
    approved = client.post(f"/app/calculations/{record.id}/status", data={
        "csrf_token": token(client, f"/app/liquidaciones/{record.id}"), "status": "Aprobado"
    }, follow_redirects=False)
    assert approved.status_code == 409
    db.expire_all()
    assert db.get(CalculationRecord, record.id).status == "Borrador"


def test_advance_already_discounted_is_not_reapplied(web_case):
    _, db, _, company, employee, _ = web_case
    add_advance(db, company, employee, status="Descontado")
    p = salary_novelties(db, company.id, employee.id, "2026-09")["advance_proposal"]
    assert p["total"] == 0 and not p["can_apply"]


def test_attendance_with_conflicting_absence_cannot_be_applied(web_case):
    _, db, _, company, employee, _ = web_case
    day = date(2026, 9, 14)
    add_novelty(db, company, employee, "Suspensión", day, day, "unpaid")
    db.add(LaborOperation(company_id=company.id, employee_id=employee.id,
        operation_type="hours", title="Marcación de prueba", effective_date=day, status="Aprobado",
        payload_json=json.dumps({"regular_hours": 8})))
    db.commit()
    p = salary_novelties(db, company.id, employee.id, "2026-09")
    assert not p["can_apply_attendance"] and not p["can_apply_paid_days"]
    assert p["requires_review"]


def test_partial_employment_does_not_propose_full_month_salary(web_case):
    _, db, _, company, employee, _ = web_case
    employee.admission_date = date(2026, 9, 10)
    db.commit()
    add_novelty(db, company, employee, "Suspensión", date(2026, 9, 14), date(2026, 9, 15), "unpaid")
    p = salary_novelties(db, company.id, employee.id, "2026-09")
    assert p["unpaid_days"] == 2 and not p["can_apply_paid_days"]
    assert p["requires_review"]


def test_approved_absence_and_delivered_advance_are_automatic_without_flags(web_case,monkeypatch):
    client,db,_,company,employee,_=web_case
    monkeypatch.setattr("app.salary_month_defaults.current_date",lambda:date(2026,12,12))
    employee.admission_date=date(2024,1,1)
    db.commit()
    add_novelty(db,company,employee,"Suspensión",date(2026,9,14),date(2026,9,15),"unpaid")
    op=add_advance(db,company,employee,status="Entregado")
    data=salary(month="2026-09",days_paid="30",advances="0",
        company_id=str(company.id),employee_id=str(employee.id),csrf_token=token(client))
    saved=client.post("/app/liquidaciones/guardar",data=data,follow_redirects=False)
    assert saved.status_code==303,saved.text[:500]
    record=db.scalar(select(CalculationRecord).where(CalculationRecord.calculation_type=="suite_salary"))
    inputs=json.loads(record.input_json)
    assert inputs["days_paid"]=="28"
    assert inputs["advances"]=="150000" and inputs["advances_auto"]=="on"
    result=json.loads(record.result_json)
    assert result["advance_provenance"]["total"]==150000
    assert op.status=="Entregado"


def test_pending_or_future_advance_is_not_automatically_deducted(web_case,monkeypatch):
    _,db,_,company,employee,_=web_case
    monkeypatch.setattr("app.salary_month_defaults.current_date",lambda:date(2026,9,5))
    add_advance(db,company,employee,status="Pendiente")
    assert not salary_novelties(db,company.id,employee.id,"2026-09")["advance_proposal"]["can_auto_apply"]
    op=add_advance(db,company,employee,status="Entregado",day=date(2026,10,1),period="2026-10")
    assert not salary_novelties(db,company.id,employee.id,"2026-10")["advance_proposal"]["can_auto_apply"]
    monkeypatch.setattr("app.salary_month_defaults.current_date",lambda:date(2026,10,2))
    assert salary_novelties(db,company.id,employee.id,"2026-10")["advance_proposal"]["can_auto_apply"]


def test_dedicated_reposo_workspace_detects_month_and_blocks_duplicate(web_case):
    client, db, _, company, employee, _ = web_case
    employee.admission_date = date(2024, 1, 1)
    db.commit()
    url = f"/app/calculation-operations?tipo=reposo&company_id={company.id}&employee_id={employee.id}"
    page = client.get(url)
    assert page.status_code == 200
    assert 'name="rei_status"' in page.text
    values = dict(csrf_token=token(client,url), operation_type="reposo",
        company_id=company.id, employee_id=employee.id, title="Reposo de prueba",
        effective_date="2026-11-10", end_date="2026-11-29",
        rei_status="PROCESADO BCP", rei_checked_on="2026-11-29",
        pay_treatment="ips")
    response = client.post("/app/calculation-operations", data=values, follow_redirects=False)
    assert response.status_code == 303, response.text
    assert client.post("/app/calculation-operations", data=values, follow_redirects=False).status_code == 409
    op = db.scalar(select(LaborOperation).where(LaborOperation.operation_type=="reposo"))
    assert json.loads(op.payload_json)["days"] == 20
    novelties = salary_novelties(db,company.id,employee.id,"2026-11")
    assert any(r["type"]=="Reposo" and r["days"]==20 and "PROCESADO BCP" in r["detail"]
               for r in novelties["events"])
    assert novelties["requires_review"]
    assert novelties["suggested_paid_days"] is None
    assert salary_novelties(db,company.id,employee.id,"2026-12")["events"] == []


def test_reposo_split_auto_proration_across_months(web_case):
    from app.labor_operation_service import validate_labor_operation
    _, db, _, company, employee, _ = web_case
    employee.admission_date = date(2024,1,1)
    values = validate_labor_operation(dict(operation_type="reposo", title="Reposo de prueba",
        effective_date="2026-02-26", end_date="2026-03-04", status="Aprobado",
        pay_treatment="split", reposo_unpaid_start="2026-02-27",
        reposo_unpaid_end="2026-03-04", reason="Constancia revisada"))
    db.add(LaborOperation(company_id=company.id, employee_id=employee.id,
        **{k:v for k,v in values.items() if k!="payload"}))
    db.commit()
    feb = salary_novelties(db,company.id,employee.id,"2026-02")
    march = salary_novelties(db,company.id,employee.id,"2026-03")
    assert feb["unpaid_days"] == 2
    assert feb["suggested_paid_days"] == 28
    assert march["unpaid_days"] == 4
    assert not feb.get("reposo_requires_review")
    assert march["suggested_paid_days"] is None
    assert march["reposo_requires_review"]


def test_two_separate_reposos_accumulate_only_days_in_each_salary_month(web_case):
    from app.labor_operation_service import validate_labor_operation
    _, db, _, company, worker, _ = web_case
    worker.admission_date = date(2024, 1, 1)
    for start, end in (("2026-10-28", "2026-11-06"), ("2026-11-10", "2026-11-29")):
        values = validate_labor_operation(dict(operation_type="reposo",
            title="Reposo de prueba", effective_date=start, end_date=end,
            status="Aprobado", pay_treatment="unpaid",
            reason="Tratamiento patronal verificado para esta prueba sintética"))
        db.add(LaborOperation(company_id=company.id, employee_id=worker.id,
            **{k:v for k,v in values.items() if k!="payload"}))
    db.commit()
    oct = salary_novelties(db, company.id, worker.id, "2026-10")
    nov = salary_novelties(db, company.id, worker.id, "2026-11")
    dec = salary_novelties(db, company.id, worker.id, "2026-12")
    assert oct["unpaid_days"] == 4
    assert oct["reposo_requires_review"]  # Existing 31-day safeguard.
    assert nov["unpaid_days"] == 26
    assert nov["suggested_paid_days"] == 4
    assert sorted(r["days"] for r in nov["events"] if r["type"] == "Reposo") == [6,20]
    assert not nov.get("reposo_requires_review")
    assert dec["unpaid_days"] == 0
    assert not dec.get("reposo_present")
