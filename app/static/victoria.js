// Las preguntas se interpretan en la página. Solo los filtros estructurados viajan al servidor.
(() => {
  "use strict";
  const labels = {
    solicitudes: "Solicitudes", agenda: "Agenda", documentos: "Documentos", avisos: "Bandeja",
    cumplimiento: "Cumplimiento", salarios: "Salarios", movimientos: "Movimientos", legajos: "Legajos",
    egresos: "Egresos", vacaciones: "Vacaciones", examenes: "Exámenes", aguinaldos: "Aguinaldos", guia: "Guía de Digit"
  };
  const keywords = [
    ["solicitudes", /\b(solicitud|tramite|expediente|pedido|consulta)/],
    ["avisos", /\b(avisos?|mensajes?|bandeja|notificaci\w+|sin leer)\b/],
    ["documentos", /\b(document|archiv|adjunt)/],
    ["agenda", /\b(agenda|calendario|tareas?)\b/],
    ["cumplimiento", /\b(rei|reop|mtess|ips|cumplimiento|lotes?|rectific\w*|comunicaci\w*|rechaz\w*|observad\w*)\b/],
    ["aguinaldos", /\baguinaldo/],
    ["vacaciones", /\b(vacacion|descanso)/],
    ["egresos", /\b(egreso|liquidacion|finiquito|despido|renuncia|salidas?)/],
    ["legajos", /\b(legajo|funcionario|antiguedad|ficha|empleado|aniversario)/],
    ["examenes", /\b(examen|vigilancia medica)/],
    ["movimientos", /\b(movimiento|novedad salarial|reposo|anticipo|horas?|amonestacion|suspension|permiso|telegrama)/],
    ["salarios", /\b(salar|sueldo|nomina|planilla|recibo)/]
  ];
  const months = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split(" ");
  const plain = value => String(value || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "")
    .toLowerCase().replace(/[^a-z0-9]+/g," ").trim();

  function monthOf(text, today) {
    const now = today.slice(0,7);
    const year = Number(today.slice(0,4)), month = Number(today.slice(5,7));
    const fmt = (y,m) => y + "-" + String(m).padStart(2,"0");
    if (/\bmes (pasado|anterior)\b/.test(text)) return month === 1 ? fmt(year-1,12) : fmt(year,month-1);
    if (/\b(este mes|mes (actual|en curso))\b/.test(text)) return now;
    const iso = text.match(/\b(20\d\d) (\d{1,2})\b/);
    if (iso) return fmt(iso[1],iso[2]);
    const numeric = text.match(/\b(\d{1,2}) (20\d\d)\b/);
    if (numeric) return fmt(numeric[2],numeric[1]);
    const n = months.findIndex(name => text.replace(/\bsetiembre\b/,"septiembre").split(" ").includes(name)) + 1;
    return n ? fmt(text.match(/\b20\d\d\b/)?.[0] || (n > month ? year - 1 : year), n) : "";
  }

  function companyOf(text, companies) {
    if (/\btodas (las |mis )?empresas\b/.test(text)) return "";
    const named = text.match(/\b(?:empresa|codigo(?: de empresa)?) (.+)$/)?.[1];
    const direct = companies.filter(c=>plain(c.name) === named || plain(c.name) === text);
    if (direct.length === 1) return String(direct[0].id);
    if (named && !/^(actual|seleccionada|del estudio|que|con|tiene|es|hoy)\b/.test(named)) {
      const byCode = companies.filter(c=>plain(c.code) === named);
      if (byCode.length === 1) return String(byCode[0].id);
      const matches = companies.filter(c => plain(c.name).startsWith(named));
      return named.length >= 2 && matches.length === 1 ? String(matches[0].id) : null;
    }
    const exact = companies.filter(c => {
      const name = plain(c.name), code = plain(c.code);
      return (name.length >= 3 && (" "+text+" ").includes(" "+name+" ")) ||
        (code && (code === text || named === code));
    });
    if (exact.length === 1) return String(exact[0].id);
    if (exact.length > 1) return null;
    return undefined;
  }

  function intent(question, today, companies = []) {
    const q = plain(question);
    const topic = keywords.find(([,pattern]) => pattern.test(q))?.[0];
    const guide = /\b(guia|ayuda|como (se|hago|puedo|cargo|preparo|veo|abro|registro)|donde|abrir|abri|ir a|llevame|cargar|registrar|preparar|pagar|paga|aproba|aprobar|enviar|envia|borrar|borra|eliminar|elimina)\b/.test(q);
    const time = /\bhoy\b/.test(q) ? "today" : /\bmanana\b/.test(q) ? "tomorrow" :
      /\b(vencid|vencio|atrasad|en mora|demorad)/.test(q) ? "past" :
      /\besta semana\b/.test(q) ? "week" :
      /\b(semana|proximos 7|proximos siete|proximament)/.test(q) ? "next" :
      /\b(venc|plazo|fecha limite)/.test(q) ? "dated" : "";
    const remaining = (7 - new Date(today+'T12:00:00Z').getUTCDay()) % 7;
    const news = /\b(novedades|novedad|nuev[oa]s?|recientes?|que cambio|actualizaciones)\b/.test(q);
    const urgent = /\b(urgente|critic|prioritari|importante)/.test(q);
    const pending = /\b(pendient|faltan|sin resolver|abiert)/.test(q);
    const first = /\b(primero|empiezo|empezar)\b/.test(q);
    const general = !q || /^(hola( victoria)?|victoria|todo|inicio|prioridades|resumen( del dia)?|que (tengo|hay)( que revisar)?|que reviso|estado general)$/.test(q);
    const key = /\b(rei|ips)\b/.test(q) && /\b(reop|mtess)\b/.test(q) ? undefined : q.match(/\b(reop|rei|ips|mtess|reposo|anticipo|hora|telegrama|suspension|permiso|amonestacion)s?\b/)?.[1];
    const company = companyOf(q,companies);
    const period = ["salarios","movimientos","egresos","cumplimiento"].includes(topic) ? monthOf(q,today) : "";
    const known = !!(topic || time || news || guide || general || urgent || first || pending || company !== undefined);
    return {q,topic,company,period,guide,time,remaining,news,urgent,first,pending,known,key:({ips:"rei",mtess:"reop"})[key] || key};
  }

  function matches(card, query) {
    if (query.topic && card.topic !== query.topic) return false;
    if (query.key) {
      const terms = plain(card.title+" "+card.reason).split(" ");
      if (!terms.some(s=>s === query.key || s === query.key+"s" || s === query.key+"es")) return false;
    }
    if (query.news && !card.recent || query.urgent && card.priority !== 0 || query.pending && !card.pending) return false;
    const days = card.days;
    if (query.time && !Number.isInteger(days)) return false;
    if (query.time === "today") return days === 0;
    if (query.time === "tomorrow") return days === 1;
    if (query.time === "week") return days >= 0 && days <= query.remaining;
    if (query.time === "next") return days >= 0 && days <= 7;
    if (query.time === "past") return days < 0;
    return true;
  }

  function localLink(path, params) {
    const search = new URLSearchParams();
    for (const [key,value] of Object.entries(params)) if (value) search.set(key,value);
    return path + (search.size ? "?" + search : "");
  }
  function guideFor(data, role) {
    const rows = [];
    const team = ["administrador","contador","auxiliar"].includes(role);
    const company_id = data.company, employee_id = data.employee?.id, period = data.period;
    function add(topic,title,reason,path,params = {}) {
      rows.push({topic,title,reason,href:localLink(path,params),action:"Abrir",priority:2});
    }
    if (team) {
      if (employee_id) add("legajos",data.employee.name,"Revisá los datos del vínculo seleccionado.","/app/employees/"+employee_id);
      add("salarios","Preparar salarios","Verificá el mes y los movimientos de cada persona antes de guardar los borradores.",
        "/app/salarios/automatizar",{company_id,period});
      add("salarios","Calcular un salario","Elegí el legajo y comprobá los conceptos del mes.",
        "/app/liquidaciones",{tipo:"salary",month:period,company_id,employee_id});
      add("salarios","Revisar nóminas","Compará los totales y el estado antes del cierre.","/app/payrolls",{company_id,period});
      add("cumplimiento","REI y REOP","Buscá las observaciones y revisá los datos antes de presentar.","/app/compliance",{company_id});
      add("aguinaldos","Revisar aguinaldos","Verificá las remuneraciones del año y los meses pendientes.","/app/aguinaldo",{company_id,employee_id});
      add("vacaciones","Registrar vacaciones","Revisá el saldo, las fechas y la forma de pago.","/app/vacations",{company_id,employee_id});
      add("legajos","Revisar legajos","Buscá por código o nombre y verificá el período laboral.","/app/employees",{company_id});
      add("egresos","Liquidación final","Revisá el vínculo, la fecha y el motivo del egreso.","/app/liquidaciones",{company_id,employee_id,tipo:"settlement"});
      for (const [tipo,title] of Object.entries({reposo:"Reposos",advance:"Anticipos",hours:"Horas",discipline:"Permisos, suspensiones y amonestaciones",telegram:"Telegramas"})) {
        add("movimientos",title,"Verificá la fecha y el funcionario antes de registrar el movimiento.","/app/calculation-operations",{company_id,employee_id,tipo});
      }
      if (role !== "auxiliar") add("examenes","Exámenes médicos","Revisá los próximos vencimientos.","/app/medical-exams",{sort:"expires_on"});
    }
    add("solicitudes","Solicitudes y trámites","Abrí el trámite para leer la última respuesta y comprobar los adjuntos.","/app/requests",{company_id});
    if (role !== "abogado") {
      add("agenda","Agenda laboral","Consultá las fechas y el estado de cada tarea.","/app/calendar",{company_id});
      add("documentos","Archivo documental","Buscá los archivos de tu empresa por categoría.","/app/documents",{company_id});
    }
    add("avisos","Notificaciones","Revisá tu bandeja y los mensajes sin leer.","/app/notifications");
    add("guia","Guía de mi espacio","Consultá las funciones disponibles para tu cuenta.","/app/guia");
    return rows;
  }
  if (typeof document === "undefined") {
    if (typeof module !== "undefined") module.exports = {intent, matches, guideFor, monthOf, companyOf};
    return;
  }

  const get = id => document.getElementById("vic-"+id);
  const dialog = get("dialog"), launch = get("launch");
  if (!dialog || !launch || !dialog.showModal) return;
  const {role,owner} = dialog.dataset;
  const select = get("company"), month = get("period"), ask = get("ask"), results = get("results");
  const suggestions = get("suggestions"), answer = get("answer"), thread = get("thread");
  const tabs = Array.from(dialog.querySelectorAll("[data-vic]"));
  const tabQueries = {all:"", today:"hoy", news:"novedades", guide:"guía"};
  const started = new URL(location.href);
  const cacheKey = "digit.victoria."+owner+".";
  function saved(name, value) {
    try {
      if (value !== undefined) sessionStorage.setItem(cacheKey+name,value);
      return sessionStorage.getItem(cacheKey+name);
    } catch { return null; }
  }
  let muted = saved("mute") === "1", revision = saved("revision"), stopped = false;
  let data = null, active = null, checking = false, pulseController, toastTimer;
  let filters = {}, tab = "all", question = "", count = 6;
  const node = (name,text="",className="") => {
    const el = document.createElement(name);
    el.textContent = text;
    if (className) el.className = className;
    return el;
  };
  function option(text,fn) {
    const btn = node("button",text);
    btn.type = "button";
    btn.addEventListener("click",fn);
    suggestions.append(btn);
    return btn;
  }
  function message(title,detail="") {
    answer.textContent = title;
    if (detail) answer.append(node("small",detail));
  }
  function clear() {
    data = null;
    results.replaceChildren();
    suggestions.replaceChildren();
    get("question").hidden = true;
    get("question").textContent = "";
    answer.replaceChildren();
  }
  function resetScope() {
    clear();
    ask.value = "";
    if (select) select.replaceChildren(new Option("Todas",""));
    if (get("client")) get("client").textContent = "";
    if (get("advanced")) get("advanced").href = "/app/ai";
  }
  function expired() {
    stopped = true;
    active?.abort();
    resetScope();
    get("nudge").hidden = true;
    launch.querySelector("i").hidden = true;
    if (get("greeting")) get("greeting").textContent = "Actualizá la página para continuar.";
    dialog.dataset.error = "";
    get("status").textContent = "Sesión por verificar";
    message("Tu sesión o tus permisos cambiaron. Actualizá la página para volver a consultar.");
    option("Actualizar página",()=>location.reload());
  }
  async function read(path, controller) {
    const timeout = setTimeout(()=>controller.abort(),30000);
    try {
      const response = await fetch(path,{cache:"no-store",credentials:"same-origin",redirect:"manual",
        signal:controller.signal,headers:{"Accept":"application/json"}});
      if (response.type === "opaqueredirect" || [401,403].includes(response.status)) return expired();
      if (!response.ok) throw Object.assign(new Error(),{status:response.status});
      const payload = await response.json();
      if (controller.signal.aborted || stopped) return;
      if (payload.owner !== owner) return expired();
      return payload;
    } finally { clearTimeout(timeout); }
  }

  function renderCard(row,names) {
    if (!row.href.startsWith("/app/") || row.href.includes("\\")) return;
    const card = node("a","","vic-card");
    card.href = row.href;
    card.dataset.priority = row.priority;
    const line = node("div","","vic-meta");
    line.append(node("span",labels[row.topic]));
    if (row.due) {
      const date = row.days === 0 ? "Hoy" : row.days === 1 ? "Mañana" : row.due.split("-").reverse().join("/");
      line.append(node("i",(row.estimated ? "Est. · " : "")+(row.days < 0 ? "Pasó · " : "")+date));
    } else if (row.priority === 0) line.append(node("i","Prioritario"));
    const company = names.get(row.company);
    card.append(line,node("b",row.title),node("small",(company ? company+" · " : "")+row.reason),node("strong",row.action+" →"));
    results.append(card);
  }
  function render(keepPlace=false) {
    if (!data) return;
    const scroll = keepPlace ? thread.scrollTop : 0;
    const query = intent(question || tabQueries[tab],data.today,data.companies);
    const names = new Map(data.companies.map(c=>[c.id,c.name]));
    tabs.forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.vic === tab)));
    get("question").textContent = question;
    get("question").hidden = !question;
    suggestions.replaceChildren();
    results.replaceChildren();
    const guide = guideFor(data,role);
    const allowed = !query.topic || guide.some(c=>c.topic === query.topic);
    let rows = [], info = "";
    if (query.company === null) {
      message("Elegí la empresa en el selector de arriba.","No pude identificar una sola empresa con ese nombre o código.");
    } else if (!allowed) {
      message("Ese tema no está disponible en tu vista.", "En Guía podés consultar las opciones de tu cuenta.");
    } else if (query.guide || query.topic === "aguinaldos") {
      rows = guide.filter(row=>matches(row,{topic:query.topic,key:query.key}));
      if (query.topic === "aguinaldos" && !query.guide) {
        message("Consultá el detalle en Aguinaldos.", "El resumen rápido no comprueba los pagos de aguinaldo.");
      } else message("Te muestro dónde hacerlo.", "Elegí una tarea para abrir su pantalla. Vos confirmás cada cambio en Digit.");
    } else {
      rows = data.cards.filter(row=>query.known ? matches(row,query) :
        query.q && plain([row.title,row.reason,names.get(row.company)].join(" ")).includes(query.q));
      if (query.first) rows = rows.slice(0,1);
      const n = rows.length;
      let headline = n ? "Encontré "+(n === 1 ? "un asunto." : n+" asuntos.") : "No encontré coincidencias en este resumen.";
      if (!query.known && !n) {
        headline = "No entendí esa consulta.";
        info = "Probá con un vencimiento, un trámite o un tema de la Guía.";
      } else if (query.topic === "salarios" && data.coverage && !query.time && !query.news && !query.urgent) {
        const {expected,complete,missing,review} = data.coverage;
        headline = expected ? "Salarios con respaldo en Digit · "+complete+" de "+expected+"." : "Sin salarios previstos para el período.";
        info = data.period+" · Sin registro: "+missing+". Por revisar: "+review+".";
      } else if (query.news) {
        headline = n ? "Estas son las novedades que encontré." : "Sin novedades en esta selección.";
        info = "Últimos 7 días y mensajes sin leer.";
      } else if (query.first && n) {
        headline = "Yo empezaría por acá.";
      } else if (query.time) {
        const when = {today:"para hoy",tomorrow:"para mañana",past:"con fecha pasada",week:"de hoy al domingo",next:"de hoy a 7 días",dated:"con fecha"};
        headline = n ? (n === 1 ? "Un asunto" : n+" asuntos")+" "+when[query.time]+"." : "Sin coincidencias "+when[query.time]+".";
        info = "Fechas de Digit al "+data.today.split("-").reverse().join("/")+". Las estimadas requieren confirmación.";
      } else if (!query.topic && !query.urgent && !query.pending && query.known) {
        const k = data.critical;
        headline = k ? (k === 1 ? "Hay un asunto prioritario." : "Hay "+k+" asuntos prioritarios.") :
          (n ? "Esto es lo próximo para revisar." : "Sin pendientes visibles en esta revisión.");
        if (data.employee) info = "Resumen de toda la empresa. En Guía encontrás la ficha de "+data.employee.name+".";
        else if (role === "abogado") info = "Solo tus expedientes asignados y avisos asociados.";
        else if (month) info = "Salarios y movimientos de "+data.period+" · Agenda al día de hoy.";
        else info = "Tus solicitudes, avisos, documentos y próximos vencimientos.";
      }
      if (data.limited) info += " Resumen parcial. Elegí una empresa o abrí el módulo para ver más.";
      message(headline,info);
    }
    if (query.topic && query.topic !== "aguinaldos" && allowed && !query.guide && query.company !== null) {
      option("Ver guía de "+labels[query.topic].toLowerCase(),()=>submit("Guía de "+labels[query.topic].toLowerCase()));
    }
    if (!query.guide) {
      let examples = month ? ["Vencidos","Salarios pendientes","REOP","Vacaciones"] :
        (role === "abogado" ? ["Mis solicitudes","Sin leer","Vencidos"] : ["Mis solicitudes","Documentos","Esta semana"]);
      if (month && /compliance/.test(location.pathname)) examples = ["REI","REOP","Vencidos"];
      if (question || tab !== "all") examples = ["¿Qué reviso primero?","Esta semana"];
      examples.filter(t=>plain(t)!==query.q).forEach(t=>option(t,()=>submit(t)));
    }
    rows.slice(0,count).forEach(row=>renderCard(row,names));
    if (rows.length > count) {
      const more = node("button","Ver más · "+(rows.length-count)+" restantes");
      more.id = "vic-more";
      more.type = "button";
      more.onclick = () => {
        const next = count;
        count += 8;
        render(true);
        results.children[next]?.focus({preventScroll:true});
      };
      results.append(more);
    }
    thread.scrollTop = scroll;
  }

  function context() {
    const param = key=>started.searchParams.get(key);
    const id = value=>/^[1-9]\d*$/.test(value) ? value : "";
    const field = selector=>document.querySelector(selector)?.value;
    const match = path=>id(location.pathname.match(path)?.[1]);
    const worker = month && match(/^\/app\/employees\/(\d+)(?:\/|$)/);
    const company = match(/^\/app\/companies\/(\d+)(?:\/|$)/) ||
      id(field("#saCompany")) || id(field("#ctx-company")) || id(param("company_id"));
    const period = [field("#saPeriod"),param("period"),param("month"),param("work_period"),field("[name=work_period]")]
      .find(value=>/^20\d\d-(0[1-9]|1[0-2])$/.test(value));
    return {company_id:select && !worker ? company : "",employee_id:worker || "",period:month && period || ""};
  }
  async function refresh(quiet=false) {
    if (stopped) return expired();
    if (!dialog.open) return;
    active?.abort();
    const controller = active = new AbortController();
    dialog.setAttribute("aria-busy","true");
    get("status").textContent = "Revisando Digit…";
    if (!quiet) {
      clear();
      message("Estoy revisando tu espacio…");
    }
    try {
      const fresh = await read(localLink("/app/victoria/resumen",filters),controller);
      if (!fresh || active !== controller || !dialog.open || stopped) return;
      data = fresh;
      delete dialog.dataset.error;
      if (select) {
        select.replaceChildren(new Option("Todas",""));
        for (const c of data.companies) select.add(new Option((c.code ? c.code+" · " : "")+c.name,c.id));
        select.value = String(data.company || "");
      } else get("client").textContent = data.companies[0]?.name || "";
      if (month) {
        month.max = data.today.slice(0,7);
        month.value = data.period;
        get("advanced").href = localLink("/app/ai",{company_id:data.company,employee_id:data.employee?.id});
      }
      get("status").textContent = "Revisado · "+new Date().toLocaleTimeString("es-PY",{hour:"2-digit",minute:"2-digit",hourCycle:"h23",timeZone:"America/Asuncion"});
      render(quiet);
      launch.removeAttribute("data-news");
      if (get("greeting")) get("greeting").textContent = launch.title.replace("VICTORIA · ","");
    } catch (error) {
      if (active !== controller || !dialog.open || stopped) return;
      resetScope();
      dialog.dataset.error = "";
      get("status").textContent = "Sin actualizar";
      message(error.status === 422 ? "Elegí un mes válido hasta el mes actual." : error.status === 404 ?
        "No pude abrir esa selección con tu cuenta." : "No pude consultar Digit. Revisá tu conexión y volvé a intentar.");
      option("Reintentar",()=>refresh());
      option("Volver a mi resumen",()=>{ filters = {}; choose("all"); refresh(); });
    } finally {
      if (active === controller) {
        active = null;
        dialog.setAttribute("aria-busy","false");
      }
    }
  }
  function choose(key) {
    if (stopped) return;
    question = "";
    tab = key;
    count = 6;
    render();
  }
  function submit(value) {
    if (!data || !value.trim() || stopped) return;
    question = value.trim();
    ask.value = "";
    count = 6;
    const query = intent(question,data.today,data.companies);
    tab = query.guide ? "guide" : query.news ? "news" : query.time === "today" ? "today" : "";
    const next = {...filters};
    if (query.topic && !guideFor(data,role).some(row=>row.topic === query.topic)) return render();
    if (select && query.company != null && query.company !== String(data.company || "")) {
      next.company_id = query.company;
      next.employee_id = "";
    }
    if (month && query.period && query.period !== data.period) {
      if (query.period > data.today.slice(0,7) || !/^20[0-9]{2}-(0[1-9]|1[0-2])$/.test(query.period)) {
        results.replaceChildren();
        suggestions.replaceChildren();
        get("question").textContent = question;
        get("question").hidden = false;
        message("Elegí un mes válido hasta el mes actual.","El período anterior sigue seleccionado.");
        option("Volver al resumen",()=>choose("all"));
        question = "";
        tab = "all";
        return;
      }
      next.period = query.period;
    }
    if (query.company !== null && (next.period !== filters.period || next.company_id !== filters.company_id)) {
      filters = next;
      refresh();
    } else render();
  }
  function mute() {
    get("mute").setAttribute("aria-pressed",String(muted));
    get("mute").title = muted ? "Reactivar avisos en esta pestaña" : "Silenciar avisos en esta pestaña";
    get("mute").setAttribute("aria-label",get("mute").title);
    if (muted) get("nudge").hidden = true;
  }
  function indicate(pulse) {
    const changed = !!revision && pulse.revision !== revision;
    revision = pulse.revision;
    saved("revision",revision);
    const n = pulse.attention;
    launch.toggleAttribute("data-attention",n > 0);
    if (changed && !dialog.open) launch.dataset.news = "";
    const label = n ? (n === 1 ? "Un asunto para revisar primero." : n+" asuntos para revisar primero.") :
      pulse.unread ? "Tenés mensajes sin leer." : "Consultá pendientes y vencimientos.";
    if (get("greeting")) get("greeting").textContent = launch.hasAttribute("data-news") ? "Hay cambios en tu espacio." : label;
    launch.title = "VICTORIA · "+label;
    launch.setAttribute("aria-label","Abrir VICTORIA. "+label);

    launch.querySelector("i").hidden = !(n || pulse.unread || launch.hasAttribute("data-news"));
    if (!changed || document.hidden || muted || document.querySelector("dialog[open]") ||
        Array.from(document.querySelectorAll('[aria-modal="true"]')).some(el=>el.getClientRects().length) ||
        document.activeElement?.matches("input, textarea, select, [contenteditable=true]")) return;
    clearTimeout(toastTimer);
    get("nudge").hidden = false;
    toastTimer = setTimeout(()=>{get("nudge").hidden = true;},6500);
  }
  async function check() {
    if (stopped || checking || document.hidden || navigator.onLine === false) return;
    checking = true;
    pulseController = new AbortController();
    try {
      const pulse = await read("/app/victoria/pulso",pulseController);
      if (!pulse || stopped) return;
      indicate(pulse);
      if (dialog.open && !active && data && !dialog.contains(document.activeElement?.closest(".vic-card"))) refresh(true);
    } catch {
      if (!stopped && !pulseController.signal.aborted && get("greeting")) get("greeting").textContent = "Abrí el resumen para volver a consultar.";
    } finally { checking = false; }
  }

  function resize() {
    const viewport = window.visualViewport;
    if (viewport && dialog.open && viewport.scale === 1) {
      dialog.style.setProperty("--vic-room",viewport.height+"px");
      dialog.style.setProperty("--vic-bottom",Math.max(0,innerHeight-viewport.height-viewport.offsetTop)+"px");
      dialog.toggleAttribute("data-compact",viewport.height < 510);
    }
  }
  function open() {
    get("nudge").hidden = true;
    if (dialog.open) return;
    filters = context();
    choose("all");
    dialog.showModal();
    resize();
    launch.setAttribute("aria-expanded","true");
    refresh();
  }
  document.querySelectorAll("[data-vic-open]").forEach(b=>b.addEventListener("click",open));
  tabs.forEach(b=>b.addEventListener("click",()=>choose(b.dataset.vic)));
  get("close").onclick = ()=>dialog.close();
  dialog.addEventListener("click",event=>{if(event.target === dialog) dialog.close();});
  dialog.addEventListener("close",()=>{
    active?.abort();
    active = null;
    launch.setAttribute("aria-expanded","false");
    resetScope();
  });
  get("refresh").onclick = ()=>refresh();
  if (select) select.onchange = ()=>{
    filters.company_id = select.value;
    filters.employee_id = "";
    question = "";
    tab = "all";
    count = 6;
    refresh();
  };
  if (month) month.onchange = ()=>{
    filters.period = month.value;
    question = "";
    tab = "all";
    count = 6;
    refresh();
  };
  get("send").onclick = ()=>submit(ask.value);
  ask.addEventListener("keydown",e=>{
    if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); submit(ask.value); }
  });
  get("dismiss").onclick = ()=>{get("nudge").hidden = true;};
  get("mute").onclick = ()=>{ muted = !muted; saved("mute",muted ? "1" : "0"); mute(); };
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  const avatar = dialog.querySelector(".vic-avatar");
  dialog.addEventListener("pointermove",e=>{
    if (still.matches || e.pointerType !== "mouse") return;
    const rect = avatar.getBoundingClientRect();
    const offset = val=>Math.max(-3,Math.min(3,val/55))+"px";
    avatar.style.setProperty("--vic-x",offset(e.clientX-rect.x-rect.width/2));
    avatar.style.setProperty("--vic-y",offset(e.clientY-rect.y-rect.height/2));
  });
  window.visualViewport?.addEventListener("resize",resize);
  window.visualViewport?.addEventListener("scroll",resize);
  document.addEventListener("visibilitychange",()=>{
    if (!document.hidden) check();
    else get("nudge").hidden = true;
  });
  window.addEventListener("online",check);
  window.addEventListener("pagehide",()=>{
    pulseController?.abort();
    active?.abort();
    if (dialog.open) dialog.close();
    resetScope();
  });
  window.addEventListener("pageshow",e=>{if (e.persisted) check();});
  launch.hidden = false;
  if (get("welcome")) get("welcome").hidden = false;
  mute();
  setInterval(check,120000);
  check();
  if (started.searchParams.get("victoria") === "1" || started.hash === "#victoria") open();
})();
