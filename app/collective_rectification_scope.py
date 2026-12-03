"""Read and verify the archived export before attributing a collective declaration.

The archived file is not proof of acceptance: the caller separately checks
the presentation and official receipt. REOP does not establish the IPS base;
REI does not establish the employee deduction or net.
"""
import csv
from hashlib import sha256
from io import BytesIO, StringIO
from decimal import Decimal
from zipfile import ZipFile
from sqlalchemy import select
from .models import Employee, Company
from .salary_data import object_json
from .reop_ledger import doc_key


def canonical_document(value):
    key=doc_key(value)
    return (key.lstrip("0") or "0") if key.isascii() and key.isdigit() else key


def archive_rows(batch):
    from .storage_service import storage
    from .official_salary_import import REOP_HEADERS
    from openpyxl import load_workbook
    if batch.batch_type!="Importación de salarios" or batch.authority not in {"REOP","REI"}:
        raise ValueError("Lote colectivo sin formato salarial identificado.")
    try:
        content=batch.file_bytes or storage.get(batch.storage_key)
        if not content or len(content)>20*1024*1024 or sha256(content).hexdigest()!=batch.file_sha256:
            raise ValueError("Archivo original no disponible o huella incompatible.")
        if batch.authority=="REOP":
            with ZipFile(BytesIO(content)) as archive:
                if sum(x.file_size for x in archive.infolist())>100*1024*1024:
                    raise ValueError("Archivo original demasiado grande.")
            book=load_workbook(BytesIO(content),read_only=True,data_only=True)
            try:
                iterator=book.active.iter_rows(max_col=32,values_only=True)
                if tuple(next(iterator))!=REOP_HEADERS:
                    raise ValueError("Formato REOP no reconocido.")
                rows=list(iterator)
            finally:
                book.close()
            ci_index=1
        else:
            rows=list(csv.reader(StringIO(content.decode("cp1252")),delimiter="\t"))
            ci_index=2
            if any(len(row)!=11 for row in rows):
                raise ValueError("Formato REI no reconocido.")
        if len(rows)!=batch.item_count or not rows or any(not canonical_document(row[ci_index]) or not canonical_document(row[0]) for row in rows):
            raise ValueError("El contenido no coincide con el lote original.")
        return rows,ci_index
    except Exception as exc:
        raise ValueError("No se pudo verificar el archivo salarial colectivo original.") from exc


def verified_collective_scope(db,batch,item,original):
    """Return the verified file hash if the receipt matches, None if absent.

    An ambiguous identifier or a mismatched amount is never treated as absent.
    """
    from .official_salary_import import _patronal
    if batch.calculation_record_id is not None or batch.company_id!=item.company_id or batch.period!=item.reference_period:
        raise ValueError("Lote colectivo fuera del ámbito del recibo.")
    rows,ci_index=archive_rows(batch)
    worker=db.get(Employee,item.employee_id)
    company=db.get(Company,item.company_id)
    if not worker or not company or worker.company_id!=company.id:
        raise ValueError("Identidad del funcionario no verificada.")
    ci=canonical_document(worker.document_number)
    if not ci:
        raise ValueError("Falta documento del funcionario.")
    matches=[row for row in rows if canonical_document(row[ci_index])==ci]
    if not matches:
        return None
    duplicates=[x for x in db.scalars(select(Employee.document_number).where(Employee.company_id==company.id)) if canonical_document(x)==ci]
    if len(matches)!=1 or len(duplicates)!=1:
        raise ValueError("El documento tiene múltiples coincidencias; requiere conciliación.")
    row=matches[0]
    patronal=canonical_document(_patronal(db,company,worker,batch.authority))
    if not patronal or patronal!=canonical_document(row[0]):
        raise ValueError("La patronal archivada no coincide con el legajo.")
    if object_json(batch.payload_json).get("source_type")!="approved":
        raise ValueError("El lote procede de nómina u origen no identificado; requiere conciliación independiente.")
    def integer(raw):
        if raw is None or raw=="":
            return 0
        number=Decimal(str(raw))
        if not number.is_finite() or number<0 or number!=number.to_integral_value():
            raise ValueError("Importe original inválido.")
        return int(number)
    try:
        if batch.authority=="REOP":
            gross=sum(integer(v) for v in row[9:24])
            ips=integer(row[25])
            net=gross-sum(integer(row[i]) for i in (24,25,26,28,30))
            valid=(gross,ips,net)==(original["gross"],original["ips_employee"],original["net"])
        else:
            month,year=int(batch.period[5:]),int(batch.period[:4])
            valid=(str(row[8])==f"{month}{year}" and integer(row[7])==original["ips_base"] and integer(row[10])==original["gross"])
    except (ArithmeticError,ValueError,IndexError,TypeError):
        valid=False
    if not valid:
        raise ValueError("Los importes declarados no coinciden con el recibo original.")
    return batch.file_sha256
