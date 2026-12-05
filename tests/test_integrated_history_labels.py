"""Los historiales se presentan como registros DIGIT sin perder procedencia técnica."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
VIEWS = [
    "vacations.html",
    "vacation_detail.html",
    "legacy_vacation_detail.html",
    "legacy_vacation_import.html",
    "legacy_notice_list.html",
    "legacy_notice_detail.html",
    "legacy_notice_import.html",
    "legacy_notice_exceptions.html",
]


def test_no_software_anterior_in_user_facing_vacaciones_and_preavisos():
    for filename in VIEWS:
        html = (ROOT / "app/templates" / filename).read_text(encoding="utf-8")
        assert not re.search(r"\bDOS\b", html), filename
        assert "sistema anterior" not in html.lower(), filename
        assert "LSVAC" not in html, filename
        assert "LSPRE" not in html, filename


def test_vacation_history_is_integrated_but_unreconciled_balances_are_explicit():
    page = (ROOT / "app/templates/vacations.html").read_text(encoding="utf-8")
    detail = (ROOT / "app/templates/legacy_vacation_detail.html").read_text(encoding="utf-8")
    operational = (ROOT / "app/templates/vacation_detail.html").read_text(encoding="utf-8")
    assert "Registros históricos" not in page
    assert "Registro histórico" not in page
    assert "Tipo de registro" not in page
    assert "DIGIT-LABORAL" in page
    assert "Sin conciliar" in page
    assert "Exportar historial · CSV" in page
    assert "no incluye movimientos operativos recientes" in page
    assert "Movimiento conservado en el historial de DIGIT-LABORAL" in detail
    assert "no modifican automáticamente los saldos ni las liquidaciones" in detail
    assert "Período devengado" in operational
    # No se eliminó ni transformó el origen técnico del expediente.
    assert "source.source_hash" in detail
    assert "source.source_filename" in detail
    assert "source.legacy_key" in detail


def test_notice_history_remains_auditable_without_old_system_branding():
    page = (ROOT / "app/templates/legacy_notice_detail.html").read_text(encoding="utf-8")
    assert "DIGIT-LABORAL · HISTORIAL DE PREAVISOS" in page
    assert "Sin conciliación documental" in page
    assert "source.source_hash" in page
    assert "BORRAD=S" in page


def test_history_download_names_and_audit_labels_belong_to_digit():
    routes = (ROOT / "app/main.py").read_text(encoding="utf-8")
    assert "digit_laboral_historial_vacaciones.csv" in routes
    assert "digit_laboral_historial_preavisos.csv" in routes
    assert "vacaciones_historicas_lsvac.csv" not in routes
    assert "historico_preaviso_lspre.csv" not in routes
    assert "Exportación de historial de vacaciones CSV" in routes
    assert "Exportación de historial de preavisos" in routes


def test_employee_workspace_no_source_classification():
    views = ROOT / "app/templates"
    employee = (views / "employees.html").read_text(encoding="utf-8")
    dossier = (views / "employee_detail.html").read_text(encoding="utf-8")
    filters = (views / "components/history_workspace.html").read_text(encoding="utf-8")
    salary = (views / "salary_settlement_index.html").read_text(encoding="utf-8")
    assert "<h1>Funcionarios</h1>" in employee
    assert 'name="history_source"' not in employee
    assert "Directorio único de legajos de Digit Laboral" not in employee
    assert "(legajo histórico)" not in employee
    assert "Antecedentes importados (referencia)" not in dossier
    assert "unified_periods" in dossier
    assert "period.source" in dossier
    assert 'name="history_source"' not in filters
    assert "Antecedente DOS" not in filters
    assert "Antecedente DOS" not in salary
    assert "item.source_filename" in salary


def test_unified_timeline_keeps_verified_and_documentary_evidence():
    from datetime import date
    from types import SimpleNamespace
    from app.employment_periods import HistoricalEmploymentPeriod, unified_employment_timeline
    active = SimpleNamespace(admission_date=date(2022, 1, 1), status="Vigente")
    evidence = HistoricalEmploymentPeriod(9, date(2018, 1, 1), date(2021, 12, 31), 2500000, "Referencia", "")
    rows = unified_employment_timeline([active], [evidence])
    assert [r["record"] for r in rows] == [active, evidence]
    assert [r["kind"] for r in rows] == ["verified", "document"]
    assert evidence.source == "Referencia" and active.status == "Vigente"
