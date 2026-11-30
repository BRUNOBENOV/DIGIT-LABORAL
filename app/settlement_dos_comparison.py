"""Compare only the same employee and exact employment dates; no assumed historical net."""
from decimal import Decimal, InvalidOperation
from sqlalchemy import select
from .models import EmployeeEvent
from .legacy_liq_import import EVENT_TYPE, liq_event_data

KEYS={"AGUINA":"Aguinaldo","CAUSAD":"Vacaciones causadas","PROPOR":"Vacaciones proporcionales","PREAVI":"Preaviso","INDEMN":"Indemnización"}

def compare(db,employee,data,result):
    if not employee or data.get("kind")!="settlement":
        return None
    from datetime import date
    try: end=date.fromisoformat(data.get("end_date",""))
    except (ValueError,TypeError): return None
    candidates=[]
    for event in db.scalars(select(EmployeeEvent).where(EmployeeEvent.employee_id==employee.id,
            EmployeeEvent.event_type==EVENT_TYPE,EmployeeEvent.effective_date==end)):
        raw=liq_event_data(event) or {}
        if raw.get("admission")==data.get("start_date") and raw.get("departure")==data.get("end_date"):
            candidates.append((event.id,raw))
    if len(candidates)!=1:
        return {"status":"multiple" if candidates else "missing","rows":[]}
    eid,raw=candidates[0]
    rows=[]
    for key,label in KEYS.items():
        value=(raw.get("values") or {}).get(key)
        try:
            old=Decimal(str(value))
            if not old.is_finite(): continue
        except (InvalidOperation,TypeError,ValueError): continue
        def matches(name):
            if key=="AGUINA": return name=="Aguinaldo devengado"
            if key=="CAUSAD": return name.startswith("Vacaciones pendientes")
            if key=="PROPOR": return name=="Vacaciones proporcionales"
            if key=="PREAVI": return name.startswith("Indemnización por preaviso")
            return name.startswith("Indemnización ") and not name.startswith("Indemnización por preaviso")
        new=sum(r["amount"] for r in result["earnings"] if matches(r["label"]))
        rows.append(dict(label=label,dos=str(old),digit=new,difference=str(Decimal(new)-old)))
    return {"status":"matched","event_id":eid,"rows":rows,"warnings":raw.get("warnings",[])}
