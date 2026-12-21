(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const root = $("salary-work");
  if (!root) return;
  // These forms use fetch. Prevent the global navigation handler from locking the next submission.
  root.addEventListener("submit", event => event.preventDefault(), true);
  const supervisor = root.dataset.supervisor === "yes";
  const form = $("saForm"), panel = $("saPanel"), editor = $("saEditor"), confirm = $("saConfirm");
  const labels = {new:"Nuevo", update:"Recalcular borrador", draft:"Borrador", review:"Revisar",
    existing:"Ya registrado", approved:"Aprobado", protected:"Protegido"};
  const money = n => n == null ? "—" : "Gs. " + Number(n).toLocaleString("es-PY");
  const sum = (rows,key) => rows.reduce((a,r) => a+(r[key]||0),0);
  const make = (tag,value,cls="") => {
    const e = document.createElement(tag);
    if (value != null) e.textContent=value;
    if (cls) e.className=cls;
    return e;
  };
  const hint = s => make("span",s,"sa-caption");
  const link = (url,text) => {const e=make("a",text);e.href=url;return e;};
  const button = (text,fn) => {const e=make("button",text,"sa-link");e.type="button";e.addEventListener("click",fn);return e;};
  const summary = (k,v) => {
    const e=make("div",null,"sa-sum");e.append(make("span",k),make("b",v));return e;
  };
  const note = (message,tone="info") => {
    $("saMessage").hidden=!message;
    $("saMessage").dataset.tone=tone;
    $("saMessage").textContent=message;
  };
  const chosen = new Set();
  let state=null, edits={}, busy=false, editing=null, action="", query="", page=1;
  const mode=r=>r.status==="new"||r.status==="update"?"save":
    r.status==="draft"&&supervisor&&state.can_approve?"approve":"";
  const selected=()=>state.rows.filter(r=>chosen.has(r.id));
  const matches=r=>{
    const f=$("saFilter").value;
    return f==="all"||f===r.status||(f==="review"&&["protected","existing"].includes(r.status))||
      (f==="new"&&r.status==="update");
  };
  function invalidate(){
    state=null;chosen.clear();edits={};page=1;query="";
    $("saSearch").value="";$("saFilter").value="all";
    panel.hidden=true;$("saIntro").hidden=false;note("");
  }
  function mark(){
    const entries=selected(), current=entries.length?mode(entries[0]):"";
    const visible=state.rows.filter(matches);
    $("saSelection").textContent=entries.length?entries.length+" de "+visible.length+" en esta vista":"Sin selección";
    $("saTotal").textContent=entries.length?money(sum(entries,"net")):"";
    $("saSave").disabled=!entries.length;
    $("saSave").textContent=current==="approve"?"Revisar aprobación":"Revisar borradores";
    $("saClear").hidden=!entries.length;
    $("saChoose").hidden=!visible.some(r=>mode(r)==="save");
    $("saChooseDraft").hidden=!visible.some(r=>mode(r)==="approve");
    $("saBar").hidden=$("saChoose").hidden&&$("saChooseDraft").hidden;
    for(const c of $("saRows").querySelectorAll("input[data-pick]")){
      c.checked=chosen.has(Number(c.dataset.pick));
      c.closest("article").dataset.selected=String(c.checked);
      c.disabled=Boolean(current&&c.dataset.mode!==current);
    }
  }
  function choose(which){
    chosen.clear();
    for(const r of state.rows)if(matches(r)&&which&&mode(r)===which)chosen.add(r.id);
    mark();
  }
  function edit(r){
    editing=r.id;
    const f=$("saEditForm");f.reset();
    $("saEditTitle").textContent=r.name;
    $("saEditHint").textContent=(r.extra&&Number(r.extra)?r.extra+" horas extra registradas. Clasificá las horas. ":"")+
      (r.daily?"Confirmá el jornal pactado y la asistencia registrada.":"Si completás la asistencia, ingresá jornadas y horas juntas.")+
      " Los cambios se aplican solo a este mes.";
    $("saEntry").hidden=$("saEvidence").hidden=!r.entry;
    if(r.entry){
      $("saEditHint").textContent="Ingreso el "+r.entry.split("-").reverse().join("/")+". Confirmá la asistencia real, los días remunerados (hasta "+r.maximum_paid+") y el documento de respaldo.";
      f.elements.entry_paid.placeholder="Máximo "+r.maximum_paid;
    }
    $("saDaily").hidden=!r.daily;
    for(const control of f.querySelectorAll("[name]")){
      const k=control.name;
      control.disabled=(!r.entry&&k.startsWith("entry_"))||(k==="daily_rate"&&!r.daily)||(r.daily&&["days_worked","hours_worked"].includes(k))||
        (!r.contributor&&["ips_regime","ips_reason"].includes(k));
      if(r.options[k]!=null)control.value=r.options[k];
    }
    f.elements.days_worked.placeholder=String(r.proposed_days??"");
    f.elements.hours_worked.placeholder=String(r.proposed_hours??"");
    editor.showModal();
  }
  function renderRow(r){
    const article=make("article",null,"sa-row");article.dataset.status=r.status;
    const worker=make("div"), days=make("div"), amounts=make("div"), net=make("div"), actions=make("div");
    const name=make("strong",r.name);
    if(mode(r)){
      const label=make("label",null,"sa-check"), c=make("input");
      c.type="checkbox";c.dataset.pick=r.id;c.dataset.mode=mode(r);
      c.addEventListener("change",()=>{if(c.checked)chosen.add(r.id);else chosen.delete(r.id);mark();});
      label.append(c,name);worker.append(label);
    }else worker.append(name);
    worker.append(hint((r.code!=null?"Leg. "+r.code+" · ":"")+"CI "+r.document));
    if(r.entry)worker.append(hint("Ingreso "+r.entry.split("-").reverse().join("/")));
    if(r.regime)worker.append(hint(r.regime));
    if(r.events?.length)worker.append(hint(r.events.join(" · ")));
    if(r.paid!=null){
      days.dataset.field="Asistencia";
      days.append(make("b",r.paid+" días pagos"),hint(r.days+" jornadas · "+r.hours+" h"),hint(r.attendance));
      if(r.unpaid)days.append(hint(r.unpaid+" días sin goce"));
      if(r.leave)days.append(hint(r.leave+" días con goce"));
    }else if(!Number(r.extra))days.hidden=true;
    if(Number(r.extra))days.append(hint(r.extra+" h extra registradas"));
    if(r.gross!=null){
      amounts.dataset.field="Haberes y descuentos";
      amounts.append(make("b",money(r.gross)),hint("Descuentos "+money(r.discounts)));
      if(r.advances)amounts.append(hint("Anticipos "+money(r.advances)));
      if(r.vacation)amounts.append(hint("Vacaciones a cuenta "+money(r.vacation)));
      const breakdown=make("details");breakdown.append(make("summary","Ver desglose"));
      for(const a of [...r.earnings,...r.deductions])breakdown.append(hint(a.label+" · "+money(a.amount)));
      breakdown.append(hint("IPS patronal · "+money(r.employer)));
      amounts.append(breakdown);
    }else amounts.hidden=true;
    net.dataset.field="Neto";
    net.append(make("strong",money(r.net??r.original_net)));
    if(r.method)net.append(hint(r.method));
    if(r.net!=null&&r.previous!=null){
      const diff=r.net-r.previous;
      net.append(hint(diff===0?"Igual al mes anterior":(diff>0?"+ ":"− ")+money(Math.abs(diff))+" vs. "+state.previous));
    }else if(r.net!=null)net.append(hint("Sin referencia anterior"));
    if(r.status==="update")net.append(hint("Borrador anterior "+money(r.original_net)));
    if(r.net==null&&r.original_net==null)net.hidden=true;
    actions.append(make("span",labels[r.status],"sa-label"));
    for(const issue of r.issues)actions.append(hint(issue));
    if(r.warnings?.length){
      const details=make("details");details.append(make("summary","Observaciones ("+r.warnings.length+")"));
      for(const msg of r.warnings)details.append(hint(msg));
      actions.append(details);
    }
    const links=make("div",null,"sa-links-row");
    if(r.editable)links.append(button("Ajustar",()=>edit(r)));
    if(r.can_open)links.append(link("/app/liquidaciones/"+r.record,"Ver #"+r.record));
    if(r.status==="review"||r.status==="protected"){
      links.append(link("/app/employees/"+r.id,"Legajo"),
        link($("saSingle").href+"&employee_id="+r.id,"Individual"));
    }
    actions.append(links);
    article.append(worker,days,amounts,net,actions);
    return article;
  }
  function render(){
    const rows=state.rows.filter(matches);
    $("saRows").replaceChildren(...rows.map(renderRow));
    $("saEmpty").hidden=rows.length>0;
    $("saNew").textContent=rows.filter(r=>mode(r)==="save").length;
    $("saReview").textContent=rows.filter(r=>["review","existing","protected"].includes(r.status)).length;
    $("saDrafts").textContent=rows.filter(r=>r.status==="draft").length;
    $("saScope").textContent="Neto de esta vista";
    $("saNet").textContent=money(sum(rows,"net"));
    $("saRange").textContent=state.pages===1?rows.length+" de "+state.count:"Página "+page+" de "+state.pages;
    $("saPrev").hidden=page<=1;$("saNext").hidden=page>=state.pages;
    mark();
  }
  function show(){
    const id=state.company_id,period=state.period,args="company_id="+id+"&period="+period;
    $("saIntro").hidden=true;panel.hidden=false;
    $("saTitle").textContent=state.company+" · "+period;
    $("saCount").textContent=state.approved+" de "+state.count+" aprobados"+(query?" en la búsqueda":"");
    $("saProgress").style.width=(state.count?100*state.approved/state.count:0)+"%";
    const issues=[...state.guards];
    if(!state.can_approve)issues.push("Mes en curso. Podés preparar borradores y revisar la asistencia al terminar el mes.");
    if(!supervisor)issues.push("La aprobación corresponde al contador o administrador.");
    $("saLocks").hidden=!issues.length;$("saLocks").textContent=issues.join(" · ");
    $("saSingle").href="/app/liquidaciones?tipo=salary&company_id="+id+"&month="+period;
    const links=$("saLinks");links.replaceChildren();
    links.append(link("/app/reports/liquidaciones-salarios?"+args,"Historial"));
    if(state.payroll_id)links.append(link("/app/payrolls/"+state.payroll_id,"Abrir nómina"));
    else if(state.can_consolidate&&state.can_approve&&supervisor)links.append(button("Crear nómina de aprobados",()=>review("payroll")));
    else links.append(link("/app/payrolls?"+args,"Nóminas"));
    if(state.all_approved&&state.total<=500)links.append(link("/app/reports/liquidaciones-salarios/recibos.zip?"+args,"Recibos ZIP"));
    if(supervisor)for(const key of ["REOP","REI"])links.append(link("/app/compliance/salary-import?"+args+"&authority="+key+"&source_type=approved&payment_code=auto","Validar "+key));
    history.replaceState(null,"",form.action+"?"+args);
    render();
  }
  function review(which){
    action=which;
    const rows=selected(), approve=action==="approve", payroll=action==="payroll";
    if(!payroll&&!rows.length)return;
    $("saAck").checked=false;$("saCommit").disabled=false;
    $("saConfirmPeriod").textContent=state.company+" · "+state.period;
    $("saConfirmTitle").textContent=payroll?"Consolidar la nómina":approve?"Aprobar salarios":"Guardar borradores";
    $("saSummary").replaceChildren();$("saSelectedList").replaceChildren();
    if(payroll)$("saSummary").append(summary("Neto de toda la empresa",money(state.payroll_net)));
    if(!payroll){
      for(const [k,name] of [["gross","Haberes"],["ips","IPS obrero incluido en descuentos"],["discounts","Descuentos"],["net","Neto total"]])
        $("saSummary").append(summary(name,money(sum(rows,k))));
      for(const r of rows)$("saSelectedList").append(summary(r.name+(r.status==="update"?" · sustituye #"+r.record:""),money(r.net)));
    }
    $("saConfirmHint").textContent=payroll?"Se crea una nómina en borrador con los salarios aprobados de los "+state.total+" funcionarios. No se emite un segundo pago.":
      approve?"Se aprobarán "+rows.length+" salarios. Esto habilita su uso en recibos y exportaciones. No se realizan pagos ni presentaciones.":
      "Se guardará la selección en borrador. Los borradores sustituidos quedan en el historial. No se aprueba ni se paga ningún salario.";
    $("saAckLabel").textContent=payroll?"Revisé la empresa, el mes y los salarios aprobados.":approve?
      "Verifiqué las jornadas y horas reales, los haberes, los descuentos y el régimen IPS de cada funcionario.":"Revisé los importes y las novedades de la selección.";
    $("saCommit").textContent=payroll?"Crear nómina":approve?"Aprobar selección":"Guardar selección";
    confirm.showModal();
  }
  async function run(which="preview"){
    if(busy||!form.reportValidity())return;
    const write=which!=="preview";
    const body=new FormData(form);
    body.set("page",String(page));body.set("search",query);body.set("action",which);
    if(which!=="payroll")body.set("options",JSON.stringify(edits));
    else body.set("payroll_token",state.payroll_token);
    if(write){
      body.set("confirmed","yes");
      if(which!=="payroll")body.set("selection",JSON.stringify(Object.fromEntries(selected().map(r=>[r.id,r.token]))));
    }
    busy=true;form.inert=true;panel.inert=true;$("saCommit").disabled=true;
    const top=window.scrollY;
    note(write?"Verificando la selección…":"Revisando salarios y novedades…");
    let refresh=false,message="";
    try{
      const res=await fetch(form.action,{method:"POST",headers:{"X-CSRF-Token":form.elements.csrf_token.value,"Accept":"application/json"},body,credentials:"same-origin"});
      if(res.redirected||!res.headers.get("content-type")?.includes("application/json"))throw Error("Verificá la sesión y volvé a consultar el mes.");
      const result=await res.json();
      if(!res.ok)throw Error(typeof result.detail==="string"?result.detail:"No se pudo completar la operación. Volvé a analizar el mes.");
      if(which==="payroll"){
        if(!Number.isSafeInteger(result.payroll_id))throw Error("Comprobá la nómina del mes antes de continuar.");
        location.assign("/app/payrolls/"+result.payroll_id);return;
      }
      if(write){
        for(const id of chosen)delete edits[id];
        message=(which==="save"?"Borradores guardados":"Salarios aprobados")+" · "+result.saved.length+".";
        refresh=true;$("saFilter").value="all";
      }else{
        state=result;page=state.page;chosen.clear();
        note("");show();window.scrollTo({top,behavior:"instant"});
      }
    }catch(e){
      chosen.clear();panel.hidden=true;state=null;
      note(e instanceof TypeError?"Se interrumpió la conexión. Volvé a analizar antes de guardar otra vez.":e.message,"error");
      $("saMessage").scrollIntoView({block:"center"});
    }finally{busy=false;form.inert=false;panel.inert=false;}
    if(refresh){await run();if(state){note(message,"ok");$("saMessage").scrollIntoView({block:"center"});}}
  }
  $("saFilter").addEventListener("change",()=>{chosen.clear();render();});
  $("saChoose").onclick=()=>choose("save");$("saChooseDraft").onclick=()=>choose("approve");$("saClear").onclick=()=>choose("");
  $("saSave").onclick=()=>review(mode(selected()[0]));
  $("saConfirmForm").onsubmit=e=>{e.preventDefault();if(!$("saAck").checked||busy)return;confirm.close();run(action);};
  $("saEditForm").onsubmit=e=>{
    e.preventDefault();if(busy)return;
    edits[editing]=Object.fromEntries(new FormData(e.currentTarget));editor.close();run();
  };
  for(const b of root.querySelectorAll("[data-close]"))b.onclick=()=>b.closest("dialog").close();
  function navigate(target,text){
    if(Object.keys(edits).length&&!window.confirm("Hay ajustes sin guardar. ¿Querés descartarlos y cambiar la vista?"))return;
    page=target;query=text;edits={};$("saFilter").value="all";run();
  }
  $("saNext").onclick=()=>navigate(page+1,query);$("saPrev").onclick=()=>navigate(page-1,query);
  $("saSearchForm").onsubmit=e=>{e.preventDefault();navigate(1,$("saSearch").value.trim());};
  $("saSearch").addEventListener("search",()=>{if(!$("saSearch").value&&query)navigate(1,"");});
  form.onsubmit=e=>{e.preventDefault();run();};
  $("saCompany").addEventListener("change",invalidate);$("saPeriod").addEventListener("change",invalidate);
  if($("saCompany").value)run();
})();
