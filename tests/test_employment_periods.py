from datetime import date
from types import SimpleNamespace

from app.employment_periods import historical_employment_periods


def event(identifier, kind, day, row, amount=None, detail=None):
    return SimpleNamespace(
        id=identifier, event_type=kind, effective_date=date.fromisoformat(day),
        amount=amount, detail=detail if detail is not None else (
            f"Archivo: DOS.xlsx; fila Excel: {row}; CODEMP: 1; CODTRA: 99; "
            "CODSEC: 1; Cargo fuente: QA; salario registrado: 3000000."
        ),
    )


def test_repeated_codtra_keeps_source_rows_separate():
    periods = historical_employment_periods([
        event(1, "Ingreso histórico", "2010-01-01", 3, 2500000),
        event(2, "Egreso histórico", "2012-02-01", 3),
        event(3, "Reingreso histórico", "2014-01-01", 7, 3000000),
        event(4, "Egreso histórico", "2019-03-01", 7),
    ])
    assert [p.source_row for p in periods] == [7, 3]
    assert periods[0].admission == date(2014, 1, 1)
    assert periods[0].termination == date(2019, 3, 1)
    assert periods[0].reported_salary == 3000000
    assert not any(p.issue for p in periods)


def test_missing_exit_is_not_an_active_period():
    periods = historical_employment_periods([
        event(1, "Ingreso histórico", "2010-01-01", 3),
        event(2, "Egreso histórico", "2011-01-01", 4),
    ])
    assert len(periods) == 2
    assert any("no confirma vínculo activo" in p.issue for p in periods)
    assert any("Ingreso faltante" in p.issue for p in periods)


def test_overlap_and_invalid_dates_are_flagged_not_repaired():
    periods = historical_employment_periods([
        event(1, "Ingreso histórico", "2010-01-01", 3),
        event(2, "Egreso histórico", "2015-01-01", 3),
        event(3, "Reingreso histórico", "2014-01-01", 4),
        event(4, "Egreso histórico", "2016-01-01", 4),
        event(5, "Reingreso histórico", "2020-01-01", 5),
        event(6, "Egreso histórico", "2019-01-01", 5),
    ])
    assert sum("Solapamiento" in p.issue for p in periods) == 2
    assert "Egreso anterior" in periods[0].issue
    assert periods[0].termination == date(2019, 1, 1)


def test_ambiguous_events_never_pair_arbitrarily():
    periods = historical_employment_periods([
        event(1, "Ingreso histórico", "2010-01-01", 3),
        event(2, "Reingreso histórico", "2011-01-01", 3),
        event(3, "Egreso histórico", "2012-01-01", 3),
        event(4, "Ingreso histórico", "2016-01-01", 4, detail="Sin fila"),
        event(5, "Egreso histórico", "2017-01-01", 4, detail="Sin fila"),
        event(6, "Salario", "2018-01-01", 4),
    ])
    assert len(periods) == 3
    assert all(p.issue for p in periods)
    assert next(p for p in periods if p.source_row == 3).admission is None
