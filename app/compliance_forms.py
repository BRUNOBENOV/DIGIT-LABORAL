"""Allowed fields for internal communications, shared by forms and export gates."""
from datetime import date
import json
import re

from fastapi import HTTPException, Request

from .compliance_deadlines import IPS_DAYS, SETTLEMENT

ESTABLISHMENTS = {"Guardería", "Sala de lactancia"}
# Key, label, input kind or enumerated values. No diagnoses or medical documents
# are collected here. References point to the employer's restricted records.
END = ("fin", "Fecha de término", "date")
RECEIPT = ("recibo", "Referencia del recibo", "text")
MONEY = ("importe", "Importe abonado (Gs.)", "number")
REASON = ("motivo", "Motivo", "text")
ZONE = ("zona", "Zona del movimiento", ["Urbana", "Rural"])
NOTICE = ("notificacion", "Referencia de la notificación", "text")
REOP_FIELDS = {
    "Entrada": [],
    "Salida": [REASON],
    "Amonestación": [REASON, NOTICE],
    "Apercibimiento": [REASON, NOTICE],
    "Suspensión": [END, REASON, NOTICE],
    "Accidente laboral": [
        ("hora", "Hora del accidente", "time"), ("lugar", "Lugar", "text"),
        ("declaracion", "Referencia de la declaración jurada firmada", "text"),
    ],
    "Abandono": [("ultimo_dia", "Último día trabajado", "date"), REASON],
    "Ausencia": [END, ("justificacion", "Clasificación", ["Justificada", "Injustificada"])],
    "Permiso": [END, ("tipo_permiso", "Tipo de permiso o licencia", "text"),
                ("duracion", "Duración en días u horas", "text")],
    "Preaviso": [END, ("iniciador", "Quién dio el preaviso", ["Empleador", "Trabajador"]), NOTICE],
    "Vacaciones": [END, ("periodo", "Período de vacaciones", "text"),
                   ("aviso", "Fecha de comunicación al trabajador", "date"), MONEY, RECEIPT],
    "Enfermedad profesional": [
        ("certificado", "Fecha del certificado médico", "date"),
        ("respaldo", "Referencia del certificado, sin diagnóstico", "text"),
        ("cotejo", "Información médica para completar en REOP", ["Documentación revisada"]),
    ],
    "Guardería": [("modalidad", "Modalidad", ["En el establecimiento", "Tercerizada", "Subsidio económico"]),
                  ("respaldo", "Referencia del respaldo de habilitación o convenio", "text")],
    "Sala de lactancia": [("respaldo", "Referencia de la habilitación del MSPBS", "text")],
    "Aguinaldo": [("pago", "Fecha de pago", "date"), MONEY, RECEIPT],
    "Liquidación salarial": [("medio", "Forma de pago", "text"), MONEY, RECEIPT],
    SETTLEMENT: [("salario", "Salario (Gs.)", "number"), ("antiguedad", "Antigüedad reconocida", "text"),
                 ("rubros", "Haberes y beneficios desglosados", "text"),
                 ("descuentos", "Descuentos o sin descuentos", "text"), MONEY, RECEIPT],
}
REI_FIELDS = {
    "Entrada": [ZONE], "Salida": [ZONE, REASON],
    "Reposo": [END, ("respaldo", "Referencia del reposo", "text")],
    "Declaración salarial": [],
    "Aportes": [("planilla", "Tipo o zona de planilla", list(IPS_DAYS))],
}
SCHEMAS = {"REOP": REOP_FIELDS, "REI": REI_FIELDS}

# The order and collective labels follow the REOP menu. Keep movements
# separate from its 13 communications and retain the existing stored types.
COMMUNICATION_GROUPS = {
    "REOP": {
        "sanciones": ("Sanciones disciplinarias", ("Amonestación", "Apercibimiento", "Suspensión")),
        "accidentes": ("Accidentes laborales", ("Accidente laboral",)),
        "abandono": ("Abandono", ("Abandono",)),
        "ausencias": ("Ausencias", ("Ausencia",)),
        "permisos": ("Permisos", ("Permiso",)),
        "preavisos": ("Preavisos", ("Preaviso",)),
        "vacaciones": ("Vacaciones", ("Vacaciones",)),
        "enfermedades": ("Enfermedades profesionales", ("Enfermedad profesional",)),
        "aguinaldo": ("Aguinaldo", ("Aguinaldo",)),
        "guarderias": ("Guarderías", ("Guardería",)),
        "lactancia": ("Sala de lactancia", ("Sala de lactancia",)),
        "salario": ("Liquidación de salario", ("Liquidación salarial",)),
        "liquidacion-final": (SETTLEMENT, (SETTLEMENT,)),
        "entrada": ("Entrada", ("Entrada",)),
        "salida": ("Salida", ("Salida",)),
    },
    "REI": {
        "entrada": ("Entrada", ("Entrada",)),
        "salida": ("Salida", ("Salida",)),
        "reposo": ("Reposo", ("Reposo",)),
        "declaracion": ("Declaración salarial", ("Declaración salarial",)),
        "aportes": ("Aportes", ("Aportes",)),
    },
}

HELP = {
    "Accidente laboral": "Describí el hecho en Datos complementarios. Prepará el formulario firmado del MTESS.",
    "Abandono": "Usá la fecha de salida. Registrar esta comunicación no cambia el estado del legajo.",
    "Enfermedad profesional": "Usá la fecha de diagnóstico. Verificá en el certificado las fechas, el prestador, la exposición y los datos clínicos. Ingresá los detalles médicos únicamente en REOP.",
    "Guardería": "Usá la fecha de habilitación. Es una comunicación del establecimiento.",
    "Sala de lactancia": "Usá la fecha de habilitación. Es una comunicación del establecimiento.",
    "Liquidación salarial": "Indicá una fecha del período liquidado. Para el Excel oficial, usá Preparar salarios REOP.",
    SETTLEMENT: "Usá la fecha de liquidación. Podés seleccionar un legajo desvinculado. El PDF y el QR se cotejan en la liquidación guardada.",
    "Aportes": "Usá una fecha del período aportado. Verificá el calendario de pago del IPS.",
    "Declaración salarial": "Cargá la fecha límite confirmada en REI. La declaración y el pago de aportes son trámites distintos.",
    "Vacaciones": "Usá la fecha de inicio. Completá en las observaciones la solicitud del trabajador, cuando corresponda.",
    "Aguinaldo": "Usá una fecha del ejercicio del aguinaldo anual. El Excel se prepara en Preparar aguinaldos REOP.",
}


async def supplemental_form(request: Request):
    form = await request.form()
    return {key[3:]: value for key, value in form.items() if key.startswith("cf_") and isinstance(value, str)}


def field_values(authority, kind, start, incoming, previous=None):
    fields = {}
    old = previous if isinstance(previous, dict) else {}
    for key, label, widget in SCHEMAS[authority][kind]:
        value = str(incoming.get(key, old.get(key, "")) or "").strip()
        if not value:
            continue
        if len(value) > 300 or any(ord(c) < 32 for c in value):
            raise HTTPException(422, f"Revisá el campo «{label}» (máximo 300 caracteres).")
        if isinstance(widget, list) and value not in widget:
            raise HTTPException(422, f"Elegí una opción válida en «{label}».")
        if widget == "date":
            try:
                day = date.fromisoformat(value)
            except ValueError:
                raise HTTPException(422, f"Revisá la fecha de «{label}».") from None
            if key == "fin" and day < start:
                raise HTTPException(422, "La fecha de término debe ser igual o posterior al inicio.")
            if key in {"ultimo_dia", "aviso"} and day > start:
                raise HTTPException(422, f"«{label}» no puede ser posterior al evento.")
            value = day.isoformat()
        if widget == "time" and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise HTTPException(422, "Revisá la hora del accidente.")
        if widget == "number" and not re.fullmatch(r"[1-9][0-9]{0,14}", value):
            raise HTTPException(422, f"«{label}» debe ser un importe entero positivo sin separadores.")
        fields[key] = value
    return fields


def worker_issue(kind, worker, company_id):
    if kind in ESTABLISHMENTS:
        return "Este trámite corresponde al establecimiento." if worker is not None else ""
    if worker is None or worker.company_id != company_id:
        return "Seleccioná un funcionario de la empresa."
    if not (worker.document_number or "").strip():
        return "Falta el documento del funcionario."
    return ""


def event_schema(event, data):
    if event.event_type == "Permiso" and (event.source_key or "").endswith(":reop-permission"):
        return []
    return SCHEMAS.get(event.authority, {}).get(event.event_type, [])


def stored_fields(event, data):
    values = data.get("fields")
    fields = dict(values) if isinstance(values, dict) else {}
    if event.event_type == "Vacaciones" and data.get("vacation_id"):
        for key, name in (("fin", "end_date"), ("periodo", "period_year"), ("importe", "paid_amount")):
            if data.get(name):
                fields.setdefault(key, str(data[name]))
    if event.event_type == "Aguinaldo" and data.get("aguinaldo_id") and data.get("amount"):
        fields.setdefault("importe", str(data["amount"]))
    return fields


def validation_issue(event, worker):
    kind = event.event_type
    if kind not in SCHEMAS.get(event.authority, {}):
        return "Revisá el tipo de comunicación."
    issue = worker_issue(kind, worker, event.company_id)
    if issue:
        return issue
    if event.due_date and event.due_date < event.event_date:
        return "La fecha límite es anterior al evento."
    try:
        data = json.loads(event.payload_json or "{}")
    except (ValueError, TypeError):
        data = None
    if not isinstance(data, dict):
        return "Revisá los datos guardados."
    try:
        values = field_values(event.authority, kind, event.event_date, stored_fields(event, data))
    except HTTPException as exc:
        return exc.detail
    missing = [label for key, label, _ in event_schema(event, data) if not values.get(key)]
    if kind == "Accidente laboral" and not str(data.get("detail") or "").strip():
        missing.append("Descripción del accidente")
    if event.authority == "REI" and kind == "Declaración salarial" and not event.due_date:
        missing.append("Fecha límite confirmada en REI")
    return "Completá «" + "», «".join(missing) + "»." if missing else ""
