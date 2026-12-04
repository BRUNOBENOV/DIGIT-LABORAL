from pathlib import Path
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[1] / "app"

def test_visual_system_is_screen_only_and_preserves_workflow():
    css = (ROOT / "static/visual-design.css").read_text(encoding="utf-8")
    assert css.lstrip().startswith("/* Visual system")
    assert "@media screen" in css
    assert ".visual-payroll-hero" in css and ".dl-person-avatar" in css
    assert "visual-design.css" in (ROOT / "templates/base.html").read_text(encoding="utf-8")
    for name in ("base.html","payroll_detail.html","payrolls.html","dashboard.html","monthly_dashboard.html"):
        Environment().parse((ROOT / "templates" / name).read_text(encoding="utf-8"))
    html = (ROOT / "templates/payroll_detail.html").read_text(encoding="utf-8")
    for control in ("data-payroll-edit","data-payroll-close-reop","data-payroll-calendar-confirm","data-payroll-download","data-calendar-reference","data-payroll-bulk-dirty","data-reop-count","payroll_review.conflicts"):
        assert control in html
    for section in ("payroll-people","calendar-assistance","payroll-docs","payroll-review"):
        assert f'id="{section}"' in html and f'href="#{section}"' in html
