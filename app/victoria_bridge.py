"""Opt-in read-only connection with the authorized Victoria display."""
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json

from fastapi import Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import func, select

from .models import Aguinaldo, Company, ComplianceEvent, Employee, Vacation
from .monthly_dashboard import build_monthly_dashboard, preferred_work_period
from .period_coverage import current_paraguay_date

ORIGINS = (
    "https://victors-contabilidad-web.vercel.app",
    "https://victors-contabilidad-web-brunoalexandercde-1688.vercel.app",
)
COUNT_KEYS = ("salarios_sin_registro", "salarios_en_revision", "aguinaldos_borrador",
              "vacaciones_programadas", "reop_registros_pendientes", "rei_registros_pendientes")


def collect_summary(db, company_ids, pending_statuses, today):
    ids = list(db.scalars(select(Company.id).where(
        Company.id.in_(company_ids), Company.status == "Activa")))
    period = preferred_work_period(db, ids, today)
    work = build_monthly_dashboard(db, ids, period, today, pending_statuses)
    counts = {
        "salarios_sin_registro": int(work["totals"]["missing"]),
        "salarios_en_revision": int(work["totals"]["review"]),
        "aguinaldos_borrador": int(db.scalar(select(func.count(Aguinaldo.id))
            .join(Employee, Employee.id == Aguinaldo.employee_id)
            .where(Employee.company_id.in_(ids), Aguinaldo.year == today.year,
                   Aguinaldo.status == "Borrador")) or 0),
        "vacaciones_programadas": int(db.scalar(select(func.count(Vacation.id))
            .join(Employee, Employee.id == Vacation.employee_id)
            .where(Employee.company_id.in_(ids), Vacation.start_date >= today,
                   Vacation.start_date < today + timedelta(days=7),
                   Vacation.status.notin_(("Rechazada", "Anulada", "Cancelada")))) or 0),
    }
    for authority in ("REOP", "REI"):
        counts[authority.lower() + "_registros_pendientes"] = int(
            db.scalar(select(func.count(ComplianceEvent.id)).where(
                ComplianceEvent.company_id.in_(ids), ComplianceEvent.authority == authority,
                ComplianceEvent.status.in_(pending_statuses),
                ComplianceEvent.event_date <= work["cutoff"])) or 0)
    return {"schema": 2, "period": period, "generatedAt": datetime.now(UTC).isoformat(),
            "counts": counts}


def register_victoria_bridge(app, *, get_db, require_roles, company_ids_for_user,
                             pending_statuses, secret_key):
    allowed = require_roles("administrador", "contador")
    def scope(request, user):
        raw = f"victoria175:{user.id}:{user.studio_id}:{request.session.get('security_version', 0)}"
        return hmac.new(str(secret_key).encode(), raw.encode(), hashlib.sha256).hexdigest()

    @app.get("/app/victoria-bridge", response_class=HTMLResponse)
    def bridge(request: Request, user=Depends(allowed), db=Depends(get_db)):
        if not user.studio_id:
            raise HTTPException(403, "Estudio no disponible.")
        html = """<!doctype html><html lang="es"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vincular Victoria · DIGIT-LABORAL</title>
<style>body{font:16px system-ui;background:#f0f4f8;color:#15283b;padding:24px}main{max-width:550px;margin:auto;background:white;padding:24px;border-radius:16px}button{padding:12px 18px;font:inherit;border:0;border-radius:8px;background:#173b56;color:white;cursor:pointer}button:disabled{opacity:.45}p{line-height:1.5}</style>
<main><h1>Vincular Victoria</h1><p>Compartir únicamente cantidades agregadas del estudio autenticado. No se enviarán nombres, salarios, cédulas ni credenciales.</p>
<p>La conexión funciona mientras esta pestaña y la sesión estén abiertas. Podés detenerla en cualquier momento.</p>
<p id="state" role="status">Esperando solicitud del panel autorizado…</p>
<button id="allow" disabled>Autorizar conexión</button> <button id="stop" disabled>Desconectar</button></main>
<script>
const origins=__ORIGINS__,binding=__BINDING__,state=document.getElementById('state'),allow=document.getElementById('allow'),stop=document.getElementById('stop');
let origin=null,nonce=null,enabled=false,busy=false,timer=null;
const send=(type,payload)=>{if(origin&&window.opener&&!window.opener.closed)window.opener.postMessage({type,nonce,...payload},origin)};
function end(message,notify=true){enabled=false;clearInterval(timer);allow.disabled=!origin;stop.disabled=true;state.textContent=message;if(notify)send('digit175-disconnected',{});}
window.addEventListener('message',e=>{if(e.source!==window.opener||!origins.includes(e.origin)||e.data?.type!=='digit175-hello'||!/^[0-9a-f]{64}$/.test(e.data.nonce||''))return;
if(origin&&(origin!==e.origin||nonce!==e.data.nonce))return;origin=e.origin;nonce=e.data.nonce;if(!enabled){allow.disabled=false;state.textContent='Panel identificado: '+origin+'. Autorizá únicamente si reconocés la pantalla.';}send('digit175-ready',{});});
async function poll(){if(!enabled||busy)return;if(!window.opener||window.opener.closed){end('Panel cerrado.',false);return;}busy=true;
try{const res=await fetch('/api/victoria/summary',{headers:{'X-Victoria-Scope':binding,Accept:'application/json'},credentials:'same-origin',cache:'no-store',redirect:'error'});
if(!res.ok)throw Error();const payload=await res.json();if(!enabled)return;send('digit175-summary',{summary:payload});state.textContent='Conexión activa · '+new Date().toLocaleTimeString('es-PY')+'. Próxima consulta en cinco minutos.';}
catch{end('Sesión o consulta no disponible. Volvé a autorizar cuando corresponda.');}finally{busy=false;}}
allow.onclick=()=>{if(!origin||enabled)return;enabled=true;allow.disabled=true;stop.disabled=false;state.textContent='Consultando indicadores…';void poll();timer=setInterval(poll,300000);};
stop.onclick=()=>end('Conexión detenida.');
window.addEventListener('pagehide',()=>send('digit175-disconnected',{}));
</script></html>"""
        html = html.replace("__ORIGINS__", json.dumps(ORIGINS)).replace("__BINDING__", json.dumps(scope(request, user)))
        return HTMLResponse(html, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    @app.get("/api/victoria/summary")
    def summary(request: Request, user=Depends(allowed), db=Depends(get_db)):
        provided = request.headers.get("X-Victoria-Scope", "")
        if not user.studio_id or not hmac.compare_digest(provided, scope(request, user)):
            raise HTTPException(403, "Vinculación no válida.")
        return JSONResponse(collect_summary(db, company_ids_for_user(db, user), pending_statuses,
                                            current_paraguay_date()),
                            headers={"Cache-Control": "no-store", "Vary": "Cookie"})
