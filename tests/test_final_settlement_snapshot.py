from types import SimpleNamespace
import pytest
from app.final_settlement_snapshot import validate_snapshot

def sample():
    return dict(kind="settlement",gross=1000,discounts=90,net=910,
                earnings=[{"amount":1000}],deductions=[{"amount":90}])

def test_reprint_checks_stored_totals_without_recalculating():
    validate_snapshot(SimpleNamespace(amount=910),sample())
    with pytest.raises(ValueError,match="neto"):
        validate_snapshot(SimpleNamespace(amount=911),sample())
    with pytest.raises(ValueError,match="conceptos"):
        validate_snapshot(SimpleNamespace(amount=910),dict(sample(),earnings=[{"amount":999}]))

def test_negative_or_malformed_concepts_are_not_documents():
    with pytest.raises(ValueError):
        validate_snapshot(SimpleNamespace(amount=910),dict(sample(),deductions=[{"amount":-90}]))
    with pytest.raises(ValueError):
        validate_snapshot(SimpleNamespace(amount=910),dict(sample(),net="910"))
