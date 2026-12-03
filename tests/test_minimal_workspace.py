from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "app"


def test_minimal_workspace_preserves_critical_payroll_controls():
    html = (ROOT / "templates/payroll_detail.html").read_text(encoding="utf-8")
    for token in ("data-payroll-close-reop", "calendar_digest", "schedule_choice",
                  "calendar_line_confirmed", "data-payroll-edit", "data-payroll-bulk-dirty",
                  "data-reop-count", "documentacion.zip", "payroll_review.conflicts"):
        assert token in html
    assert "Ver propuesta por funcionario" in html
    assert "dl-compact-review" in html


def test_compact_design_keeps_secondary_information_accessible_and_screen_only():
    base = (ROOT / "templates/base.html").read_text(encoding="utf-8")
    css = (ROOT / "static/minimal-workspace.css").read_text(encoding="utf-8")
    assert "minimal-workspace.css" in base
    assert "@media screen" in css
    assert ".dl-compact-info" in css
    dashboard = (ROOT / "templates/dashboard.html").read_text(encoding="utf-8")
    assert "Resumen del estudio" in dashboard and "Todos los módulos" in dashboard
    assert "monthly_dashboard.html" in dashboard
    listing = (ROOT / "templates/payrolls.html").read_text(encoding="utf-8")
    assert "data-modal-open=\"payrollDelete" in listing
    assert "data-ui-no-enhance data-server-paginated" in listing
