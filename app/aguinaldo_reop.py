"""Prepare documented annual bonus payments for the REOP aguinaldo workflow.

No submission or external validation is inferred from this read-only view.
"""
from collections import Counter
from datetime import date
from sqlalchemy import select, func
import re
import unicodedata

from .models import Aguinaldo, AguinaldoReceiptDetail, CalculationRecord, Employee
from .aguinaldo_receipt_service import AGUINALDO_CALC_TYPES, receipt_model
from .official_salary_import import _patronal


def normalized_patronal(value):
    """Accept numeric patronales with conventional thousands separators only."""
    value = str(value or "").strip()
    if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{3})+", value):
        return value.replace(".", "")
    return value


def bonus_data_sheet(workbook):
    """Accept the first data sheet and an optional payment-code guide.

    Never silently skip a second payroll worksheet. Preserve the original
    workbook and guide when exporting.
    """
    sheets = workbook.worksheets
    if len(sheets) == 1:
        return sheets[0]
    if len(sheets) != 2:
        raise ValueError("Modelo no reconocido: se admite una hoja de datos y una guía de pago.")
    guide = sheets[1]
    if not guide.max_row or not guide.max_column or guide.max_row > 200 or guide.max_column > 30:
        raise ValueError("Dimensiones de la guía de pago no admitidas.")
    def normalize(value):
        raw = unicodedata.normalize("NFKD", str(value or "").casefold())
        return " ".join(re.sub(r"[^a-z0-9]+", " ", "".join(
            c for c in raw if not unicodedata.combining(c))).split())
    text = []
    for row in guide.iter_rows():
        if any(cell.data_type == "f" for cell in row):
            raise ValueError("La guía de pago contiene fórmulas no admitidas.")
        labels = [normalize(cell.value) for cell in row if cell.value not in (None, "")]
        if (any(re.search(r"\b(ci|cedula|documento)\b", label) for label in labels)
                and any("fecha" in label for label in labels)
                and any(re.search(r"\b(monto|importe|aguinaldo)\b", label) for label in labels)):
            raise ValueError("La segunda hoja contiene otro encabezado de pagos; separá los lotes.")
        text.extend(labels)
    combined = " ".join([normalize(guide.title), *text])
    if "efectivo" not in combined or not re.search(r"\b(forma|medio|codigo|guia|tipo|pago)\b", combined):
        raise ValueError("La segunda hoja no se reconoce como guía de formas de pago.")
    return sheets[0]


def prepare_rows(db, company, year, today, employee_id=None):
    annual = select(Aguinaldo, Employee).join(Employee, Employee.id == Aguinaldo.employee_id).where(
        Employee.company_id == company.id, Aguinaldo.year == year)
    calc = select(CalculationRecord, Employee).join(Employee, Employee.id == CalculationRecord.employee_id).where(
        Employee.company_id == company.id, CalculationRecord.company_id == company.id,
        CalculationRecord.calculation_type.in_(AGUINALDO_CALC_TYPES),
        func.substr(CalculationRecord.reference_period, 1, 4) == str(year))
    if employee_id is not None:
        annual = annual.where(Employee.id == employee_id)
        calc = calc.where(Employee.id == employee_id)
    records = [(kind, item, employee) for kind, query in (("registro", annual), ("calculo", calc))
               for item, employee in db.execute(query) if (item.status or "").lower() != "anulado"]
    payments = {(p.source_kind,p.source_id,p.employee_id):p for p in db.scalars(
        select(AguinaldoReceiptDetail).where(AguinaldoReceiptDetail.company_id == company.id))}
    approved = Counter(employee.id for _,item,employee in records if item.status in {"Aprobado","Pagado"})
    rows = []
    for kind,item,employee in records:
        detail = payments.get((kind,item.id,employee.id))
        model = receipt_model(item, employee, company, kind, detail)
        patronal = normalized_patronal(_patronal(db, company, employee, "REOP"))
        ci = str(employee.document_number or "").strip()
        issues = []
        if model["status"] not in {"Aprobado","Pagado"}:
            issues.append("Liquidación no aprobada")
        if approved[employee.id] > 1:
            issues.append("Más de un aguinaldo aprobado del ejercicio; conciliar")
        if not re.fullmatch(r"[0-9]{1,20}",patronal):
            issues.append("Patronal REOP no válida")
        if not re.fullmatch(r"[0-9]+",ci):
            issues.append("Verificar documento del trabajador")
        if model["amount"] <= 0:
            issues.append("Importe no positivo")
        if not model["has_payment_data"] or model["payment_date"] > today:
            issues.append("Falta fecha y forma de pago reales")
        rows.append({**model,"patronal":patronal,"issues":issues})
    # Also reject repeated CI in different legajos of the same patronal/year.
    identities = Counter((r["patronal"],r["employee_ci"]) for r in rows if r["status"] in {"Aprobado","Pagado"})
    for row in rows:
        if not row["issues"] and identities[(row["patronal"],row["employee_ci"])]>1:
            row["issues"].append("Documento repetido en la misma patronal")
        row["ready"] = not row["issues"]
    # Only imported, unambiguous active-worker drafts are eligible for bulk
    # approval. Exits/reentries require a separate review of final settlements.
    from .models import EmploymentPeriod
    worker_ids = {employee.id for _, _, employee in records}
    closed_ids = set(db.scalars(select(EmploymentPeriod.employee_id).where(
        EmploymentPeriod.employee_id.in_(worker_ids),
        EmploymentPeriod.termination_date >= date(year, 1, 1),
        EmploymentPeriod.termination_date <= date(year, 12, 31),
    ))) if worker_ids else set()
    workers = {employee.id: employee for _, _, employee in records}
    record_counts = Counter(row["employee_id"] for row in rows)
    identity_counts = Counter((row["patronal"], row["employee_ci"]) for row in rows)
    for row in rows:
        worker = workers[row["employee_id"]]
        row["batch_approvable"] = bool(
            row["source_kind"] == "registro" and row["status"] == "Borrador"
            and row["notes"].startswith("Importación de planilla de aguinaldo;")
            and row["issues"] == ["Liquidación no aprobada"]
            and row["payment_method"] == "Efectivo"
            and row["payment_date"] and row["payment_date"].year == year
            and worker.status == "Activo" and not worker.termination_date
            and worker.id not in closed_ids and worker.admission_date
            and worker.admission_date <= row["payment_date"]
            and record_counts[worker.id] == 1
            and identity_counts[(row["patronal"], row["employee_ci"])] == 1
        )
    return sorted(rows,key=lambda r:(r["patronal"],r["employee_name"],r["source_kind"],r["id"]))


# A template must be provided by the operator. Do not invent the official
# column order, codes, additional fields or worksheet name.
def fill_template(raw, rows, patronal, year):
    import io
    import unicodedata
    import zipfile
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    def normal(value):
        text=unicodedata.normalize("NFKD",str(value or "").lower())
        return " ".join(re.sub(r"[^a-z0-9]+"," ","".join(c for c in text if not unicodedata.combining(c))).split())

    aliases={
        "ci": {"ci","nro ci","numero ci","cedula","nro cedula","numero de cedula","cedula de identidad","nro documento","numero de documento"},
        "date": {"fecha pago","fecha de pago","fecha del pago"},
        "amount": {"monto","importe","monto gs","importe gs","monto aguinaldo","importe aguinaldo","aguinaldo","monto de aguinaldo","importe de aguinaldo","monto pagado"},
        "patronal": {"numero patronal","nro patronal","patronal"},
        "year": {"ano","ejercicio","periodo","ano del periodo"},
        "name": {"empleado","trabajador","nombre y apellido","nombres y apellidos"},
        "payment": {"forma de pago","medio de pago","forma pago","medio pago"},
    }
    mapping={alias:key for key,labels in aliases.items() for alias in labels}
    if not rows or not all(r["ready"] and r["patronal"]==patronal for r in rows):
        raise ValueError("No hay registros listos de esta patronal.")
    if len(raw)>2_000_000 or not raw:
        raise ValueError("Usá una plantilla XLSX de hasta 2 MB.")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(i.file_size for i in archive.infolist())>20_000_000 or any(
                "vbaProject" in i.filename or "externalLinks/" in i.filename for i in archive.infolist()):
                raise ValueError("La plantilla contiene componentes no admitidos.")
        workbook=load_workbook(io.BytesIO(raw),keep_links=False)
    except (zipfile.BadZipFile,InvalidFileException,KeyError,OSError) as exc:
        raise ValueError("No se pudo leer la plantilla XLSX.") from exc
    sheet=bonus_data_sheet(workbook)
    if sheet.max_column>50 or sheet.max_row>10000:
        raise ValueError("Dimensiones de plantilla no admitidas.")
    candidates=[]
    for cells in sheet.iter_rows(max_row=min(20,sheet.max_row)):
        columns={}
        unknown=False
        for cell in cells:
            if cell.value in (None,""):
                continue
            field=mapping.get(normal(cell.value))
            if not field or field in columns:
                unknown=True
                break
            columns[field]=cell.column
        if not unknown and {"ci","date","amount"} <= columns.keys():
            candidates.append((cells[0].row,columns))
    if len(candidates)!=1:
        raise ValueError("Encabezados no reconocidos. Usá el modelo oficial vacío; no se adivinan columnas ni códigos.")
    header, columns=candidates[0]
    if any(cell.value not in (None,"") for row in sheet.iter_rows(min_row=header+1) for cell in row):
        raise ValueError("La plantilla contiene datos. Usá una copia vacía para no mezclar pagos.")
    for i,row in enumerate(rows,header+1):
        values={"ci":row["employee_ci"],"date":row["payment_date"],"amount":row["amount"],
                "patronal":patronal,"year":year,"name":row["employee_name"]}
        if "payment" in columns:
            if row.get("payment_method") != "Efectivo":
                raise ValueError("Código REOP de forma de pago no homologado; revisá el medio antes de exportar.")
            values["payment"] = 1
        for field,col in columns.items():
            cell=sheet.cell(i,col)
            cell.value=values[field]
            if field in {"ci","patronal","name"}:
                cell.data_type="s"
            elif field=="date":
                cell.number_format="dd/mm/yyyy"
    workbook.active = 0
    output=io.BytesIO()
    workbook.save(output)
    return output.getvalue()
