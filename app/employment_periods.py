"""Read-only reconstruction of imported employment periods.

The import writes admission and exit events with identical source-row detail.
Never pair unrelated events by date or treat missing exits as active employment.
The current legajo is shown separately; this projection is not used in calculations.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
import re

_START_TYPES = {"Ingreso histórico", "Reingreso histórico"}
_END_TYPE = "Egreso histórico"
_SOURCE = re.compile(r"^Archivo: .+; fila Excel: (\d+); CODEMP: .+?; CODTRA: .+?;", re.DOTALL)


@dataclass(frozen=True)
class HistoricalEmploymentPeriod:
    source_row: int
    admission: date | None
    termination: date | None
    reported_salary: int | None
    source: str
    issue: str


def historical_employment_periods(events) -> list[HistoricalEmploymentPeriod]:
    groups = defaultdict(list)
    for event in events:
        if event.event_type not in _START_TYPES | {_END_TYPE}:
            continue
        detail = event.detail or ""
        match = _SOURCE.match(detail)
        if match:
            groups[detail].append(event)
        else:
            # Keep incomplete provenance separate; do not infer a relationship.
            groups[("unlinked", event.id)].append(event)

    result = []
    for key, group in groups.items():
        starts = [e for e in group if e.event_type in _START_TYPES]
        ends = [e for e in group if e.event_type == _END_TYPE]
        start = starts[0] if len(starts) == 1 else None
        end = ends[0] if len(ends) == 1 else None
        match = _SOURCE.match(key) if isinstance(key, str) else None
        issues = []
        if not match:
            issues.append("Origen sin identificación de fila")
        if len(starts) != 1:
            issues.append("Ingreso faltante o ambiguo")
        if len(ends) > 1:
            issues.append("Egreso ambiguo")
        elif not ends:
            issues.append("Sin egreso informado; no confirma vínculo activo")
        if start and end and end.effective_date < start.effective_date:
            issues.append("Egreso anterior al ingreso")
        result.append(HistoricalEmploymentPeriod(
            source_row=int(match.group(1)) if match else 0,
            admission=start.effective_date if start else None,
            termination=end.effective_date if end else None,
            reported_salary=start.amount if start else None,
            source=group[0].detail or "",
            issue="; ".join(issues),
        ))

    # Flag overlap without silently merging or correcting source records.
    from dataclasses import replace
    closed = sorted(
        (p for p in result if p.admission and p.termination and p.admission <= p.termination),
        key=lambda p: (p.admission, p.termination, p.source_row),
    )
    overlapping = set()
    previous = None
    for period in closed:
        if previous is not None and period.admission <= previous.termination:
            overlapping.update((previous, period))
        if previous is None or period.termination > previous.termination:
            previous = period
    return sorted(
        (replace(p, issue="; ".join(filter(None, (p.issue, "Solapamiento de períodos de origen"))))
         if p in overlapping else p for p in result),
        key=lambda p: (p.admission or p.termination or date.min, p.source_row, p.source),
        reverse=True,
    )


def unified_employment_timeline(saved_periods, documentary_periods):
    """One chronological presentation; never merges records or implies verified service."""
    entries = [
        dict(kind="verified", record=p, sort_date=p.admission_date or date.min)
        for p in saved_periods
    ]
    entries.extend(
        dict(kind="document", record=p, sort_date=p.admission or p.termination or date.min)
        for p in documentary_periods
    )
    return sorted(entries, key=lambda entry: (entry["sort_date"], entry["kind"] == "verified"), reverse=True)
