"""Rectificación no destructiva y navegación de trazabilidad de Salarios."""
from __future__ import annotations

import json

from sqlalchemy import select

from app.models import AuditLog, CalculationRecord
from tests.test_labor_suite import salary, token, web_case


def _save_salary(client, company, employee, *, salary_value="3500000", month="2026-10", **extras):
    csrf = token(client, f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={employee.id}")
    data = salary(
        company_id=str(company.id), employee_id=str(employee.id), csrf_token=csrf,
        month=month, salary=salary_value, days_paid="30",
        days_worked="22", hours_worked="176",
        period_start="2026-10-01", period_end="2026-10-31", **extras,
    )
    response = client.post("/app/liquidaciones/guardar", data=data, follow_redirects=False)
    return response


def _saved(db, employee):
    db.expire_all()
    return list(db.scalars(select(CalculationRecord).where(
        CalculationRecord.employee_id == employee.id,
        CalculationRecord.calculation_type == "suite_salary",
    ).order_by(CalculationRecord.id.asc())))


def test_rectification_creates_linked_draft_without_modifying_approved_original(web_case):
    client, db, _, company, employee, *_ = web_case
    first = _save_salary(client, company, employee)
    assert first.status_code == 303
    original = _saved(db, employee)[0]
    original.status = "Aprobado"
    db.commit()
    old_inputs, old_result, old_amount = original.input_json, original.result_json, original.amount

    trace = client.get(f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={employee.id}")
    assert trace.status_code == 200
    assert "Trazabilidad de cálculos" in trace.text
    assert f'/app/liquidaciones/{original.id}/rectificar' in trace.text

    form = client.get(f"/app/liquidaciones/{original.id}/rectificar")
    assert form.status_code == 200
    assert f'value="{original.id}"' in form.text
    assert "Motivo de la corrección" in form.text
    assert "Nueva versión" in form.text or "nueva versión" in form.text

    reason = "Corregí la base remunerativa según recibo firmado"
    second = _save_salary(
        client, company, employee, salary_value="3600000",
        rectifies_record_id=str(original.id), rectification_reason=reason,
    )
    assert second.status_code == 303, second.text[:400]
    records = _saved(db, employee)
    assert len(records) == 2
    assert records[0].id == original.id
    assert records[0].status == "Aprobado"
    assert records[0].input_json == old_inputs
    assert records[0].result_json == old_result
    assert records[0].amount == old_amount
    correction = records[1]
    assert correction.status == "Borrador"
    assert correction.amount != old_amount
    assert json.loads(correction.input_json)["rectifies_record_id"] == str(original.id)
    assert json.loads(correction.input_json)["rectification_reason"] == reason
    assert any("Rectificación del cálculo #" in msg for msg in json.loads(correction.result_json)["notes"])
    assert db.scalar(select(AuditLog).where(
        AuditLog.action == "rectificar", AuditLog.entity_id == str(correction.id)
    )) is not None

    detail = client.get(f"/app/liquidaciones/{correction.id}")
    assert detail.status_code == 200
    assert f"/app/liquidaciones/{original.id}" in detail.text
    assert "Rectificación del cálculo" in detail.text


def test_rectification_can_change_month_without_mutating_original_until_approval(web_case):
    from bs4 import BeautifulSoup
    from app.salary_data import approved_salary
    from app.unified_labor_history import _superseded_salary_record_ids
    client, db, _, company, employee, *_ = web_case
    assert _save_salary(client, company, employee).status_code == 303
    original = _saved(db, employee)[0]
    original.status = "Aprobado"
    old_amount, old_inputs, old_results = original.amount, original.input_json, original.result_json
    db.commit()
    form = client.get(f"/app/liquidaciones/{original.id}/rectificar")
    assert form.status_code == 200
    field = BeautifulSoup(form.text, "html.parser").select_one('#labor-form [name="month"]')
    assert field["value"] == "2026-10"
    assert not field.has_attr("readonly")
    assert "month.readOnly = true" not in form.text

    csrf = token(client, f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={employee.id}")
    response = client.post("/app/liquidaciones/guardar", data=salary(
        company_id=str(company.id), employee_id=str(employee.id), csrf_token=csrf,
        month="2026-11", salary="3600000", days_paid="30", days_worked="22",
        hours_worked="176", period_start="2026-11-01", period_end="2026-11-30",
        rectifies_record_id=str(original.id),
        rectification_reason="El mes de la liquidación era incorrecto y se corrige con respaldo",
    ), follow_redirects=False)
    assert response.status_code == 303, response.text[:400]
    records = _saved(db, employee)
    assert len(records) == 2
    rectified = records[1]
    assert rectified.reference_period == "2026-11"
    assert rectified.status == "Borrador"
    assert records[0].status == "Aprobado"
    assert json.loads(rectified.input_json)["rectification_original_period"] == "2026-10"
    assert original.id not in _superseded_salary_record_ids(
        db, (company.id,), company.id, employee.id,
    )

    approve = client.post(f"/app/calculations/{rectified.id}/status", data={
        "csrf_token": token(client, f"/app/liquidaciones/{rectified.id}"),
        "status": "Aprobado",
    }, follow_redirects=False)
    assert approve.status_code == 303, approve.text[:400]
    db.expire_all()
    source = db.get(CalculationRecord, original.id)
    assert source.status == "Rectificado"
    assert source.reference_period == "2026-10"
    assert source.amount == old_amount
    assert source.input_json == old_inputs
    assert source.result_json == old_results
    assert db.get(CalculationRecord, rectified.id).status == "Aprobado"
    assert original.id in _superseded_salary_record_ids(
        db, (company.id,), company.id, employee.id,
    )
    assert approved_salary(db, company.id, employee.id, "2026-10") is None
    assert approved_salary(db, company.id, employee.id, "2026-11").id == rectified.id
    assert db.scalar(select(AuditLog).where(
        AuditLog.action == "sustituir_periodo", AuditLog.entity_id == str(original.id)
    )) is not None


def test_rectification_rejects_duplicate_approved_target_month(web_case):
    client, db, _, company, employee, *_ = web_case
    assert _save_salary(client, company, employee).status_code == 303
    original = _saved(db, employee)[0]
    original.status = "Aprobado"
    db.add(CalculationRecord(
        company_id=company.id, employee_id=employee.id,
        calculation_type="suite_salary", reference_period="2026-11",
        status="Aprobado", source="Centro laboral", amount=3500000,
        input_json="{}", result_json="{}",
    ))
    db.commit()
    csrf = token(client, f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={employee.id}")
    response = client.post("/app/liquidaciones/guardar", data=salary(
        company_id=str(company.id), employee_id=str(employee.id), csrf_token=csrf,
        month="2026-11", salary="3600000", days_paid="30", days_worked="22",
        hours_worked="176", period_start="2026-11-01", period_end="2026-11-30",
        rectifies_record_id=str(original.id),
        rectification_reason="El mes de la liquidación era incorrecto y se corrige con respaldo",
    ))
    assert response.status_code == 422
    assert "ya existe una liquidación aprobada" in response.text.lower()
    assert len(_saved(db, employee)) == 2


def test_copy_is_independent_and_approved_put_cannot_overwrite(web_case):
    client, db, _, company, employee, *_ = web_case
    assert _save_salary(client, company, employee).status_code == 303
    first = _saved(db, employee)[0]
    assert _save_salary(
        client, company, employee, salary_value="3600000",
        rectifies_record_id=str(first.id),
        rectification_reason="Datos rectificados con respaldo documental",
    ).status_code == 303
    corrected = _saved(db, employee)[1]
    copied = client.get(f"/app/liquidaciones/{corrected.id}/copiar")
    assert copied.status_code == 200
    assert 'name="rectifies_record_id"' not in copied.text

    first.status = "Aprobado"
    db.commit()
    before = first.input_json
    mutated = client.put(f"/api/calculations/{first.id}", json={
        "kind": "salary", "salary": "10", "month": "2026-10",
    }, headers={"x-csrf-token": token(client, f"/app/liquidaciones/{first.id}")})
    assert mutated.status_code == 409
    db.expire_all()
    assert db.get(CalculationRecord, first.id).input_json == before


def test_rectification_approval_links_back_and_history_has_badges(web_case):
    client, db, _, company, employee, *_ = web_case
    assert _save_salary(client, company, employee).status_code == 303
    first = _saved(db, employee)[0]
    first.status = "Aprobado"
    db.commit()
    assert _save_salary(
        client, company, employee, salary_value="3600000",
        rectifies_record_id=str(first.id),
        rectification_reason="Corrección documentada de salario devengado",
    ).status_code == 303
    second = _saved(db, employee)[1]
    approval = client.post(f"/app/calculations/{second.id}/status", data={
        "csrf_token": token(client, f"/app/liquidaciones/{second.id}"),
        "status": "Aprobado",
    }, follow_redirects=False)
    assert approval.status_code == 303, approval.text[:400]
    db.expire_all()
    assert db.get(CalculationRecord, second.id).status == "Aprobado"
    orig = client.get(f"/app/liquidaciones/{first.id}")
    assert orig.status_code == 200
    assert f"Ver versión aprobada #{second.id}" in orig.text
    history = client.get(f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={employee.id}")
    assert "dl-trace-status" in history.text
    assert f"Rectifica #{first.id}" in history.text


def test_rectification_restores_original_month_from_stale_saved_form_snapshot(web_case):
    """A stale saved month must not make the normal rectify-and-save flow fail 409."""
    from bs4 import BeautifulSoup

    client, db, _, company, employee, *_ = web_case
    assert _save_salary(client, company, employee).status_code == 303
    original = _saved(db, employee)[0]
    original.status = "Aprobado"
    saved_snapshot = json.loads(original.input_json)
    saved_snapshot["month"] = "2026-11"  # Historical saved form drifted from approved record.
    original.input_json = json.dumps(saved_snapshot)
    db.commit()

    response = client.get(f"/app/liquidaciones/{original.id}/rectificar")
    assert response.status_code == 200, response.text[:400]
    soup = BeautifulSoup(response.text, "html.parser")
    form = soup.select_one("#labor-form")
    assert form is not None
    assert form.select_one('[name="kind"]')["value"] == "salary"
    assert form.select_one('[name="month"]')["value"] == "2026-10"
    assert form.select_one('[name="company_id"]')["value"] == str(company.id)
    assert form.select_one('[name="employee_id"]')["value"] == str(employee.id)
    locked = form.select_one("[data-rectification-period]")
    assert locked is not None and locked["data-rectification-period"] == "2026-10"
    assert "month.readOnly = true" not in response.text

    corrected_month = form.select_one('[name="month"]')["value"]
    result = _save_salary(
        client, company, employee, month=corrected_month,
        salary_value="3600000", rectifies_record_id=str(original.id),
        rectification_reason="Corrección salarial verificada con recibo del mes",
    )
    assert result.status_code == 303, result.text[:400]
    revisions = _saved(db, employee)
    assert len(revisions) == 2
    assert revisions[0].reference_period == revisions[1].reference_period == "2026-10"
    assert revisions[0].status == "Aprobado"
    assert revisions[1].status == "Borrador"


def test_salary_api_cannot_reopen_approved_or_rectified_snapshot(web_case):
    client, db, _, company, employee, *_ = web_case
    assert _save_salary(client, company, employee).status_code == 303
    item = _saved(db, employee)[0]
    item.status = "Aprobado"
    db.commit()
    headers = {"x-csrf-token": token(client, f"/app/liquidaciones/{item.id}")}
    for status in ("Borrador", "Revisar"):
        assert client.patch(f"/api/calculations/{item.id}", json={"status": status}, headers=headers).status_code == 409
    db.expire_all()
    assert db.get(CalculationRecord, item.id).status == "Aprobado"
    item.status = "Rectificado"
    db.commit()
    assert client.patch(f"/api/calculations/{item.id}", json={"status": "Aprobado"}, headers=headers).status_code == 409
    assert client.put(f"/api/calculations/{item.id}", json={"kind": "salary"}, headers=headers).status_code == 409
    db.expire_all()
    assert db.get(CalculationRecord, item.id).status == "Rectificado"


def test_salary_api_approval_preserves_cross_period_rectification(web_case):
    client, db, _, company, employee, *_ = web_case
    assert _save_salary(client, company, employee).status_code == 303
    original = _saved(db, employee)[0]
    original.status = "Aprobado"
    old_amount, old_inputs, old_results = original.amount, original.input_json, original.result_json
    db.commit()
    csrf = token(client, f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={employee.id}")
    response = client.post("/app/liquidaciones/guardar", data=salary(
        company_id=str(company.id), employee_id=str(employee.id), csrf_token=csrf,
        month="2026-11", salary="3600000", days_paid="30", days_worked="22",
        hours_worked="176", period_start="2026-11-01", period_end="2026-11-30",
        rectifies_record_id=str(original.id),
        rectification_reason="Rectificación documentada del mes liquidado",
    ), follow_redirects=False)
    assert response.status_code == 303, response.text[:400]
    corrected = _saved(db, employee)[1]
    headers = {"x-csrf-token": token(client, f"/app/liquidaciones/{corrected.id}")}
    assert client.put(f"/api/calculations/{corrected.id}", json={"kind": "salary"}, headers=headers).status_code == 409
    response = client.patch(f"/api/calculations/{corrected.id}", json={"status": "Aprobado"}, headers=headers)
    assert response.status_code == 200, response.text[:400]
    db.expire_all()
    assert db.get(CalculationRecord, corrected.id).status == "Aprobado"
    original = db.get(CalculationRecord, original.id)
    assert original.status == "Rectificado"
    assert (original.amount, original.input_json, original.result_json) == (old_amount, old_inputs, old_results)


def test_salary_approval_returns_to_same_export_review_and_preserves_filters(web_case):
    from urllib.parse import urlsplit, parse_qs
    client, db, _, company, employee, *_ = web_case
    assert _save_salary(client, company, employee).status_code == 303
    item = _saved(db, employee)[0]
    assert item.status == "Borrador"
    original = (item.amount, item.input_json, item.result_json)
    context = (f"/app/compliance/salary-import?company_id={company.id}&period=2026-10"
               "&authority=REOP&source_type=approved&payment_code=3&only_missing=true&missing_patronal=123")
    csrf = token(client, f"/app/liquidaciones/{item.id}")
    route = f"/app/calculations/{item.id}/status"
    approved = client.post(route, data={"csrf_token":csrf,"status":"Aprobado","return_to":context},
                           headers={"Accept":"application/json"},follow_redirects=False)
    assert approved.status_code == 200, approved.text[:300]
    target = urlsplit(approved.json()["redirect"])
    assert target.path == "/app/compliance/salary-import"
    assert target.fragment == "aprobaciones-exportacion"
    params = parse_qs(target.query)
    assert params["company_id"] == [str(company.id)]
    assert params["period"] == ["2026-10"]
    assert params["authority"] == ["REOP"]
    assert params["source_type"] == ["approved"]
    assert params["payment_code"] == ["3"]
    assert params["only_missing"] == ["true"]
    assert params["missing_patronal"] == ["123"]
    assert params["approved_id"] == [str(item.id)]
    db.expire_all()
    assert item.status == "Aprobado"
    assert (item.amount, item.input_json, item.result_json) == original
    fallback = client.post(route, data={"csrf_token":csrf,"status":"Aprobado","return_to":context},
                           follow_redirects=False)
    assert fallback.status_code == 303, fallback.text[:300]
    assert fallback.headers["location"].endswith("#aprobaciones-exportacion")
    for unsafe in ("https://example.com/app/compliance/salary-import", context.replace("2026-10","2026-09")):
        response = client.post(route,data={"csrf_token":csrf,"status":"Aprobado","return_to":unsafe},
                               follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == f"/app/reports/liquidaciones-salarios/{item.id}"
    invalid = client.post(route,data={"csrf_token":csrf,"status":"INVALIDO","return_to":context},
                          headers={"Accept":"application/json"},follow_redirects=False)
    assert invalid.status_code == 400
    assert "Estado inválido" in invalid.json()["detail"]


def test_rectification_scope_rejects_cross_contract_and_submitted_target(monkeypatch):
    from datetime import date
    from types import SimpleNamespace as Row
    import pytest
    from app import salary_data
    from app import employment_period_service as periods
    old=Row(id=1,status="Cerrado",admission_date=date(2025,1,1),termination_date=date(2026,9,30))
    new=Row(id=2,status="Vigente",admission_date=date(2026,10,1),termination_date=None)
    monkeypatch.setattr(periods,"periods_for_employee",lambda db,eid:[old,new])
    monkeypatch.setattr(salary_data,"official_salary_period_submitted",lambda db,cid,month:False)
    origin=Row(employee_id=4,company_id=5,reference_period="2026-08",
        input_json=json.dumps({"employment_period_id":"1"}),
        result_json=json.dumps({"employment_period_id":1}))
    def check(month,pid):
        salary_data.validate_rectification_scope(None,origin,month,
            {"employment_period_id":str(pid)},{"employment_period_id":pid})
    check("2026-09",1)
    check("2026-08",1)  # same-month correction before official submission
    monkeypatch.setattr(salary_data,"official_salary_period_submitted",
        lambda db,cid,month:month=="2026-08")
    with pytest.raises(ValueError,match="original"):
        check("2026-08",1)
    with pytest.raises(ValueError,match="original"):
        check("2026-09",1)
    monkeypatch.setattr(salary_data,"official_salary_period_submitted",lambda db,cid,month:False)
    with pytest.raises(ValueError,match="contratos distintos"):
        check("2026-10",2)
    with pytest.raises(ValueError,match="vínculo efectivo"):
        check("2026-10",1)
    monkeypatch.setattr(salary_data,"official_salary_period_submitted",
        lambda db,cid,month:month=="2026-09")
    with pytest.raises(ValueError,match="destino"):
        check("2026-09",1)
    origin.input_json="{}"
    origin.result_json="{}"
    with pytest.raises(ValueError,match="vínculo original"):
        check("2026-09",1)


def test_salary_form_defaults_to_zero_pieces_and_effective_reop_payment(web_case):
    from bs4 import BeautifulSoup
    client, db, _, company, employee, *_ = web_case
    response = client.get(f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={employee.id}&month=2026-10")
    assert response.status_code == 200
    form = BeautifulSoup(response.text, "html.parser").select_one("#labor-form")
    pieces = form.select_one('[name="pieces_or_tasks"]')
    method = form.select_one('select[name="payment_method"]')
    assert pieces["value"] == "0"
    assert [o["value"] for o in method.select("option")] == ["Efectivo", "Cheque", "Banco", "Giro"]
    assert method.select_one("option[selected]")["value"] == "Efectivo"
    assert _save_salary(client, company, employee, pieces_or_tasks="", payment_method="").status_code == 303
    first = _saved(db, employee)[0]
    inputs = json.loads(first.input_json)
    assert inputs["pieces_or_tasks"] == "0"
    assert inputs["payment_method"] == "Efectivo"
    assert _save_salary(client, company, employee, pieces_or_tasks="7", payment_method="Cheque").status_code == 303
    second = _saved(db, employee)[-1]
    inputs = json.loads(second.input_json)
    assert inputs["pieces_or_tasks"] == "7"
    assert inputs["payment_method"] == "Cheque"
    assert json.loads(second.result_json)["identity"]["payment_method"] == "Cheque"
    assert json.loads(first.input_json)["payment_method"] == "Efectivo"


def test_salary_defaults_do_not_replace_inherited_values():
    from app.calculator_routes import salary_form_defaults
    from app.official_salary_import import reop_payment_code
    data = {"pieces_or_tasks":"12","payment_method":"Transferencia bancaria"}
    assert salary_form_defaults(data) == {"pieces_or_tasks":"12","payment_method":"Transferencia bancaria"}
    assert [reop_payment_code(x) for x in ("Efectivo","Cheque","Banco","Giro")] == ["1","2","3","4"]


def test_salary_approve_and_continue_preserves_company_month_and_clears_worker(web_case):
    from urllib.parse import urlsplit, parse_qs
    from bs4 import BeautifulSoup
    client, db, _, company, employee, *_ = web_case
    assert _save_salary(client, company, employee).status_code == 303
    item = _saved(db, employee)[0]
    original = (item.input_json, item.result_json, item.amount)
    draft = client.get(f"/app/liquidaciones/{item.id}")
    assert draft.status_code == 200
    assert "Aprobar y continuar" in draft.text
    csrf = token(client, f"/app/liquidaciones/{item.id}")
    response = client.post(f"/app/calculations/{item.id}/status",
        data={"csrf_token":csrf,"status":"Aprobado","return_to":"salary-next"},follow_redirects=False)
    assert response.status_code == 303, response.text[:300]
    target = urlsplit(response.headers["location"])
    assert target.path == "/app/liquidaciones"
    assert parse_qs(target.query) == {"tipo":["salary"],"company_id":[str(company.id)],
                                     "month":["2026-10"],"fast":["1"]}
    db.expire_all()
    assert item.status == "Aprobado"
    assert (item.input_json, item.result_json, item.amount) == original
    page = client.get(response.headers["location"])
    assert page.status_code == 200
    soup = BeautifulSoup(page.text,"html.parser")
    assert soup.select_one("#ctx-company option[selected]")["value"] == str(company.id)
    assert not soup.select_one("#ctx-employee option[selected][value]:not([value=''])")
    assert soup.select_one('#labor-form [name="month"]')["value"] == "2026-10"
    receipt = client.get(f"/app/reports/liquidaciones-salarios/{item.id}")
    assert receipt.status_code == 200
    links = BeautifulSoup(receipt.text,"html.parser").select(".salary-slip-actions a")
    next_link = next(a for a in links if "Cargar otro trabajador" in a.get_text())
    assert next_link["href"] == response.headers["location"]
    # The traditional approval keeps its report redirect.
    normal = client.post(f"/app/calculations/{item.id}/status",
        data={"csrf_token":csrf,"status":"Aprobado"},follow_redirects=False)
    assert normal.status_code == 303
    assert normal.headers["location"] == f"/app/reports/liquidaciones-salarios/{item.id}"
