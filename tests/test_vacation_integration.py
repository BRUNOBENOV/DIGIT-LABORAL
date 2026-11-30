from datetime import date
from types import SimpleNamespace
import json
from app.vacation_integration import ledger_entitlement, source_row
from app.legacy_vacation_import import MARKER


def source(**updates):
    data=dict(source="LSVAC",source_hash="a"*64,period_from="2025-07-19",period_to="2026-07-19",
              vacation_start="2026-10-26",vacation_end="2026-11-07",days=12)
    data.update(updates)
    return SimpleNamespace(id=1,employee=SimpleNamespace(id=2,full_name="Test",
        admission_date=date(2020,7,19),termination_date=None),
        effective_date=date(2026,10,26),detail=MARKER+json.dumps(data))


def test_eligible_only_when_completed_and_period_matches():
    assert source_row(source(),date(2026,11,30))["status"]=="ready"
    assert source_row(source(),date(2026,10,30))["status"]=="review"
    assert source_row(source(period_from="2025-01-01"),date(2026,11,30))["status"]=="review"


def test_imported_goce_never_creates_duplicate_grant():
    grant=SimpleNamespace(notes="",entitled_days=18,used_days=0)
    goce=SimpleNamespace(notes="[vacation-source:1] confirmed",entitled_days=12,used_days=12)
    assert ledger_entitlement([grant,goce])==18
    assert ledger_entitlement([goce])==12
    assert ledger_entitlement([grant])==18
