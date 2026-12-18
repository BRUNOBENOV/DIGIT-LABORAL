from __future__ import annotations

import importlib.util
import io
import re
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from pypdf import PdfReader

from app.labor_calculator import CalculationError, calculate, notice_days, vacation_days, anniversary
from app.labor_rules import (aguinaldo_amount, vacation_amount, notice_amount, completed_years, months_of_service, vacation_entitlement_days, preaviso_days)
from app.liquidation_export import build_liquidation_pdf, build_liquidation_csv


def salary(**changes):
    data = dict(kind="salary", salary="3500000", days_paid="30", days_worked="22",
                month="2026-09", issued_date="2026-09-09", apply_ips="on",
                ips_rate="9", employer_rate="16.5", two_copies="on",
                employer="Empresa de ejemplo", ruc="80000000-0",
                employee="Trabajador de ejemplo", ci="1000000")
    return dict(data, **changes)


def settlement(**changes):
    return dict(kind="settlement", salary="3000000", days_paid="0",
        start_date="2024-01-01", end_date="2026-07-01", issued_date="2026-09-09",
        reason="dismissal", indefinite="on", trial_completed="on",
        average_salary="3000000", annual_remuneration="18000000", **changes)


@pytest.mark.parametrize("end,expected", [
    (date(2021,1,1),30), (date(2021,1,2),45), (date(2025,1,1),45),
    (date(2025,1,2),60), (date(2030,1,1),60), (date(2030,1,2),90)])
def test_notice_exact_anniversaries(end, expected):
    assert notice_days(date(2020,1,1),end) == expected


@pytest.mark.parametrize("end,expected", [
    (date(2020,12,31),0), (date(2021,1,1),12), (date(2025,1,1),12),
    (date(2025,1,2),18), (date(2030,1,1),18), (date(2030,1,2),30)])
def test_vacation_exact_anniversaries(end, expected):
    assert vacation_days(date(2020,1,1),end) == expected


def test_calendar_leap_day():
    assert anniversary(date(2020,2,29),1) == date(2021,2,28)
    assert notice_days(date(2020,2,29),date(2021,3,1)) == 45

def test_labor_tenure_counts_leap_day_anniversaries_consistently():
    admitted = date(2024, 2, 29)
    assert completed_years(admitted, date(2025, 2, 27)) == 0
    assert completed_years(admitted, date(2025, 2, 28)) == 1
    assert completed_years(admitted, date(2026, 2, 27)) == 1
    assert completed_years(admitted, date(2026, 2, 28)) == 2
    assert months_of_service(admitted, date(2025, 2, 28)) == 12
    assert months_of_service(admitted, date(2026, 2, 28)) == 24


def test_leap_day_worker_gets_correct_first_year_vacation_and_notice_boundary():
    admitted = date(2024, 2, 29)
    first_anniversary = vacation_entitlement_days(admitted, date(2025, 2, 28))
    assert first_anniversary.value == 12
    assert "1 año(s)" in first_anniversary.note
    assert preaviso_days(admitted, date(2025, 2, 28)).value == 30
    assert preaviso_days(admitted, date(2025, 3, 1)).value == 45


def test_salary_and_employer_cost_are_separate():
    r = calculate(salary())
    assert (r["gross"],r["discounts"],r["net"]) == (3500000,315000,3185000)
    assert (r["employer_contribution"],r["employer_cost"]) == (577500,4077500)

def test_salary_adds_overtime_commissions_bonuses_to_gross_and_ips_base():
    result = calculate(salary(
        overtime="100000",
        commissions="200000",
        bonuses="150000",
        other_income="50000",
    ))
    assert result["gross"] == 4_000_000
    assert result["discounts"] == 360_000
    assert result["net"] == 3_640_000
    assert result["employer_contribution"] == 660_000
    assert {"label": "Base IPS", "value": "Gs. 4.000.000"} in result["facts"]


@pytest.mark.parametrize("reported,difference", [("3185000",0),("3000000",185000),("3500000",-315000),("0",3185000)])
def test_receipt_review_preserves_salary_and_reports_signed_difference(reported, difference):
    result = calculate(salary(reported_net=reported))
    assert result["net"] == 3185000
    assert result["receipt_review"] == dict(reported=int(reported), difference=difference)
    pdf_text = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(build_liquidation_pdf(result))).pages)
    assert "Neto informado en el recibo" in pdf_text
    assert "no acredita un pago" in pdf_text
    assert "Diferencia (calculado menos informado)" in build_liquidation_csv(result).decode("utf-8-sig")


def test_receipt_review_is_optional_and_rejects_invalid_amounts():
    assert "receipt_review" not in calculate(salary())
    for invalid in ("-1", "NaN", "10.5", "1.000.000"):
        with pytest.raises(CalculationError) as error:
            calculate(salary(reported_net=invalid))
        assert error.value.field == "reported_net"


def comparison_form(csrf, a=None, b=None):
    a = salary() if a is None else a
    b = salary(salary="4000000") if b is None else b
    return dict(csrf_token=csrf, kind=a["kind"], label_a="Base", label_b="Alternativa",
                **{"a_"+k:v for k,v in a.items() if k != "kind"},
                **{"b_"+k:v for k,v in b.items() if k != "kind"})


def test_comparison_calculates_two_independent_scenarios_and_exports(web_case):
    client, *_ = web_case
    csrf = token(client, "/herramientas/comparar?tipo=salary")
    data = comparison_form(csrf)
    response = client.post("/herramientas/comparar", data=data)
    assert response.status_code == 200
    for expected in ("3.185.000", "3.640.000", "455.000", "582.500", "Datos que cambian"):
        assert expected in response.text
    ids = re.findall(r'\bid="([^"]+)"', response.text)
    assert len(ids) == len(set(ids)), "Comparison forms and results require unique ids"
    for side, net in (("a","3.185.000"),("b","3.640.000")):
        exported = client.post(f"/herramientas/comparar/exportar/{side}/pdf", data=data)
        assert exported.status_code == 200
        assert f"escenario-{side}-" in exported.headers["content-disposition"]
        assert net in "".join(p.extract_text() for p in PdfReader(io.BytesIO(exported.content)).pages)
        assert exported.headers["cache-control"] == "no-store"
    csv = client.post("/herramientas/comparar/exportar/b/csv", data=data)
    assert "Neto a percibir;3640000" in csv.content.decode("utf-8-sig")
    assert client.post("/herramientas/comparar/exportar/c/pdf", data=data).status_code == 404


def test_comparison_validation_csrf_partial_results_and_escaping(web_case):
    client, *_ = web_case
    data = comparison_form(token(client), salary(salary="-1"), salary(salary=""))
    invalid = client.post("/herramientas/comparar",data=data)
    assert invalid.status_code == 422
    assert "Escenario A:" in invalid.text and "Escenario B:" in invalid.text
    assert 'id="labor-result"' not in invalid.text
    assert client.post("/herramientas/comparar/exportar/a/pdf",data=data).status_code == 422
    data.pop("csrf_token")
    assert client.post("/herramientas/comparar",data=data).status_code == 403
    data = comparison_form(token(client), settlement(protected="on"), settlement())
    data["label_a"] = '<script>alert("x")</script>'
    partial = client.post("/herramientas/comparar", data=data)
    assert partial.status_code == 200
    assert "Hay un escenario parcial" in partial.text
    assert '<script>alert("x")</script>' not in partial.text
    assert '&lt;script&gt;' in partial.text
    huge = comparison_form(token(client))
    huge["a_notes"] = "x" * 65000
    assert client.post("/herramientas/comparar", data=huge).status_code == 413


@pytest.mark.parametrize("profile", ["empresa","contador","abogado","empleado"])
def test_each_profile_has_actionable_guide_and_safe_examples(web_case, profile):
    from app.models import CalculationRecord
    client, db, *_ = web_case
    response = client.get("/empezar",params={"perfil":profile})
    assert response.status_code == 200
    assert 'aria-current="page"' in response.text
    assert "DATOS FICTICIOS" in response.text
    assert "registro(s) disponible(s)" not in response.text
    before = db.query(CalculationRecord).count()
    demo = client.get("/herramientas?tipo=salary&ejemplo=true")
    assert 'value="3500000"' in demo.text and "Estás usando datos ficticios" in demo.text
    assert 'id="labor-result"' not in demo.text
    assert db.query(CalculationRecord).count() == before
    assert client.get("/empezar?perfil=no-existe").status_code == 404


def test_comparison_demo_is_executable_and_does_not_persist(web_case):
    from html.parser import HTMLParser
    from app.models import CalculationRecord
    client, db, *_ = web_case
    response = client.get("/herramientas/comparar?tipo=settlement&ejemplo=true")
    class FormValues(HTMLParser):
        def __init__(self):
            super().__init__()
            self.data, self.active, self.select, self.textarea = {}, False, None, None
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "form":
                self.active = attrs.get("id") == "labor-form"
            if not self.active:
                return
            if tag == "input" and attrs.get("name"):
                if attrs.get("type") != "checkbox" or "checked" in attrs:
                    self.data[attrs["name"]] = attrs.get("value", "")
            elif tag == "select":
                self.select = attrs["name"]
            elif tag == "option" and self.select:
                if self.select not in self.data or "selected" in attrs:
                    self.data[self.select] = attrs.get("value", "")
            elif tag == "textarea":
                self.textarea = attrs["name"]
                self.data[self.textarea] = ""
        def handle_data(self, text):
            if self.active and self.textarea:
                self.data[self.textarea] += text
        def handle_endtag(self, tag):
            if tag == "form": self.active = False
            elif tag == "select": self.select = None
            elif tag == "textarea": self.textarea = None
    form = FormValues()
    form.feed(response.text)
    data = form.data
    result = client.post("/herramientas/comparar", data=data)
    assert result.status_code == 200, result.text[:500]
    assert "9.000.000" in result.text and "1.500.000" in result.text and "-7.500.000" in result.text
    assert db.query(CalculationRecord).count() == 0


def test_company_scope_fails_closed_without_valid_assignment(web_case):
    from app import main as core
    client, db, box, company, employee, other = web_case
    box["user"].role = "empresa"
    for assignment in (None, other.company_id):
        box["user"].company_id = assignment
        assert core.company_ids_for_user(db, box["user"]) == []
        assert client.get(f"/app/employees/{employee.id}").status_code == 404
    box["user"].company_id = company.id
    assert core.company_ids_for_user(db, box["user"]) == [company.id]
    guide = client.get("/app/guia")
    assert guide.status_code == 200
    assert "1 registro(s) disponible(s)" in guide.text and "0 registro(s) disponible(s)" in guide.text
    assert "empresa vinculada" in guide.text and "Nóminas</h2>" not in guide.text


def test_family_and_reimbursements_do_not_increase_default_ips_base():
    r = calculate(salary(family="200000",reimbursements="100000"))
    assert r["discounts"] == 315000
    assert r["net"] == 3485000

def test_salary_overtime_types_use_distinct_legal_factors_and_enter_ips_base():
    result = calculate(salary(
        salary="2400000", night_premium_hours="2", day_extra_hours="3",
        night_extra_hours="1", holiday_hours="1"
    ))
    earnings = {item["label"]: item["amount"] for item in result["earnings"]}
    assert earnings["Recargo nocturno ordinario (30 % adicional)"] == 6_000
    assert earnings["Horas extraordinarias diurnas (mínimo 50 %)"] == 45_000
    assert earnings["Horas extraordinarias nocturnas (100 %)"] == 29_714
    assert earnings["Recargo por trabajo en feriado (100 % adicional)"] == 10_000
    assert result["gross"] == 2_490_714
    assert result["discounts"] == 224_164
    assert result["net"] == 2_266_550
    assert {"label": "Base IPS", "value": "Gs. 2.490.714"} in result["facts"]
    assert any("horas feriadas junto con otras categorías horarias" in warning for warning in result["warnings"])


def test_salary_overtime_custom_day_and_night_hourly_bases():
    result = calculate(salary(
        salary="2400000", day_extra_hours="1", night_extra_hours="2",
        overtime_day_hourly_base="12000", overtime_night_hourly_base="15000", apply_ips=""
    ))
    earnings = {item["label"]: item["amount"] for item in result["earnings"]}
    assert earnings["Horas extraordinarias diurnas (mínimo 50 %)"] == 18_000
    assert earnings["Horas extraordinarias nocturnas (100 %)"] == 60_000
    assert result["gross"] == 2_478_000
    assert {"label": "Base horaria diurna aplicada", "value": "Gs. 12000.0000"} in result["facts"]
    assert {"label": "Base horaria nocturna aplicada", "value": "Gs. 15000.0000"} in result["facts"]


def test_salary_night_premium_is_not_added_twice_when_night_minimum_scale_is_selected():
    with pytest.raises(CalculationError) as error:
        calculate(salary(minimum_wage_category="general_night", night_premium_hours="1"))
    assert error.value.field == "night_premium_hours"


def test_salary_special_scale_requires_explicit_hourly_bases():
    with pytest.raises(CalculationError) as error:
        calculate(salary(minimum_wage_category="special", day_extra_hours="1"))
    assert error.value.field == "overtime_day_hourly_base"
    result = calculate(salary(
        minimum_wage_category="special", day_extra_hours="1",
        overtime_day_hourly_base="15000", apply_ips=""
    ))
    assert result["gross"] == 3_522_500


def test_salary_overtime_manual_compatibility_fallback_cannot_be_combined_with_hour_quantities():
    manual = calculate(salary(overtime="25000", apply_ips=""))
    assert next(item["amount"] for item in manual["earnings"] if item["label"] == "Horas extras (importe manual)") == 25_000
    assert any("importe manual de horas extras" in warning for warning in manual["warnings"])

    with pytest.raises(CalculationError) as error:
        calculate(salary(overtime="25000", day_extra_hours="1"))
    assert error.value.field == "overtime"


@pytest.mark.parametrize("invalid", ["-1", "1.0000001", "abc", "745"])
def test_salary_overtime_hours_reject_invalid_quantities(invalid):
    with pytest.raises(CalculationError):
        calculate(salary(day_extra_hours=invalid))


def test_salary_minimum_wage_control_uses_the_scale_effective_in_the_selected_month():
    current = calculate(salary(salary="3000000", month="2026-09", minimum_wage_category="general_day"))
    assert {"label": "Mínimo legal mensual de referencia", "value": "Gs. 3.044.000"} in current["facts"]
    assert any("está por debajo del mínimo de referencia" in warning for warning in current["warnings"])
    assert {"label": "Diferencia de la base frente al mínimo", "value": "Gs. 44.000"} in current["facts"]

    previous = calculate(salary(salary="2800000", month="2026-06", minimum_wage_category="general_day"))
    assert {"label": "Mínimo legal mensual de referencia", "value": "Gs. 2.899.048"} in previous["facts"]
    assert any("está por debajo del mínimo de referencia" in warning for warning in previous["warnings"])


def test_salary_special_minimum_requires_manual_period_specific_amount():
    missing = calculate(salary(minimum_wage_category="special", minimum_wage_manual="0"))
    assert any("requiere un mínimo especial" in warning for warning in missing["warnings"])

    checked = calculate(salary(minimum_wage_category="special", minimum_wage_manual="4000000"))
    assert {"label": "Mínimo legal mensual de referencia", "value": "Gs. 4.000.000"} in checked["facts"]
    assert any("está por debajo del mínimo de referencia" in warning for warning in checked["warnings"])


def test_salary_family_allowance_is_calculated_per_child_and_excluded_from_ips_base():
    result = calculate(salary(family_children="2", family_right_verified="on"))
    assert result["gross"] == 3_804_400
    assert result["discounts"] == 315_000
    assert result["net"] == 3_489_400
    assert result["employer_contribution"] == 577_500
    assert {"label": "Base IPS", "value": "Gs. 3.500.000"} in result["facts"]
    assert {"label": "Asignación familiar por hijo", "value": "Gs. 152.200"} in result["facts"]


def test_salary_family_allowance_requires_documented_right_and_200_percent_threshold():
    unverified = calculate(salary(family_children="1"))
    assert unverified["gross"] == 3_500_000
    assert any("No se agregó la asignación automática" in warning for warning in unverified["warnings"])

    over_limit = calculate(salary(salary="6500000", family_children="1", family_right_verified="on"))
    assert over_limit["gross"] == 6_500_000
    assert any("supera el límite de dos salarios mínimos" in warning for warning in over_limit["warnings"])

    bonus_crosses_limit = calculate(salary(
        salary="6000000", bonuses="100000", family_children="1", family_right_verified="on"
    ))
    assert bonus_crosses_limit["gross"] == 6_100_000
    assert any("supera el límite de dos salarios mínimos" in warning for warning in bonus_crosses_limit["warnings"])

    conflict = salary(family_children="1", family_right_verified="on", family="100000")
    with pytest.raises(CalculationError) as error:
        calculate(conflict)
    assert error.value.field == "family"


def test_rounding_half_up_per_item():
    r = calculate(salary(salary="305",days_paid="15",apply_ips=""))
    assert r["gross"] == 153
    assert calculate(dict(kind="aguinaldo",issued_date="2026-09-09",year="2026",annual_remuneration="6"))["net"] == 1


@pytest.mark.parametrize("invalid", ["-1", "NaN", "Infinity", "abc", "1.01", "1e100"])
def test_invalid_money_rejected(invalid):
    with pytest.raises(CalculationError):
        calculate(salary(salary=invalid))


def test_negative_net_is_rejected():
    with pytest.raises(CalculationError):
        calculate(salary(other_discount="4000000",discount_reason="Ejemplo"))


def test_zero_ips_base_is_preserved_and_requires_reason():
    assert calculate(salary(ips_base="0",ips_reason="Base cero revisada en ejemplo"))["discounts"] == 0
    with pytest.raises(CalculationError):
        calculate(salary(ips_base="0"))


def test_base_can_exceed_gross_when_reviewed():
    r=calculate(salary(ips_base="4000000",ips_reason="Base mínima aplicable revisada"))
    assert r["discounts"] == 360000


def test_six_month_fraction_is_strict():
    r = calculate(settlement())
    assert next(x["amount"] for x in r["earnings"] if "Indemnización" in x["label"]) == 3000000
    data=settlement()
    data["end_date"]="2026-07-02"
    r=calculate(data)
    assert next(x["amount"] for x in r["earnings"] if "Indemnización" in x["label"]) == 4500000


def test_stability_partial_and_no_automatic_double_severance():
    data=settlement()
    data["start_date"]="2010-01-01"
    r=calculate(data)
    assert r["partial"]
    assert not any("Indemnización" in row["label"] or "Preaviso" in row["label"] for row in r["earnings"])


def test_resignation_does_not_auto_deduct_notice():
    data=settlement()
    data["reason"]="resignation"
    r=calculate(data)
    assert not r["deductions"]
    assert r["net"] == 1500000


def test_settlement_ips_requires_reviewed_base_and_note():
    data=settlement(apply_ips="on")
    with pytest.raises(CalculationError):
        calculate(data)
    data.update(ips_base="0",ips_reason="Composición del egreso revisada")
    assert calculate(data)["net"] > 0


def test_protected_entitlements_not_used_for_generic_debts():
    with pytest.raises(CalculationError):
        calculate(settlement(other_discount="100",discount_reason="Deuda"))


def test_annual_base_includes_current_remuneration_and_prior_payment_bound():
    data=settlement()
    data.update(days_paid="30",annual_remuneration="100")
    with pytest.raises(CalculationError):
        calculate(data)
    with pytest.raises(CalculationError):
        calculate(dict(kind="aguinaldo",issued_date="2026-09-09",year="2026",annual_remuneration="1200",aguinaldo_paid="101"))


def test_vacation_uses_higher_minimum():
    r=calculate(dict(kind="vacation",salary="2000000",legal_minimum="3000000",
                     vacation_quantity="12",issued_date="2026-09-09"))
    assert r["net"] == 1200000


def test_night_overtime_uses_ordinary_night_hour():
    r=calculate(dict(kind="hours",hour_type="night_extra",hourly_base="15000",
                     hours="2",issued_date="2026-09-09"))
    assert r["net"] == 60000


def test_pdf_and_csv_preserve_totals_and_copies():
    result=calculate(salary())
    payload=build_liquidation_pdf(result)
    reader=PdfReader(io.BytesIO(payload))
    text="\n".join(p.extract_text() for p in reader.pages)
    assert "ORIGINAL / EMPLEADOR" in text and "DUPLICADO / TRABAJADOR" in text
    assert text.count("3.185.000") == 2
    assert all(abs(float(p.mediabox.width)-595.28)<1 for p in reader.pages)
    csv=build_liquidation_csv(result).decode("utf-8-sig")
    assert "Neto a percibir;3185000" in csv
    assert "Costo empleador;4077500" in csv


def test_pdf_long_settlement_and_csv_formula_injection():
    data=settlement()
    data.update(two_copies="on",notes="Revisión documentada. "*25,employee="=SUM(A1:A5)",
                employer="<Sociedad & Asociados>",pending_days="12",double_days="6",
                vacation_double_confirmed="on",vacation_double_evidence="Despido posterior al plazo de goce; período y respaldo verificados.")
    result=calculate(data)
    pages=PdfReader(io.BytesIO(build_liquidation_pdf(result))).pages
    assert len(pages) >= 2
    assert "'=SUM(A1:A5)" in build_liquidation_csv(result).decode("utf-8-sig")


@pytest.fixture
def web_case(tmp_path,monkeypatch):
    """Isolated route integration: never read or migrate a production database."""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.runtime import app
    from app import main as core
    from app.database import Base
    from app.models import Studio,Company,Employee,User
    engine=create_engine(f"sqlite:///{tmp_path / 'routes.db'}",connect_args={"check_same_thread":False})
    Base.metadata.create_all(engine)
    Session=sessionmaker(bind=engine,expire_on_commit=False)
    db=Session()
    studio=Studio(name="Estudio sintético")
    outsider=Studio(name="Otro estudio sintético")
    db.add_all([studio,outsider]);db.flush()
    company=Company(studio_id=studio.id,legal_name="Empresa sintética",ruc="80000001-0")
    foreign=Company(studio_id=outsider.id,legal_name="Empresa ajena",ruc="80000002-0")
    db.add_all([company,foreign]);db.flush()
    employee=Employee(company_id=company.id,full_name="Persona sintética",document_number="1000001",base_salary=3500000)
    other=Employee(company_id=foreign.id,full_name="Persona ajena",document_number="1000002",base_salary=3500000)
    user=User(studio_id=studio.id,full_name="Contador sintético",email="synthetic@example.invalid",
              password_hash="unused",role="contador")
    db.add_all([employee,other,user]);db.commit()
    box={"user":user}
    def session():
        with Session() as session:
            yield session
    def auth():
        return box["user"]
    previous=dict(app.dependency_overrides)
    app.dependency_overrides[core.get_db]=session
    app.dependency_overrides[core.require_user]=auth
    monkeypatch.setattr(core,"settings",replace(core.settings,csrf_enabled=True))
    client=TestClient(app)
    yield client,db,box,company,employee,other
    client.close()
    app.dependency_overrides.clear()
    app.dependency_overrides.update(previous)
    db.close();engine.dispose()


def token(client,path="/herramientas"):
    page=client.get(path)
    assert page.status_code == 200, page.text
    return re.search(r'name="csrf_token" value="([^"]+)"',page.text).group(1)


def test_public_flow_csrf_validation_xss_and_download(web_case):
    client,*_=web_case
    csrf=token(client)
    assert client.post("/herramientas/calcular",data=salary()).status_code == 403
    data=salary(employee="<script>alert(1)</script>",csrf_token=csrf)
    response=client.post("/herramientas/calcular",data=data)
    assert response.status_code == 200, response.text
    assert "3.185.000" in response.text and "&lt;script&gt;" in response.text
    assert "<script>alert(1)</script>" not in response.text
    pdf=client.post("/herramientas/exportar/pdf",data=data)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert pdf.headers["cache-control"] == "no-store"
    data["salary"]="-1"
    invalid=client.post("/herramientas/calcular",data=data)
    assert invalid.status_code == 422 and "Revisá los datos" in invalid.text


def test_salary_calculation_and_pdf_flag_midmonth_salary_change(web_case):
    client, db, _, company, employee, _ = web_case
    from app.models import SalaryHistory

    employee.admission_date = date(2020, 1, 1)
    db.add_all([
        SalaryHistory(
            employee_id=employee.id, previous_salary=0, new_salary=3_500_000,
            effective_from=date(2020, 1, 1), reason="Alta salarial",
        ),
        SalaryHistory(
            employee_id=employee.id, previous_salary=3_500_000, new_salary=4_000_000,
            effective_from=date(2026, 9, 15), reason="Aumento",
        ),
    ])
    db.commit()
    csrf = token(client, f"/app/liquidaciones?tipo=salary&company_id={company.id}&employee_id={employee.id}")
    data = salary(
        company_id=str(company.id), employee_id=str(employee.id), csrf_token=csrf,
        month="2026-09", salary="3500000",
    )
    response = client.post("/app/liquidaciones/calcular", data=data)
    assert response.status_code == 200, response.text
    assert "cambio salarial con vigencia 15/09/2026" in response.text

    pdf = client.post("/app/liquidaciones/exportar/pdf", data=data)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    pdf_text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf.content)).pages)
    assert "cambio salarial con vigencia 15/09/2026" in pdf_text


def test_private_context_save_snapshot_and_tenant_boundaries(web_case,monkeypatch):
    client,db,box,company,employee,other=web_case
    csrf=token(client,f"/app/liquidaciones?company_id={company.id}&employee_id={employee.id}")
    data=salary(company_id=str(company.id),employee_id=str(employee.id),csrf_token=csrf,employer="Falsificado")
    response=client.post("/app/liquidaciones/guardar",data=data,follow_redirects=False)
    assert response.status_code == 303,response.text
    url=response.headers["location"]
    saved=client.get(url)
    assert saved.status_code == 200 and "Empresa sintética" in saved.text and "Falsificado" not in saved.text
    from app import calculator_routes as routes
    monkeypatch.setattr(routes,"calculate",lambda _: (_ for _ in ()).throw(AssertionError("Snapshot must not recalculate")))
    export=client.get(url+"/exportar/pdf")
    assert export.status_code == 200
    assert "3.185.000" in "".join(p.extract_text() for p in PdfReader(io.BytesIO(export.content)).pages)
    assert client.get(f"/app/liquidaciones?company_id={other.company_id}").status_code == 404
    assert client.get(f"/app/liquidaciones?company_id={company.id}&employee_id={other.id}").status_code == 404
    box["user"].studio_id=999999
    assert client.get(url).status_code == 404
    assert client.get(url+"/exportar/pdf").status_code == 404


def test_company_role_cannot_save(web_case):
    client,db,box,company,employee,_=web_case
    csrf=token(client)
    box["user"].role="empresa"
    box["user"].company_id=company.id
    response=client.post("/app/liquidaciones/guardar",data=salary(csrf_token=csrf,company_id=str(company.id),employee_id=str(employee.id)))
    assert response.status_code == 403


@pytest.mark.parametrize("path", [
    "/app/liquidaciones?company_id=&employee_id=",
    "/app/employees?company_id=&q=Persona",
    "/app/calendar?company_id=&employee_id=",
    "/app/calculations?company_id=&employee_id=",
    "/app/certificates?company_id=&employee_id=",
    "/app/reports?company_id=&employee_id=",
    "/app/ai?company_id=&employee_id=",
    "/app/compliance?company_id=",
])
def test_empty_browser_filters_are_optional(web_case, path):
    client, *_ = web_case
    response = client.get(path)
    assert response.status_code == 200, response.text[:600]


def test_select_company_before_employee_and_clear_selection(web_case):
    client, _, _, company, employee, _ = web_case
    response = client.get("/app/liquidaciones", params={"company_id": company.id, "employee_id": ""})
    assert response.status_code == 200, response.text[:600]
    assert employee.full_name in response.text
    assert f'value="{employee.id}"' in response.text
    assert client.get("/app/liquidaciones?company_id=&employee_id=").status_code == 200


def test_normal_account_login_csrf_private_pages_and_logout(web_case):
    from app import main as core
    from app.auth import hash_password
    from app.runtime import app
    client, db, box, company, employee, other = web_case
    user = box["user"]
    user.password_hash = hash_password("Synthetic-login-test-914!")
    db.commit()
    app.dependency_overrides.pop(core.require_user)
    assert client.get("/app", follow_redirects=False).headers["location"] == "/login"
    csrf = token(client, "/login")
    response = client.post("/login", data={"email": user.email, "password": "Synthetic-login-test-914!", "csrf_token": csrf}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/app"
    for path in ("/app", "/app/companies", "/app/employees", "/app/payrolls", "/app/liquidaciones", "/app/documents"):
        assert client.get(path).status_code == 200, path
    assert client.get("/admin").status_code == 403
    assert client.get("/app/users").status_code == 403
    assert client.get(f"/app/companies/{other.company_id}").status_code == 404
    assert client.get(f"/app/employees/{other.id}").status_code == 404
    csrf = token(client, "/app/liquidaciones")
    from sqlalchemy import func, select
    from app.main import ruc_check_digit
    from app.models import Company
    next_company_code = (db.scalar(select(func.max(Company.company_code)).where(Company.studio_id == company.studio_id)) or 0) + 1
    ruc_base = "80099999"
    created = client.post(
        "/api/companies",
        json={"company_code": next_company_code, "legal_name": "Nueva empresa de QA",
              "ruc": f"{ruc_base}-{ruc_check_digit(ruc_base)}", "city": "Ciudad del Este"},
        headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
    )
    assert created.status_code == 201, created.text
    company_id = created.json()["id"]
    created = client.post("/app/employees", data=dict(csrf_token=csrf, company_id=company_id,
        full_name="Funcionario de QA", document_number="1999999", position="Auxiliar", admission_date="2024-01-01",
        birth_date="", branch_id="", base_salary="3500000", contract_type="Tiempo indefinido", payment_frequency="Mensual", ips_contributor="on"), follow_redirects=False)
    assert created.status_code == 303, created.text
    from app.models import Employee
    new_employee = db.query(Employee).filter_by(company_id=company_id).one()
    data = salary(csrf_token=csrf, company_id=company_id, employee_id=new_employee.id)
    calculated = client.post("/app/liquidaciones/calcular", data=data)
    assert calculated.status_code == 200 and "3.185.000" in calculated.text
    saved = client.post("/app/liquidaciones/guardar", data=data, follow_redirects=False)
    assert saved.status_code == 303
    for fmt in ("pdf", "csv"):
        exported = client.get(saved.headers["location"] + "/exportar/" + fmt)
        assert exported.status_code == 200
    assert client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False).status_code == 303
    assert client.get("/app/liquidaciones", follow_redirects=False).headers["location"] == "/login"


def test_private_exports_keep_identity_scope_and_validation_context(web_case):
    client, _, _, company, employee, other = web_case
    data = salary(csrf_token=token(client), company_id=company.id, employee_id=employee.id, employee="Alterado")
    pdf = client.post("/app/liquidaciones/exportar/pdf", data=data)
    assert pdf.status_code == 200
    assert "2026-09-Persona-sintetica.pdf" in pdf.headers["content-disposition"]
    text = "".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.content)).pages)
    assert "Persona sintética" in text and "Alterado" not in text
    data["employee_id"] = other.id
    assert client.post("/app/liquidaciones/exportar/pdf", data=data).status_code == 404
    data.update(employee_id=employee.id, salary="-1")
    invalid = client.post("/app/liquidaciones/exportar/pdf", data=data)
    assert invalid.status_code == 422
    assert "CENTRO PROFESIONAL" in invalid.text and "Empresa sintética" in invalid.text


def test_copy_calculation_preserves_original_and_needs_recalculation(web_case):
    import json
    from app.models import CalculationRecord
    client, db, box, company, employee, _ = web_case
    data = salary(csrf_token=token(client), company_id=company.id, employee_id=employee.id, salary="4000000", notes="Ejemplo anterior")
    saved = client.post("/app/liquidaciones/guardar", data=data, follow_redirects=False)
    path = saved.headers["location"]
    record = db.get(CalculationRecord, int(path.rsplit("/", 1)[1]))
    original = record.result_json
    copied = client.get(path + "/copiar")
    assert copied.status_code == 200
    assert 'value="4000000"' in copied.text and "Ejemplo anterior" in copied.text
    assert 'id="labor-result"' not in copied.text
    assert "El registro original se conserva" in copied.text
    data.update(salary="5000000")
    second = client.post("/app/liquidaciones/guardar", data=data, follow_redirects=False)
    assert second.headers["location"] != path
    db.refresh(record)
    assert record.result_json == original and json.loads(original)["net"] == 3640000
    box["user"].studio_id = 999999
    assert client.get(path + "/copiar").status_code == 404


def test_calendar_handles_february_29_admission(web_case, monkeypatch):
    from app import main as core
    client, db, _, company, employee, _ = web_case
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 1, 15)
    monkeypatch.setattr(core, "date", FixedDate)
    employee.admission_date = date(2024, 2, 29)
    db.commit()
    response = client.get("/app/calendar", params={"company_id": company.id})
    assert response.status_code == 200
    assert "28/02/2026" in response.text


def test_certificate_context_rejects_foreign_employee_without_company(web_case):
    client, _, _, company, employee, other = web_case
    assert client.get(f"/app/certificates?employee_id={other.id}").status_code == 404
    own = client.get(f"/app/certificates?employee_id={employee.id}")
    assert own.status_code == 200 and company.legal_name in own.text


def test_assistant_results_are_scoped_to_authorized_companies(web_case):
    from app.models import AIInteraction, Company
    client, db, box, company, employee, other = web_case
    another_company = Company(studio_id=company.studio_id, legal_name="Otra empresa del estudio", ruc="80099998-2")
    db.add(another_company); db.flush()
    own = AIInteraction(studio_id=company.studio_id, company_id=company.id, purpose="control", response_text="Resultado autorizado")
    foreign = AIInteraction(studio_id=other.company.studio_id, company_id=other.company_id, purpose="control", response_text="Resultado privado ajeno")
    sibling = AIInteraction(studio_id=company.studio_id, company_id=another_company.id, purpose="control", response_text="Otra empresa privada")
    db.add_all([own, foreign, sibling]); db.commit()
    assert "Resultado autorizado" in client.get(f"/app/ai?result={own.id}").text
    assert client.get(f"/app/ai?result={foreign.id}").status_code == 404
    box["user"].role = "empresa"
    box["user"].company_id = company.id
    # The company role has no access to the internal AI workspace at all;
    # this is now rejected at authorization, before checking result ownership.
    assert client.get(f"/app/ai?result={sibling.id}").status_code == 403
    assert client.get("/app/ai").status_code == 403


def test_payroll_zero_base_persistence_and_closed_edit_guard(web_case):
    client,db,box,company,employee,_=web_case
    from app.models import Payroll,PayrollLine,PayrollComplianceDetail
    payroll=Payroll(company_id=company.id,period="2026-09")
    db.add(payroll);db.flush()
    line=PayrollLine(payroll_id=payroll.id,employee_id=employee.id,base_salary=3500000,
                     gross=3500000,net=3500000,ips_employee=0,total_discounts=0,
                     ips_base=0,ips_rate=Decimal("9.00"),ips_basis_note="Base revisada")
    db.add(line);db.commit()
    csrf=token(client)
    data=dict(csrf_token=csrf,base_salary="3500000",ips_base="0",ips_rate="9",
              ips_basis_note="Base revisada",days_worked="22")
    response=client.post(f"/app/payrolls/{payroll.id}/lines/{line.id}",data=data,follow_redirects=False)
    assert response.status_code == 303,response.text
    db.expire_all();db.refresh(line)
    assert line.ips_base == 0 and line.ips_employee == 0 and line.net == 3500000
    detail=db.query(PayrollComplianceDetail).filter_by(payroll_line_id=line.id).one()
    assert detail.days_worked == 22
    assert client.get(f"/app/payrolls/{payroll.id}").status_code == 200
    pdf=client.get(f"/app/payrolls/{payroll.id}/recibos.pdf?line_id={line.id}")
    assert pdf.status_code == 200
    data["other_discount"]="4000000";data["other_discount_note"]="Prueba"
    assert client.post(f"/app/payrolls/{payroll.id}/lines/{line.id}",data=data).status_code == 422
    payroll.status="Cerrada";db.commit()
    assert client.post(f"/app/payrolls/{payroll.id}/lines/{line.id}",data=data).status_code == 409


def test_payroll_receipt_and_closure_reject_inconsistent_saved_ips_formula(web_case):
    client, db, _, company, employee, _ = web_case
    from app.models import Payroll, PayrollLine

    payroll = Payroll(company_id=company.id, period="2026-09")
    db.add(payroll)
    db.flush()
    line = PayrollLine(
        payroll_id=payroll.id,
        employee_id=employee.id,
        base_salary=3_500_000,
        gross=3_500_000,
        ips_employee=314_999,
        total_discounts=314_999,
        net=3_185_001,
        ips_base=3_500_000,
        ips_rate=Decimal("9.00"),
    )
    db.add(line)
    db.commit()

    pdf = client.get(f"/app/payrolls/{payroll.id}/recibos.pdf?line_id={line.id}")
    assert pdf.status_code == 409
    assert "aporte IPS guardado no coincide" in pdf.text

    response = client.post(
        f"/app/payrolls/{payroll.id}/status",
        data={"csrf_token": token(client), "status": "Cerrada"},
        follow_redirects=False,
    )
    assert response.status_code == 409
    db.refresh(payroll)
    assert payroll.status == "Borrador"


def test_migration_adds_columns_without_rewriting_history(tmp_path):
    from sqlalchemy import create_engine,text,inspect
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    engine=create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE payroll_lines (id INTEGER PRIMARY KEY, gross INTEGER, ips_employee INTEGER, net INTEGER)"))
        conn.execute(text("INSERT INTO payroll_lines VALUES (1, 3500000, 315000, 3185000)"))
        spec=importlib.util.spec_from_file_location("migration6","alembic/versions/0006_payroll_calculation_inputs.py")
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
        row=conn.execute(text("SELECT gross, ips_employee, net, ips_base, ips_rate FROM payroll_lines")).one()
        assert tuple(row) == (3500000,315000,3185000,None,None)
        assert {"ips_base","ips_rate","ips_basis_note","other_discount_note"} <= {c["name"] for c in inspect(conn).get_columns("payroll_lines")}
    engine.dispose()


def test_legacy_calculator_rejects_negative_net_and_unknown_employee(web_case):
    client,db,box,company,employee,_=web_case
    csrf=token(client)
    data=dict(csrf_token=csrf,calculation_type="salary",company_id=str(company.id),
              employee_id=str(employee.id),gross="3500000",other_discount="4000000")
    assert client.post("/app/calculations",data=data).status_code == 422
    data.update(other_discount="0",employee_id="9999999")
    assert client.post("/app/calculations",data=data).status_code == 404
    data.update(employee_id=str(employee.id),gross="NaN")
    assert client.post("/app/calculations",data=data).status_code == 422


def test_legacy_calculation_cannot_be_approved_after_amount_is_tampered(web_case):
    client, db, _, company, employee, _ = web_case
    from app.models import CalculationRecord

    response = client.post(
        "/app/calculations",
        data={
            "csrf_token": token(client),
            "calculation_type": "salary",
            "company_id": str(company.id),
            "employee_id": str(employee.id),
            "gross": "3500000",
            "other_discount": "0",
            "ips_base": "3500000",
            "apply_ips": "on",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    saved_match = re.search(r"saved=(\d+)", response.headers["location"])
    assert saved_match, response.headers["location"]
    db.rollback()
    item = db.get(CalculationRecord, int(saved_match.group(1)))
    assert item is not None and item.status == "Revisar"
    assert item.company_id == company.id and item.employee_id == employee.id

    item.amount += 1
    db.commit()
    approval = client.post(
        f"/app/calculations/{item.id}/status",
        data={"csrf_token": token(client), "status": "Aprobado"},
        follow_redirects=False,
    )
    assert approval.status_code == 409, approval.text
    db.refresh(item)
    assert item.status == "Revisar"


def test_company_logo_upload_succeeds_end_to_end(web_case):
    from io import BytesIO

    from PIL import Image
    from app.models import CompanyBranding

    client, db, _, company, _, _ = web_case
    csrf = token(client, f"/app/companies/{company.id}")
    image = Image.new("RGB", (128, 64), (24, 72, 140))
    buffer = BytesIO()
    image.save(buffer, format="PNG")

    response = client.post(
        f"/app/companies/{company.id}/logo",
        data={"csrf_token": csrf},
        files={"logo": ("company-logo.png", buffer.getvalue(), "image/png")},
        follow_redirects=False,
    )

    assert response.status_code == 303, response.text
    assert "logo_saved=1" in response.headers["location"]
    branding = db.query(CompanyBranding).filter_by(company_id=company.id).one()
    assert branding.logo_bytes and branding.logo_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    assert branding.logo_content_type == "image/png"
    assert branding.logo_filename == "company-logo-normalizado.png"


def test_company_logo_presentation_preferences_are_saved_per_company(web_case):
    from app.models import CompanyBranding

    client, db, _, company, _, _ = web_case
    response = client.post(
        f"/app/companies/{company.id}/branding",
        data={
            "csrf_token": token(client, f"/app/companies/{company.id}"),
            "logo_fit": "cover",
            "logo_scale": "135",
            "logo_alignment": "right",
            "logo_background": "soft",
            "primary_color": "#0B2D78",
            "secondary_color": "#17191F",
            "document_footer": "Documento del cliente",
            "signature_name": "Representante de prueba",
            "signature_title": "Gerencia",
            "document_prefix": "CL",
            "show_ruc": "on",
            "show_contact": "on",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303, response.text
    assert "branding_saved=1" in response.headers["location"]
    db.expire_all()
    branding = db.query(CompanyBranding).filter_by(company_id=company.id).one()
    assert branding.logo_fit == "cover"
    assert branding.logo_scale == 135
    assert branding.logo_alignment == "right"
    assert branding.logo_background == "soft"


def test_company_logo_presentation_migration_backfills_existing_rows(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = create_engine(f"sqlite:///{tmp_path / 'branding.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE company_branding (id INTEGER PRIMARY KEY, company_id INTEGER NOT NULL)"))
        conn.execute(text("INSERT INTO company_branding (id, company_id) VALUES (1, 10)"))
        spec = importlib.util.spec_from_file_location(
            "migration8_company_logo_presentation",
            "alembic/versions/0008_company_logo_presentation.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
        columns = {column["name"] for column in inspect(conn).get_columns("company_branding")}
        assert {"logo_fit", "logo_scale", "logo_alignment", "logo_background"} <= columns
        row = conn.execute(
            text("SELECT logo_fit, logo_scale, logo_alignment, logo_background FROM company_branding WHERE id = 1")
        ).one()
        assert tuple(row) == ("contain", 100, "center", "white")
    engine.dispose()


def test_company_logo_renderer_respects_saved_presentation_preferences():
    from io import BytesIO

    from PIL import Image, ImageDraw

    from app.logo_presentation import prepare_company_logo

    source = Image.new("RGBA", (1100, 360), (255, 255, 255, 0))
    draw = ImageDraw.Draw(source)
    draw.rectangle((220, 100, 880, 260), fill=(220, 20, 30, 255))
    buffer = BytesIO()
    source.save(buffer, format="PNG")
    original = buffer.getvalue()

    centered_bytes = prepare_company_logo(
        original, fit="contain", scale=100, alignment="center", background="transparent"
    )
    left_bytes = prepare_company_logo(
        original, fit="contain", scale=100, alignment="left", background="navy"
    )
    small_bytes = prepare_company_logo(
        original, fit="contain", scale=60, alignment="center", background="white"
    )

    with Image.open(BytesIO(centered_bytes)) as centered, Image.open(BytesIO(left_bytes)) as left, Image.open(BytesIO(small_bytes)) as small:
        assert centered.size == (1100, 360)
        assert left.getpixel((0, 0)) == (11, 45, 120, 255)
        assert centered.getchannel("A").getbbox()[0] > left.getchannel("A").getbbox()[0]
        centered_red = sum(1 for r, g, b, a in centered.getdata() if r > 180 and g < 60 and b < 60 and a > 0)
        small_red = sum(1 for r, g, b, a in small.getdata() if r > 180 and g < 60 and b < 60 and a > 0)
        assert small_red < centered_red



def test_labor_rules_use_commercial_half_up_rounding_for_currency():
    assert aguinaldo_amount(6).value == 1
    assert vacation_amount(15, 0, 1).value == 1
    assert notice_amount(15, 1).value == 1


def test_company_logo_print_endpoint_uses_saved_presentation_settings(web_case):
    from io import BytesIO

    from PIL import Image
    from sqlalchemy import select

    from app.models import CompanyBranding

    client, db, _, company, _, _ = web_case
    branding = db.scalar(select(CompanyBranding).where(CompanyBranding.company_id == company.id))
    if branding is None:
        branding = CompanyBranding(company_id=company.id)
        db.add(branding)
    source = Image.new("RGB", (160, 80), (220, 40, 40))
    buffer = BytesIO()
    source.save(buffer, format="PNG")
    branding.logo_bytes = buffer.getvalue()
    branding.logo_content_type = "image/png"
    branding.logo_filename = "print-logo.png"
    branding.logo_fit = "contain"
    branding.logo_scale = 135
    branding.logo_alignment = "right"
    branding.logo_background = "navy"
    db.commit()

    response = client.get(f"/app/companies/{company.id}/logo/print")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/png")
    assert "no-store" in response.headers["cache-control"]
    rendered = Image.open(BytesIO(response.content)).convert("RGBA")
    assert rendered.size == (1100, 360)
    assert rendered.getpixel((0, 0)) == (11, 45, 120, 255)

    for endpoint in (
        f"/app/companies/{company.id}/logo/print?variant=letterhead",
        f"/app/companies/{company.id}/logo?render=1&variant=letterhead",
    ):
        response = client.get(endpoint)
        assert response.status_code == 200
        assert Image.open(BytesIO(response.content)).size == (1200, 600)
    response = client.get(f"/app/companies/{company.id}/logo?variant=card")
    assert response.status_code == 200
    thumb = Image.open(BytesIO(response.content))
    assert max(thumb.size) <= 320
    assert thumb.getchannel("A").getbbox() == (0, 0, *thumb.size)


def test_certificate_creation_and_print_previews_use_adjusted_company_logo():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    form_template = (root / "app/templates/certificates.html").read_text(encoding="utf-8")
    print_template = (root / "app/templates/certificate_print.html").read_text(encoding="utf-8")
    route = (root / "app/ux_v23.py").read_text(encoding="utf-8")

    assert "data-logo-url=" in form_template
    assert "/logo/print" in form_template
    assert "/logo/print" in print_template
    assert "def company_logo_print_v23" in route


def test_employee_exit_decouples_employment_state_from_settlement_payment(web_case):
    from app.models import EmployeeExit, FinalSettlement, GeneratedCertificate
    from app.period_coverage import current_paraguay_date
    client, db, _, company, employee, _ = web_case
    employee.admission_date = date(2024, 1, 1)
    db.commit()
    today = current_paraguay_date()
    csrf = token(client, f"/app/employees/{employee.id}")
    created = client.post(
        f"/app/employees/{employee.id}/exit",
        data={
            "csrf_token": csrf,
            "effective_date": today.isoformat(),
            "reason": "resignation",
            "initiated_by": "Trabajador",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303, created.text
    assert "tipo=settlement" in created.headers["location"]
    db.refresh(employee)
    assert employee.status == "Desvinculado"
    assert employee.termination_date == today
    exit_record = db.query(EmployeeExit).filter_by(employee_id=employee.id).one()
    assert exit_record.status == "Efectivo"
    settlement = db.query(FinalSettlement).filter_by(employee_exit_id=exit_record.id).one()
    assert settlement.status == "Pendiente de Cálculo"
    assert settlement.payment_date is None
    assert settlement.payment_amount is None
    certificate = db.get(GeneratedCertificate, exit_record.constancia_certificate_id)
    assert certificate is not None and certificate.status == "Borrador"
    assert today.strftime("%Y") in certificate.body
    detail = client.get(f"/app/final-settlements/{settlement.id}")
    assert detail.status_code == 200
    assert "Pendiente de Cálculo" in detail.text
    assert "Constancia laboral" in detail.text
    prefill = client.get(created.headers["location"])
    assert prefill.status_code == 200
    assert f'name="employee_exit_id" value="{exit_record.id}"' in prefill.text
    assert f'value="{today.isoformat()}"' in prefill.text


def test_exit_future_requires_pre_notice_and_becomes_effective_on_due_date(web_case, monkeypatch):
    from app import employee_exit_routes as exit_routes
    from app.models import EmployeeExit
    from app.period_coverage import current_paraguay_date
    from datetime import timedelta
    client, db, _, company, employee, _ = web_case
    today = current_paraguay_date()
    employee.admission_date = date(2023, 2, 1)
    db.commit()
    due = today + timedelta(days=7)
    csrf = token(client, f"/app/employees/{employee.id}")
    data = {
        "csrf_token": csrf,
        "effective_date": due.isoformat(),
        "reason": "dismissal",
        "initiated_by": "Empleador",
    }
    failed = client.post(f"/app/employees/{employee.id}/exit", data=data, follow_redirects=False)
    assert failed.status_code == 422
    assert db.query(EmployeeExit).filter_by(employee_id=employee.id).count() == 0
    data.update(pre_notice_notified="on", notice_date=today.isoformat())
    registered = client.post(f"/app/employees/{employee.id}/exit", data=data, follow_redirects=False)
    assert registered.status_code == 303
    db.refresh(employee)
    assert employee.status == "Activo"
    assert employee.termination_date == due
    pending = db.query(EmployeeExit).filter_by(employee_id=employee.id).one()
    assert pending.status == "Programado"
    monkeypatch.setattr(exit_routes, "current_paraguay_date", lambda: due)
    assert exit_routes.sync_due_employee_exits(db, employee_id=employee.id) == 1
    db.commit()
    db.refresh(employee)
    assert employee.status == "Desvinculado"
    assert pending.status == "Efectivo"
    assert exit_routes.sync_due_employee_exits(db, employee_id=employee.id) == 0


def test_direct_employee_status_mutation_removed_and_archiving_restores_state(web_case):
    from app.models import EmployeeEvent, PayrollLine
    client, db, _, company, employee, _ = web_case
    csrf = token(client, f"/app/employees/{employee.id}")
    refused = client.post(
        f"/app/employees/{employee.id}/status",
        data={"csrf_token": csrf, "status": "Desvinculado", "termination_date": "2026-01-01"},
        follow_redirects=False,
    )
    assert refused.status_code == 410
    refused_delete = client.delete(
        f"/api/employees/{employee.id}", headers={"X-CSRF-Token": csrf},
        follow_redirects=False,
    )
    assert refused_delete.status_code == 410
    previous = employee.status
    archived = client.post(
        f"/app/employees/{employee.id}/archive",
        data={"csrf_token": csrf}, follow_redirects=False,
    )
    assert archived.status_code == 303
    db.refresh(employee)
    assert employee.status == "Archivado"
    normal_list = client.get("/app/employees")
    assert employee.full_name not in normal_list.text
    include_archived = client.get("/app/employees?show_archived=true")
    assert employee.full_name in include_archived.text
    restored = client.post(
        f"/app/employees/{employee.id}/restore",
        data={"csrf_token": csrf}, follow_redirects=False,
    )
    assert restored.status_code == 303
    db.refresh(employee)
    assert employee.status == previous
    assert db.query(EmployeeEvent).filter_by(employee_id=employee.id, event_type="Archivo").count() == 2


@pytest.mark.parametrize("exit_date", [None, date(2023, 5, 12)])
def test_reactivation_from_employee_directory_and_dossier(web_case, exit_date):
    from app.models import AuditLog, EmployeeEvent, SalaryHistory

    client, db, _, company, employee, _ = web_case
    original_admission = date(2019, 12, 11)
    employee.admission_date = original_admission
    employee.status = "Desvinculado"
    employee.termination_date = exit_date
    db.add_all([
        EmployeeEvent(employee_id=employee.id, event_type="Ingreso histórico", title="Ingreso original"),
        SalaryHistory(employee_id=employee.id, previous_salary=0, new_salary=employee.base_salary,
                      effective_from=original_admission, reason="Alta salarial"),
    ])
    db.commit()
    path = f"/app/employees/{employee.id}"
    action = f"{path}/reactivate"
    selector = {"scope": "active", "selected_id": employee.id, "company_id": company.id}
    directory = client.get("/app/employees", params={"status_filter": "Desvinculado"})
    dossier = client.get(path)
    assert directory.status_code == dossier.status_code == 200
    assert all(f'action="{action}"' in page.text for page in (directory, dossier))
    assert client.get("/api/selectors/employees", params=selector).status_code == 404

    expected_date = exit_date.isoformat() if exit_date else ""
    data = {"csrf_token": token(client, path), "expected_termination_date": expected_date}
    stale = client.post(action, data={**data, "expected_termination_date": "2022-01-01"})
    assert stale.status_code == 409
    response = client.post(action, data=data, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == f"{path}?reactivated=1"
    updated_dossier = client.get(response.headers["location"])
    assert "Legajo reactivado. El cambio quedó registrado en el historial." in updated_dossier.text
    assert action not in updated_dossier.text
    assert client.get("/api/selectors/employees", params=selector).status_code == 200
    assert client.post(action, data=data).status_code == 409

    db.refresh(employee)
    assert (employee.status, employee.termination_date, employee.admission_date) == ("Activo", None, original_admission)
    assert db.query(SalaryHistory).filter_by(employee_id=employee.id).one().new_salary == employee.base_salary
    events = db.query(EmployeeEvent).filter_by(employee_id=employee.id).order_by(EmployeeEvent.id).all()
    assert [event.title for event in events] == ["Ingreso original", "Legajo reactivado"]
    audit = db.query(AuditLog).filter_by(action="reactivar_legajo", entity_id=str(employee.id)).one()
    assert audit.detail == events[-1].detail and (expected_date or "sin fecha") in audit.detail


@pytest.mark.parametrize("blocker", ["egreso", "liquidación", "empresa archivada", "legajo archivado"])
def test_reactivation_with_linked_exit_or_archive_is_refused(web_case, blocker):
    from app.models import EmployeeExit, FinalSettlement

    client, db, _, company, employee, _ = web_case
    employee.status = "Archivado" if blocker == "legajo archivado" else "Desvinculado"
    if blocker == "empresa archivada":
        company.status = "Archivada"
    if blocker in {"egreso", "liquidación"}:
        exit_record = EmployeeExit(
            company_id=company.id, employee_id=employee.id, effective_date=date(2026, 11, 1),
            reason="resignation", initiated_by="Trabajador",
            status="Cancelado" if blocker == "liquidación" else "Efectivo",
        )
        db.add(exit_record)
        db.flush()
        if blocker == "liquidación":
            db.add(FinalSettlement(company_id=company.id, employee_id=employee.id, employee_exit_id=exit_record.id))
    db.commit()
    path = f"/app/employees/{employee.id}"
    action = f"{path}/reactivate"
    assert action not in client.get(path).text
    assert action not in client.get("/app/employees?show_archived=true").text
    rejected = client.post(action, data={"csrf_token": token(client, path)})
    assert rejected.status_code == 409
    db.refresh(employee)
    assert employee.status == ("Archivado" if blocker == "legajo archivado" else "Desvinculado")


def test_reactivation_is_scoped_to_the_studio_and_requires_csrf_and_role(web_case):
    client, db, auth, _, employee, outsider = web_case
    employee.status = outsider.status = "Desvinculado"
    db.commit()
    path = f"/app/employees/{employee.id}"
    action = f"{path}/reactivate"
    assert client.post(action).status_code == 403
    data = {"csrf_token": token(client, path)}
    assert client.post(f"/app/employees/{outsider.id}/reactivate", data=data).status_code == 404
    auth["user"].role = "auxiliar"
    assert action not in client.get(path).text
    assert client.post(action, data=data).status_code == 403
    db.refresh(employee)
    assert employee.status == "Desvinculado"


def test_employee_salary_change_shortcut_uses_the_approved_request_workflow(web_case):
    from app.models import CompanyRequest, SalaryHistory

    client, db, auth, company, employee, outsider = web_case
    employee.employee_code = 45106
    employee.admission_date = date(2019, 12, 11)
    db.commit()
    original_salary = employee.base_salary
    new_salary = original_salary + 150_000
    dossier = f"/app/employees/{employee.id}"
    shortcut = f"{dossier}/salary-change"
    assert f'href="{shortcut}"' in client.get("/app/employees").text
    assert f'href="{shortcut}"' in client.get(dossier).text
    assert client.get(f"/app/employees/{outsider.id}/salary-change").status_code == 404

    auth["user"].role = "auxiliar"
    db.commit()
    form = client.get(shortcut)
    assert form.status_code == 200 and employee.full_name in form.text and "Legajo 45106" in form.text
    assert 'action="/app/requests"' in form.text
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', form.text))
    assert fields["employee_id"] == str(employee.id)
    assert fields["company_id"] == str(company.id)
    assert fields["request_type"] == "Cambio salarial"
    assert db.query(CompanyRequest).count() == 0

    effective_date = date(2026, 11, 1)
    form_data = {**fields, "effective_date": effective_date.isoformat(), "amount": str(new_salary)}
    response = client.post("/app/requests", data=form_data, follow_redirects=False)
    assert response.status_code == 303
    request_path = response.headers["location"]
    csrf = fields["csrf_token"]
    db.refresh(employee)
    assert employee.base_salary == original_salary
    assert client.post(f"{request_path}/apply", data={"csrf_token": csrf}).status_code == 403
    assert "Aprobar cambio salarial" not in client.get(request_path).text
    auth["user"].role = "contador"
    db.commit()
    assert client.post(f"{request_path}/apply", data={"csrf_token": csrf}).status_code == 409
    assert "Aprobar cambio salarial" in client.get(request_path).text
    approval = client.post(f"{request_path}/review", data={"csrf_token": csrf, "status": "Aprobada"}, follow_redirects=False)
    assert approval.status_code == 303
    assert "Aplicar cambio salarial" in client.get(request_path).text
    applied = client.post(f"{request_path}/apply", data={"csrf_token": csrf})
    assert applied.status_code == 200 and f'href="{dossier}#salary-history"' in applied.text
    db.refresh(employee)
    assert employee.base_salary == new_salary
    change = db.query(SalaryHistory).filter_by(employee_id=employee.id).one()
    assert (change.previous_salary, change.new_salary, change.effective_from) == (original_salary, new_salary, effective_date)


def test_accountant_saves_salary_directly_and_the_legajo_uses_its_effective_date(web_case, monkeypatch):
    from datetime import timedelta
    from app import main as core
    from app.models import AuditLog, CompanyRequest, EmployeeEvent, SalaryHistory
    from app.salary_history import salary_at

    client, db, auth, company, employee, outsider = web_case
    today = date(2026, 11, 16)
    future = today + timedelta(days=15)
    monkeypatch.setattr(core, "current_paraguay_date", lambda: today)
    employee.employee_code = 45106
    employee.admission_date = date(2019, 12, 11)
    employee.base_salary = 2_800_000
    db.commit()
    dossier = f"/app/employees/{employee.id}"
    shortcut = f"{dossier}/salary-change"
    page = client.get(shortcut)
    assert page.status_code == 200 and f'action="{shortcut}"' in page.text
    assert "Guardar salario" in page.text and 'value="2026-11-16"' in page.text
    csrf = token(client, shortcut)
    data = {"csrf_token": csrf, "amount": "4100000", "effective_date": future.isoformat()}

    auth["user"].role = "auxiliar"
    assert client.post(shortcut, data=data).status_code == 403
    auth["user"].role = "contador"
    assert client.post(f"/app/employees/{outsider.id}/salary-change", data=data).status_code == 404
    invalid = client.post(shortcut, data={**data, "effective_date": "2018-01-01"})
    assert invalid.status_code == 422 and "fecha de ingreso o después" in invalid.text
    assert 'value="4100000"' in invalid.text

    scheduled = client.post(shortcut, data=data, follow_redirects=False)
    assert scheduled.status_code == 303
    assert scheduled.headers["location"] == f"{dossier}?salary_saved=1#salary-history"
    dossier_page = client.get(scheduled.headers["location"])
    assert "Cambio salarial guardado." in dossier_page.text and "Programado" in dossier_page.text
    db.refresh(employee)
    assert employee.base_salary == salary_at(db, employee, today) == 2_800_000
    assert salary_at(db, employee, future) == 4_100_000

    current_data = {**data, "amount": "3500000", "effective_date": today.isoformat()}
    assert client.post(shortcut, data=current_data, follow_redirects=False).status_code == 303
    assert client.post(shortcut, data=current_data, follow_redirects=False).status_code == 303
    prior_day = today - timedelta(days=7)
    prior_data = {**data, "amount": "3000000", "effective_date": prior_day.isoformat()}
    assert client.post(shortcut, data=prior_data, follow_redirects=False).status_code == 303

    db.refresh(employee)
    assert employee.base_salary == salary_at(db, employee, today) == 3_500_000
    assert salary_at(db, employee, prior_day) == 3_000_000
    assert salary_at(db, employee, prior_day - timedelta(days=1)) == 2_800_000
    assert db.query(SalaryHistory).filter_by(employee_id=employee.id).count() == 3
    assert db.query(EmployeeEvent).filter_by(employee_id=employee.id, event_type="Salario").count() == 3
    assert db.query(AuditLog).filter_by(action="cambiar_salario", entity_id=str(employee.id)).count() == 3
    assert db.query(CompanyRequest).count() == 0

    monkeypatch.setattr(core, "current_paraguay_date", lambda: future)
    directory = client.get("/app/employees", params={"employee_sort": "salary"})
    assert directory.status_code == 200 and 'data-employee-salary="4100000"' in directory.text
    by_code = client.get("/api/employees/by-code/45106", params={"company_id": company.id})
    assert by_code.json()["current_salary"] == 4_100_000
    assert "<span>Salario vigente</span><b>Gs. 4.100.000</b>" in client.get(dossier).text


def test_edit_admission_date_after_reactivation_records_the_correction(web_case):
    from app.models import AuditLog, EmployeeEvent, SalaryHistory

    client, db, _, _, employee, _ = web_case
    original_admission = date(2019, 12, 11)
    employee.status = "Desvinculado"
    employee.employee_code = 45106
    employee.birth_date = date(1985, 2, 10)
    employee.admission_date = original_admission
    employee.position = "Auxiliar técnico"
    db.add(SalaryHistory(employee_id=employee.id, previous_salary=0, new_salary=employee.base_salary,
                         effective_from=original_admission, reason="Alta salarial"))
    db.commit()
    dossier = f"/app/employees/{employee.id}"
    csrf = token(client, dossier)
    active = client.post(f"{dossier}/reactivate", data={"csrf_token": csrf}, follow_redirects=False)
    assert active.status_code == 303
    assert 'name="admission_date" value="2019-12-11" required' in client.get(dossier).text

    data = {"csrf_token": csrf, "full_name": employee.full_name, "position": employee.position}
    invalid = client.post(f"{dossier}/edit", data={**data, "admission_date": "1985-02-10"})
    assert invalid.status_code == 422
    result = client.post(f"{dossier}/edit", data={**data, "admission_date": "2021-04-02"}, follow_redirects=False)
    assert result.status_code == 303 and result.headers["location"] == dossier
    db.refresh(employee)
    assert employee.status == "Activo" and employee.admission_date == date(2021, 4, 2)
    assert db.query(SalaryHistory).filter_by(employee_id=employee.id).one().effective_from == original_admission
    event = db.query(EmployeeEvent).filter_by(employee_id=employee.id, title="Fecha de ingreso actualizada").one()
    assert "11/12/2019 al 02/04/2021" in event.detail
    assert event.detail in db.query(AuditLog).filter_by(action="editar", entity_id=str(employee.id)).one().detail


def test_employee_exit_rejects_prior_admission_date_and_non_authorized_role(web_case):
    client, db, box, company, employee, _ = web_case
    employee.admission_date = date(2025, 1, 1)
    db.commit()
    csrf = token(client, f"/app/employees/{employee.id}")
    data = {"csrf_token": csrf, "effective_date": "2024-12-31", "reason": "dismissal", "initiated_by": "Empleador"}
    response = client.post(f"/app/employees/{employee.id}/exit", data=data, follow_redirects=False)
    assert response.status_code == 422
    data["effective_date"] = "2026-01-01"
    box["user"].role = "auxiliar"
    no_role = client.post(f"/app/employees/{employee.id}/exit", data=data, follow_redirects=False)
    assert no_role.status_code == 403


def test_final_settlement_payment_is_independent_and_keeps_evidence(web_case):
    from datetime import datetime, UTC
    import json
    from app.labor_calculator import SOURCE
    from app.models import EmployeeExit, FinalSettlement, CalculationRecord, Document
    from app.period_coverage import current_paraguay_date
    client, db, _, company, employee, _ = web_case
    employee.admission_date = date(2024, 1, 1)
    db.commit()
    today = current_paraguay_date()
    csrf = token(client, f"/app/employees/{employee.id}")
    registered = client.post(
        f"/app/employees/{employee.id}/exit",
        data={"csrf_token": csrf, "effective_date": today.isoformat(), "reason": "dismissal", "initiated_by": "Empleador"},
        follow_redirects=False,
    )
    assert registered.status_code == 303
    exit_record = db.query(EmployeeExit).filter_by(employee_id=employee.id).one()
    financial = db.query(FinalSettlement).filter_by(employee_exit_id=exit_record.id).one()
    data = settlement(pending_days="0", double_days="0", proportional_days="0")
    data.update(
        start_date=employee.admission_date.isoformat(),
        end_date=today.isoformat(),
        reason="dismissal",
        company_id=str(company.id), employee_id=str(employee.id),
    )
    result = calculate(data)
    calc = CalculationRecord(
        company_id=company.id, employee_id=employee.id,
        calculation_type="suite_settlement", reference_period=today.isoformat(),
        input_json=json.dumps(data, ensure_ascii=False),
        result_json=json.dumps(result, ensure_ascii=False),
        amount=result["net"], status="Borrador", source=SOURCE,
        created_by="Contador sintético",
    )
    db.add(calc)
    db.flush()
    financial.calculation_record_id = calc.id
    financial.calculated_amount = result["net"]
    financial.status = "En Revisión"
    db.commit()
    approved = client.post(
        f"/app/final-settlements/{financial.id}/review",
        data={"csrf_token": csrf}, follow_redirects=False,
    )
    assert approved.status_code == 303, approved.text
    db.refresh(financial)
    db.refresh(employee)
    assert financial.status == "Aprobada"
    assert financial.approved_amount == result["net"]
    assert employee.status == "Desvinculado"
    wrong_amount = client.post(
        f"/app/final-settlements/{financial.id}/payment",
        data={
            "csrf_token": csrf, "payment_date": today.isoformat(),
            "payment_amount": str(result["net"] + 1),
            "payment_method": "Transferencia bancaria", "payment_reference": "TEST-INVALID",
        },
        files={"receipt": ("test.pdf", b"%PDF-1.4\nsample", "application/pdf")},
        follow_redirects=False,
    )
    assert wrong_amount.status_code == 422
    paid = client.post(
        f"/app/final-settlements/{financial.id}/payment",
        data={
            "csrf_token": csrf, "payment_date": today.isoformat(),
            "payment_amount": str(result["net"]),
            "payment_method": "Transferencia bancaria", "payment_reference": "TRANSFER-TEST",
        },
        files={"receipt": ("test.pdf", b"%PDF-1.4\nsample", "application/pdf")},
        follow_redirects=False,
    )
    assert paid.status_code == 303, paid.text
    db.refresh(financial)
    db.refresh(employee)
    assert financial.status == "Pagada"
    assert financial.payment_amount == result["net"]
    assert financial.payment_date == today
    assert financial.payment_reference == "TRANSFER-TEST"
    assert employee.status == "Desvinculado"
    receipt = db.get(Document, financial.receipt_document_id)
    assert receipt is not None
    assert bytes(receipt.content_bytes).startswith(b"%PDF-")
    assert client.get(f"/app/documents/{receipt.id}/download").status_code == 200
    duplicate = client.post(
        f"/app/final-settlements/{financial.id}/payment",
        data={
            "csrf_token": csrf, "payment_date": today.isoformat(),
            "payment_amount": str(result["net"]),
            "payment_method": "Transferencia bancaria",
        },
        files={"receipt": ("test.pdf", b"%PDF-1.4\nsample", "application/pdf")},
        follow_redirects=False,
    )
    assert duplicate.status_code == 409



def test_employer_ips_contribution_uses_saved_ips_base_not_gross(web_case, monkeypatch):
    """Regression: excluded earnings must not inflate the employer IPS charge."""
    client, db, _, company, employee, _ = web_case
    from app.models import Payroll, PayrollLine, PayrollComplianceDetail
    from app import main as core
    original_parameter = core.get_parameter
    monkeypatch.setattr(
        core, "get_parameter",
        lambda session, key, default=0: (
            16.5 if key == "ips_employer_rate_general"
            else original_parameter(session, key, default)
        ),
    )
    employee.ips_contributor = True
    db.flush()
    assert employee.ips_contributor is True
    payroll = Payroll(company_id=company.id, period="2026-10")
    db.add(payroll)
    db.flush()
    line = PayrollLine(
        payroll_id=payroll.id, employee_id=employee.id,
        base_salary=3_000_000, other_income=500_000,
        gross=3_500_000, ips_base=3_000_000, ips_rate=Decimal("9.00"),
        ips_employee=270_000, total_discounts=270_000, net=3_230_000,
        ips_basis_note="500.000 no integra la base imponible, comprobado",
    )
    db.add(line)
    db.commit()

    response = client.post(
        f"/app/payrolls/{payroll.id}/lines/{line.id}",
        data={
            "csrf_token": token(client), "base_salary": "3000000",
            "other_income": "500000", "ips_base": "3000000",
            "ips_rate": "9", "ips_basis_note": "Base documentada",
            "days_worked": "22",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.expire_all()
    refreshed = db.get(PayrollLine, line.id)
    detail = db.query(PayrollComplianceDetail).filter_by(payroll_line_id=line.id).one()
    assert refreshed.ips_base == 3_000_000
    assert refreshed.gross == 3_500_000
    assert refreshed.ips_employee == 270_000
    assert detail.employer_ips == 495_000  # 16.5% of 3,000,000; not 3,500,000


def test_salary_export_shows_draft_exclusions_and_requires_partial_consent(web_case):
    """HTTP regression: draft from another legajo cannot silently enter a file."""
    import json
    from datetime import UTC, datetime
    from app.approved_salary_import import calculation_fingerprint
    from app.models import CalculationRecord, Employee, SalaryImportDetail

    client, db, _box, company, employee, _outsider = web_case
    company.mtess_employer_number = "123456"
    employee.admission_date = date(2024, 1, 1)
    employee.ips_contributor = True
    second = Employee(
        company_id=company.id, full_name="Segundo trabajador sintético",
        document_number="2222222", base_salary=2_500_000,
        admission_date=date(2024, 1, 1),
    )
    db.add(second); db.flush()
    approved = CalculationRecord(
        company_id=company.id, employee_id=employee.id, reference_period="2026-10",
        calculation_type="salary", source="Calculadora v2.4", status="Aprobado",
        input_json=json.dumps({
            "gross": 3_000_000, "other_income": 0, "other_discount": 0,
            "ips_base": 3_000_000, "ips_rate": 9, "apply_ips": True,
        }),
        result_json=json.dumps({
            "gross_computable": 3_000_000, "ips_base": 3_000_000,
            "ips_employee": 270_000, "discounts": 270_000, "net": 2_730_000,
        }),
        amount=2_730_000,
    )
    draft = CalculationRecord(
        company_id=company.id, employee_id=second.id, reference_period="2026-10",
        calculation_type="salary", source="Calculadora v2.4", status="Borrador",
        input_json="{}", result_json="{}", amount=0,
        created_at=datetime(2026, 11, 2, tzinfo=UTC),
    )
    db.add_all([approved, draft]);db.flush()
    db.add(SalaryImportDetail(
        company_id=company.id, calculation_record_id=approved.id,
        source_sha256=calculation_fingerprint(approved),
        period_start=date(2026, 10, 1), period_end=date(2026, 10, 31),
        days_worked=22, hours_worked=Decimal("176"),
        payment_method="Transferencia",
    ))
    db.commit()

    params={
        "company_id": company.id, "period": "2026-10",
        "authority": "REOP", "source_type": "approved", "payment_code": "1",
    }
    preview = client.get("/app/compliance/salary-import", params=params)
    assert preview.status_code == 200, preview.text[:500]
    assert "sin aprobación" in preview.text
    assert "accept_partial" in preview.text
    assert str(approved.id) in preview.text

    form={
        "csrf_token": token(client), **params,
        "confirmed": "si",
    }
    blocked=client.post("/app/compliance/salary-import/export", data=form)
    assert blocked.status_code == 409
    assert "parcial" in blocked.text.lower()
    by_employee=client.get(
        "/app/compliance/salary-import",
        params={**params, "employee_id": employee.id},
    )
    assert by_employee.status_code == 200, by_employee.text[:400]
    assert "Exportación individual" in by_employee.text
    assert "legajo(s) excluidos" not in by_employee.text

    # No tenant may request an employee attached to another company.
    outsider=client.get(
        "/app/compliance/salary-import",
        params={**params, "employee_id": _outsider.id},
    )
    assert outsider.status_code == 404



def test_salary_edit_rejects_aggregate_line_overflow_before_db_write(web_case):
    from app.models import Payroll, PayrollLine
    client, db, _box, company, employee, _other = web_case
    payroll = Payroll(company_id=company.id, period="2026-11")
    db.add(payroll);db.flush()
    line=PayrollLine(
        payroll_id=payroll.id, employee_id=employee.id,
        base_salary=3_000_000, gross=3_000_000, net=3_000_000,
        ips_employee=0, total_discounts=0,
    )
    db.add(line);db.commit()
    response=client.post(
        f"/app/payrolls/{payroll.id}/lines/{line.id}",
        data={"csrf_token": token(client),
              "base_salary": "2000000000", "other_income": "500000000"},
        follow_redirects=False,
    )
    assert response.status_code == 422
    # User-facing 422 error pages intentionally omit some internal details.
    db.expire_all()
    assert db.get(PayrollLine,line.id).gross == 3_000_000



def test_salary_edit_route_is_the_v24_override_not_dead_legacy_code():
    from app.runtime import app
    matches = [
        route for route in app.router.routes
        if getattr(route, "path", None) == "/app/payrolls/{payroll_id}/lines/{line_id}"
        and "POST" in (getattr(route, "methods", set()) or set())
    ]
    assert len(matches) == 1
    assert matches[0].endpoint.__module__ == "app.ux_v24"


def test_v24_salary_edit_preserves_documented_manual_ips_base(web_case):
    from app.models import Payroll, PayrollLine, PayrollComplianceDetail
    client, db, _box, company, employee, _other = web_case
    employee.ips_contributor = True
    payroll = Payroll(company_id=company.id, period="2026-10")
    db.add(payroll); db.flush()
    line = PayrollLine(
        payroll_id=payroll.id, employee_id=employee.id,
        base_salary=3_000_000, other_income=500_000, gross=3_500_000,
        ips_base=3_000_000, ips_rate=Decimal("9"),
        ips_employee=270_000, total_discounts=270_000, net=3_230_000,
        ips_basis_note="Criterio comprobado",
    )
    db.add(line); db.commit()
    response=client.post(
        f"/app/payrolls/{payroll.id}/lines/{line.id}",
        data={"csrf_token": token(client), "base_salary": "3000000",
              "other_income": "600000", "ips_rate": "9",
              "other_discount_note": "", "days_worked": "22"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.expire_all()
    saved=db.get(PayrollLine,line.id)
    assert saved.gross == 3_600_000
    assert saved.ips_base == 3_000_000
    assert saved.ips_employee == 270_000
    assert saved.net == 3_330_000
    assert db.query(PayrollComplianceDetail).filter_by(payroll_line_id=line.id).count() == 1



def test_live_salary_calculator_saves_attendance_and_payment_for_reop(web_case):
    """The active ux_v24 POST, not dead core handler, must retain these fields."""
    import json
    from sqlalchemy import select
    from app.models import CalculationRecord
    client, db, _, company, employee, _other = web_case
    response=client.post(
        "/app/calculations",
        data={
            "csrf_token": token(client), "calculation_type": "salary",
            "company_id": str(company.id), "employee_id": str(employee.id),
            "reference_period": "2026-10", "gross": "3500000",
            "ips_base": "3500000", "apply_ips": "on",
            "days_worked": "22", "hours_worked": "176.5",
            "payment_method": "Transferencia",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    db.expire_all()
    item=db.scalar(select(CalculationRecord).where(
        CalculationRecord.company_id == company.id,
        CalculationRecord.employee_id == employee.id,
        CalculationRecord.reference_period == "2026-10",
        CalculationRecord.calculation_type == "salary",
    ))
    assert item is not None
    saved=json.loads(item.input_json)
    assert saved["days_worked"] == 22
    assert Decimal(saved["hours_worked"]) == Decimal("176.5")
    assert saved["payment_method"] == "Transferencia"


def test_live_salary_calculator_rejects_invalid_actual_workdays(web_case):
    from sqlalchemy import select, func
    from app.models import CalculationRecord
    client, db, _, company, employee, _other = web_case
    response=client.post(
        "/app/calculations",
        data={
            "csrf_token": token(client), "calculation_type": "salary",
            "company_id": str(company.id), "employee_id": str(employee.id),
            "reference_period": "2026-10", "gross": "3500000",
            "ips_base": "3500000", "apply_ips": "on",
            "days_worked": "32", "hours_worked": "176",
        },
        follow_redirects=False,
    )
    assert response.status_code == 422
    assert db.scalar(select(func.count()).select_from(CalculationRecord)) == 0


def test_payroll_review_prevents_conflicting_individual_close_and_checks_attendance(web_case):
    client, db, _, company, employee, _ = web_case
    from app.models import Payroll, PayrollLine, PayrollComplianceDetail, CalculationRecord
    import json
    from datetime import date
    employee.admission_date = date(2020, 1, 1)
    payroll = Payroll(company_id=company.id, period="2026-02")
    db.add(payroll); db.flush()
    line = PayrollLine(payroll_id=payroll.id, employee_id=employee.id, base_salary=3500000,
        gross=3500000, ips_base=3500000, ips_rate=Decimal("9.00"),
        ips_employee=315000, total_discounts=315000, net=3185000)
    db.add(line); db.commit()
    pid, lid = payroll.id, line.id
    csrf = token(client)
    route = f"/app/payrolls/{pid}/lines/{lid}"
    data = dict(csrf_token=csrf, base_salary="3500000", ips_base="3500000", ips_rate="9")
    invalid_days = client.post(route, data={**data, "days_worked":"29"}, follow_redirects=False)
    assert invalid_days.status_code == 422, invalid_days.text[:500]
    invalid_hours = client.post(route, data={**data, "days_worked":"2","hours_worked":"49"}, follow_redirects=False)
    assert invalid_hours.status_code == 422, invalid_hours.text[:500]
    assert client.post(route, data=data, follow_redirects=False).status_code == 303
    assert db.query(PayrollComplianceDetail).filter_by(payroll_line_id=lid).first() is None
    assert client.post(route, data={**data,"days_worked":"20","hours_worked":"160",
        "payment_method":"Efectivo","period_start":"2026-02-01","period_end":"2026-02-28"},
        follow_redirects=False).status_code == 303
    detail = db.query(PayrollComplianceDetail).filter_by(payroll_line_id=lid).one()
    assert detail.days_worked == 20 and detail.hours_worked == 160
    assert detail.payment_method == "Efectivo"
    db.add(CalculationRecord(company_id=company.id,employee_id=employee.id,calculation_type="suite_salary",
        status="Aprobado", reference_period="2026-02", amount=3000000,
        result_json=json.dumps({"gross":3300000,"discounts":300000,"net":3000000})))
    db.commit()
    page = client.get(f"/app/payrolls/{pid}")
    assert page.status_code == 200 and "importes diferentes" in page.text
    response = client.post(f"/app/payrolls/{pid}/status", data={"csrf_token":csrf,"status":"Cerrada"},follow_redirects=False)
    assert response.status_code == 409
    db.expire_all()
    assert db.get(Payroll,pid).status == "Borrador"


def test_salary_fractional_overtime_preserves_six_decimal_places_in_pay():
    from app.calculator_fields import GROUPS
    result = calculate(salary(salary="2400000", day_extra_hours="6.76665", apply_ips=""))
    extra = next(item for item in result["earnings"] if item["label"] == "Horas extraordinarias diurnas (mínimo 50 %)")
    assert extra["amount"] == 101500  # 6.76665 × 10000 × 1.50, rounded only to guaranies
    assert result["gross"] == 2501500
    fields = {f["name"]: f for g in GROUPS["salary"] for f in g["fields"]}
    assert fields["day_extra_hours"]["attrs"]["step"] == "0.000001"
    assert fields["night_extra_hours"]["attrs"]["step"] == "0.000001"
    for name in ("night_premium_hours", "holiday_hours", "overtime_manual_hours"):
        assert fields[name]["attrs"]["step"] == "0.000001"
    from jinja2 import Environment, FileSystemLoader
    from bs4 import BeautifulSoup
    template = Environment(loader=FileSystemLoader("app/templates")).get_template("labor_fields.html")
    html = template.module.input_field(fields["day_extra_hours"], {"day_extra_hours": "6.76665"})
    rendered = BeautifulSoup(html, "html.parser").select_one('input[name="day_extra_hours"]')
    assert rendered["step"] == "0.000001" and rendered["value"] == "6.76665"


def test_payroll_receipts_use_existing_salary_template_in_pdf_and_zip(web_case):
    import io
    import zipfile
    import fitz
    from app.models import Payroll, PayrollLine, PayrollComplianceDetail
    from app.calculator_routes import payroll_result
    from app.salary_report_service import build_payroll_salary_report_model
    client, db, _, company, employee, _ = web_case
    payroll = Payroll(company_id=company.id, period="2026-11")
    db.add(payroll); db.flush()
    line = PayrollLine(payroll_id=payroll.id, employee_id=employee.id,
        base_salary=3044000, gross=3044000, ips_employee=273960, ips_base=3044000,
        ips_rate=Decimal("9.00"), total_discounts=273960, net=2770040)
    db.add(line); db.flush()
    detail = PayrollComplianceDetail(payroll_line_id=line.id, period_start=date(2026,11,1),
        period_end=date(2026,11,30), days_worked=25, days_paid=30, hours_worked=200,
        payment_method="Efectivo")
    db.add(detail); db.commit()
    model = build_payroll_salary_report_model(payroll,line,detail,payroll_result(payroll,line,detail))
    assert (model["gross"],model["discounts"],model["net"])==(3044000,273960,2770040)
    assert model["payment_date_display"]=="No registrada"
    assert model["hours_worked_display"]=="200"
    assert model["days_worked_display"]=="30"
    assert model["actual_days_worked_display"]=="25"
    assert model["code"]==f"DL-NM-{payroll.id}-{line.id}"
    url=f"/app/payrolls/{payroll.id}/recibos.pdf"
    response=client.get(url+f"?line_id={line.id}")
    assert response.status_code==200
    assert response.headers["content-disposition"] == 'attachment; filename="Persona sintetica.pdf"'
    with fitz.open(stream=response.content,filetype="pdf") as doc:
        assert len(doc)==2
        first, second=doc[0].get_text(),doc[1].get_text()
        for page in (first,second):
            assert model["code"] in page
            assert "3.044.000" in page and "273.960" in page and "2.770.040" in page
            assert "Efectivo" in page and "Fecha efectiva de pago:" not in page
            assert "DIGIT-LABORAL" in page
            assert "RECIBO NO OFICIAL" not in page
            assert "No es comprobante emitido por el MTESS" not in page
        assert "ORIGINAL" in first and "DUPLICADO" in second
    from app.models import Employee
    other=Employee(company_id=company.id, full_name="Segundo funcionario QA",
        document_number="99900123", admission_date=date(2020,1,1))
    db.add(other); db.flush()
    db.add(PayrollLine(payroll_id=payroll.id,employee_id=other.id,
        base_salary=1000000,gross=1000000,net=1000000))
    db.commit()
    response=client.get(url)
    assert response.status_code==200 and response.headers["content-type"]=="application/zip"
    with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
        assert len(bundle.namelist())==2
        assert set(bundle.namelist()) == {"Persona sintetica.pdf", "Segundo funcionario QA.pdf"}
        assert response.headers["content-disposition"] == 'attachment; filename="Empresa sintetica - 2026-11.zip"'
        for filename in bundle.namelist():
            with fitz.open(stream=bundle.read(filename),filetype="pdf") as doc:
                assert "DIGIT-LABORAL" in doc[0].get_text()
                assert "RECIBO NO OFICIAL" not in doc[0].get_text()
                assert "No es comprobante emitido por el MTESS" not in doc[0].get_text()


def test_payroll_receipt_names_are_safe_and_unique():
    from types import SimpleNamespace
    from app.calculator_routes import _payroll_download_name, _payroll_receipt_filenames

    lines = [SimpleNamespace(id=1), SimpleNamespace(id=2), SimpleNamespace(id=3)]
    models = [{"employee_name": "../José Pérez"}, {"employee_name": "JOSE PEREZ"},
              {"employee_name": "CON"}]
    assert _payroll_receipt_filenames(lines, models) == [
        "Jose Perez.pdf", "JOSE PEREZ - 2.pdf", "_CON.pdf"]
    assert _payroll_download_name('HOUSE DECOR / UTILIDADES', "Empresa") == "HOUSE DECOR UTILIDADES"
    assert _payroll_download_name(".../", "Empresa") == "Empresa"
