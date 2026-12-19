"""Import documented aguinaldos as drafts without recalculating amounts."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
import re
import unicodedata
import zipfile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import select, func
from .models import Aguinaldo, AguinaldoReceiptDetail, CalculationRecord, Employee
from .aguinaldo_receipt_service import AGUINALDO_CALC_TYPES
from .official_salary_import import _patronal
from .aguinaldo_reop import normalized_patronal

ALIASES = {
    "patronal": {"numero patronal", "nro patronal", "patronal"},
    "ci": {"nro ci", "ci", "numero ci", "cedula", "nro cedula", "numero de cedula", "cedula de identidad"},
    "date": {"fecha pago", "fecha de pago", "fecha del pago"},
    "amount": {"monto aguinaldo", "importe aguinaldo", "aguinaldo", "monto", "importe", "monto pagado", "monto de aguinaldo", "importe de aguinaldo"},
    "payment": {"forma de pago", "medio de pago", "forma pago", "medio pago"},
}
MAPPING = {alias: field for field, aliases in ALIASES.items() for alias in aliases}
REQUIRED = {"patronal", "ci", "date", "amount"}


def _normal(value):
    value = unicodedata.normalize("NFKD", str(value or "").casefold())
    return " ".join(re.sub(r"[^a-z0-9]+", " ", "".join(c for c in value if not unicodedata.combining(c))).split())


def _digits(value):
    if isinstance(value, bool):
        raise ValueError("Identificador inválido.")
    if isinstance(value, (float, int)):
        if value != int(value):
            raise ValueError("Identificador inválido.")
        value = int(value)
    value = str(value or "").strip()
    if not re.fullmatch(r"[0-9]{1,20}", value):
        raise ValueError("Identificador inválido.")
    return value


def _amount(value):
    if isinstance(value, bool):
        raise ValueError("Importe inválido.")
    try:
        n = Decimal(str(value).strip())
        if not n.is_finite() or n <= 0 or n > 2147483647 or n != n.to_integral_value():
            raise ValueError("El importe debe ser positivo y entero en guaraníes.")
        return int(n)
    except (InvalidOperation, TypeError):
        raise ValueError("Importe inválido.") from None


def _date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(str(value).strip(), fmt).date()
        except ValueError:
            pass
    raise ValueError("Fecha de pago inválida.")


def parse_bonus_xlsx(raw, year, today, assume_cash=False):
    if not raw or len(raw) > 2_000_000:
        raise ValueError("Seleccioná un XLSX de hasta 2 MB.")
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 20_000_000 or any(
                "vbaProject" in i.filename or "externalLinks/" in i.filename for i in archive.infolist()
            ):
                raise ValueError("El archivo contiene componentes no admitidos.")
        book = load_workbook(BytesIO(raw), read_only=True, keep_links=False)
    except (zipfile.BadZipFile, InvalidFileException, OSError, KeyError) as exc:
        raise ValueError("No se pudo leer el XLSX.") from exc
    try:
        if len(book.worksheets) != 1:
            raise ValueError("Se requiere una sola hoja.")
        sheet = book.active
        if not sheet.max_row or not sheet.max_column or sheet.max_row > 1001 or sheet.max_column > 20:
            raise ValueError("Dimensiones de planilla no admitidas.")
        candidates = []
        for i, cells in enumerate(sheet.iter_rows(max_row=min(20, sheet.max_row)), 1):
            columns = {}
            for j, cell in enumerate(cells):
                if cell.value in (None, ""):
                    continue
                field = MAPPING.get(_normal(cell.value))
                if not field or field in columns:
                    break
                columns[field] = j
            else:
                if REQUIRED <= columns.keys():
                    candidates.append((i, columns))
        if len(candidates) != 1:
            raise ValueError("Encabezados no reconocidos: patronal, cédula, fecha e importe son obligatorios.")
        header, columns = candidates[0]
        result, seen = [], set()
        for i, cells in enumerate(sheet.iter_rows(min_row=header+1), header+1):
            if all(c.value in (None, "") for c in cells):
                continue
            try:
                if any(c.data_type == "f" or (j not in columns.values() and c.value not in (None, "")) for j,c in enumerate(cells)):
                    raise ValueError("Fórmula o columna adicional no admitida.")
                values = {field: cells[j].value for field,j in columns.items()}
                patronal = _digits(values["patronal"])
                ci = _digits(values["ci"])
                amount = _amount(values["amount"])
                payment_date = _date(values["date"])
                if payment_date.year != year or payment_date > today:
                    raise ValueError("La fecha de pago debe corresponder al ejercicio y no ser futura.")
                raw_method = values.get("payment")
                if raw_method in (None, ""):
                    if not assume_cash:
                        raise ValueError("Falta forma de pago; confirmá efectivo si corresponde.")
                elif isinstance(raw_method, bool) or _normal(raw_method) not in {"1", "efectivo"}:
                    raise ValueError("Forma de pago no homologada; solo se admite código 1 (Efectivo).")
                key = (patronal, ci)
                if key in seen:
                    raise ValueError("Cédula repetida en esta patronal.")
                seen.add(key)
                result.append(dict(patronal=patronal, ci=ci, amount=amount, payment_date=payment_date))
            except (ValueError, OverflowError) as exc:
                raise ValueError(f"Fila {i}: {exc}") from None
        if not result:
            raise ValueError("La planilla no contiene pagos.")
        return result
    finally:
        book.close()


def import_bonus_drafts(db, company, rows, year, actor):
    """Validate the entire lot before writing, never overwrite or approve."""
    employees = {}
    for e in db.scalars(select(Employee).where(Employee.company_id == company.id)):
        employees.setdefault(str(e.document_number or "").strip(), []).append(e)
    resolved, seen = [], set()
    for row in rows:
        matches = [e for e in employees.get(row["ci"], []) if normalized_patronal(_patronal(db, company, e, "REOP")) == row["patronal"]]
        if len(matches) != 1:
            raise ValueError(f'C.I. {row["ci"]}: no coincide un legajo único de la patronal y empresa seleccionadas.')
        e = matches[0]
        if e.id in seen:
            raise ValueError(f'C.I. {row["ci"]}: legajo repetido.')
        seen.add(e.id)
        existing = db.scalar(select(Aguinaldo.id).where(Aguinaldo.employee_id == e.id, Aguinaldo.year == year))
        calculated = db.scalar(select(CalculationRecord.id).where(
            CalculationRecord.company_id == company.id,
            CalculationRecord.employee_id == e.id,
            CalculationRecord.calculation_type.in_(AGUINALDO_CALC_TYPES),
            func.substr(CalculationRecord.reference_period, 1, 4) == str(year),
            func.lower(func.coalesce(CalculationRecord.status, "")) != "anulado"
        ).limit(1))
        if existing is not None or calculated is not None:
            raise ValueError(f'C.I. {row["ci"]}: ya existe un aguinaldo del ejercicio. Conciliá antes de importar.')
        warning = bool(e.termination_date or (e.status or "").casefold() != "activo")
        resolved.append((row, e, warning))
    ids, warnings = [], 0
    for row, e, warning in resolved:
        notes = "Importación de planilla de aguinaldo; importe informado, base anual no informada. Revisar y aprobar antes de REOP."
        if warning:
            notes += " Verificar egreso y aguinaldo incluido en liquidación final antes de aprobar."
            warnings += 1
        item = Aguinaldo(employee_id=e.id, year=year, calculated_amount=row["amount"],
                         total_remunerations=None, status="Borrador", notes=notes)
        db.add(item)
        db.flush()
        db.add(AguinaldoReceiptDetail(company_id=company.id, employee_id=e.id,
               source_kind="registro", source_id=item.id, payment_method="Efectivo",
               payment_date=row["payment_date"], updated_by=actor))
        ids.append(item.id)
    return ids, warnings
