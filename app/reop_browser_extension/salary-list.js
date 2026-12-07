/* Read ordinary salary list pages with the operator's existing REOP session. */
(() => {
  "use strict";
  const origin = "https://regobpat.mtess.gov.py", path = "/liquidacion_salario_list.php";
  const months = ["enero","febrero","marzo","abril","mayo","junio","julio","agosto","setiembre","octubre","noviembre","diciembre"];
  const plain = s => String(s || "").normalize("NFD").replace(/[\u0300-\u036f]/g,"").replace(/\s+/g," ").trim();
  const fold = s => plain(s).toLowerCase();
  // Only the signed-in account label identifies the session. Cards contain other numbers.
  const account = /\busuario\b(?:(?!\busuario\b).){0,80}?\bcon\s+(?:nro\.?|n\.?\s*[°º]|numero)\s*patronal\s*:?\s*(\d{1,20})\b(?![.\/-]\d)/g;
  const num = s => Number(s.replaceAll(".",""));
  function accountNumbers(text) {
    return new Set(Array.from(fold(text).matchAll(account), match => match[1]));
  }

  function currentAccount() {
    if (location.origin !== origin || location.pathname !== path) return {state:"tab"};
    if (document.querySelector('input[type="password"]')?.getClientRects().length) return {state:"login"};
    const numbers = accountNumbers(document.body?.innerText);
    if (numbers.size !== 1) return {state:numbers.size ? "ambiguous" : "unknown"};
    return {state:"ready", patronal:[...numbers][0]};
  }

  function checkAccount(numbers, expected) {
    if (numbers.size !== 1) throw new Error(numbers.size
      ? "REOP muestra más de una patronal de sesión. Revisá la cuenta y volvé a abrir Liquidación Salario."
      : "No se pudo leer la patronal de la sesión. Revisá tu ingreso a REOP y abrí Liquidación Salario.");
    const [actual] = numbers;
    if (actual !== expected) throw new Error(`Digit espera la patronal ${expected} y REOP muestra la ${actual}. Revisá el N.º patronal de MTESS de la empresa en Digit o abrí la cuenta correspondiente en REOP. Luego volvé a intentar.`);
  }

  function parsePage(text, patronal, targetPeriod) {
    const raw = plain(text), t = raw.toLowerCase();
    checkAccount(accountNumbers(t), patronal);
    const range = t.match(/mostrando\s+([\d.]+)\s*[-–a]\s*([\d.]+)\s+de\s+([\d.]+)/);
    const starts = [...t.matchAll(/n(?:[°ºo]|ro)\.?\s*(?:de\s+)?liquidacion salario\s*:\s*(\d+)\b/g)];
    if (!range && !starts.length && /\b(no (?:hay|se encontraron) registros|ningun registro encontrado|sin registros)\b/.test(t)) {
      return {first:0, last:0, total:0, rows:[]};
    }
    if (!range) throw new Error("REOP no mostró el total de liquidaciones. Revisá la sesión y los filtros.");
    const [first,last,total] = range.slice(1).map(num);
    if (total > 100000 || last > total || (total && first < 1) || starts.length !== (total ? last-first+1 : 0)) {
      throw new Error("REOP devolvió una página incompleta.");
    }
    const rows = starts.map((start,i) => {
      const card = t.slice(start.index + start[0].length, starts[i+1]?.index);
      const document = card.match(/\bempleado\s*:\s*([a-z0-9.]+(?:-[0-9]+)*)\s*-\s*\S/)?.[1];
      const employer = card.match(/\bnumero patronal\s*:\s*(\d+)\b/)?.[1];
      const name = card.match(/\bperiodo (?:de )?liquidacion\s*:\s*([a-z]+)/)?.[1];
      const month = months.indexOf(name === "septiembre" ? "setiembre" : name) + 1;
      const year = card.match(/\bano\s*:\s*(20\d{2})\b/)?.[1];
      const income = card.match(/monto total ingresos\s*:\s*(?:gs\.?\s*|₲\s*)?(\d{1,3}(?:\.\d{3})+|\d+)(?=\s|$)/)?.[1];
      const status = card.match(/\bestado\s*:\s*(.+?)(?=\s+(?:ano|usuario gestion|origen dato|fecha insertado|cantidad|monto |horas |constancia|periodo )\s*:?|$)/)?.[1];
      const recordPeriod = month && year ? year+"-"+String(month).padStart(2,"0") : "";
      const missing = [];
      if (employer !== patronal) missing.push("patronal ausente o distinta");
      if (!recordPeriod) missing.push("mes o año");
      if (missing.length) throw new Error("REOP: liquidación "+start[1]+" — "+missing.join(", ")+". Consulta sin verificar.");
      // Historical rows still count toward full pagination coverage. Only the
      // selected period requires employee, gross and status for reconciliation.
      if (targetPeriod && recordPeriod !== targetPeriod) {
        return {number:start[1], patronal, period:recordPeriod};
      }
      if (!document) missing.push("documento");
      if (income === undefined) missing.push("total de ingresos");
      if (!status || status.length > 80) missing.push("estado");
      if (missing.length) throw new Error("REOP: liquidación "+start[1]+" ("+recordPeriod+") — "+missing.join(", ")+". Consulta sin verificar.");
      const rawCard = raw.slice(start.index + start[0].length, starts[i+1]?.index);
      const receipt = rawCard.match(/\bconstancia\s*:\s*((?=[a-z0-9/-]*\d)[a-z0-9][a-z0-9/-]{0,99})(?=\s|$)/i)?.[1] || "";
      return {number:start[1], document:document.toUpperCase(), patronal, period:year+"-"+String(month).padStart(2,"0"),
        income:num(income), status:status[0].toUpperCase()+status.slice(1), receipt};
    });
    return {first,last,total,rows};
  }

  async function collect(readPage, patronal, period) {
    const seen = new Set(), records = [];
    let total;
    for (let page=1; page<=500; page++) {
      const data = await readPage(page);
      if (total === undefined) total = data.total;
      if (data.total !== total || (total && (data.first !== seen.size+1 || data.last < data.first))) {
        throw new Error("El listado cambió durante la consulta. Volvé a verificar.");
      }
      for (const row of data.rows) {
        if (seen.has(row.number)) throw new Error("REOP repitió una liquidación al paginar.");
        seen.add(row.number);
        if (row.period === period) records.push(row);
      }
      if (data.last === total && seen.size === total) return {source:"REOP", complete:true, patronal, period, total, inspected:seen.size, records};
      if (!data.hasNext) break;
    }
    throw new Error("La consulta no cubrió todas las páginas del listado.");
  }

  function listingText(doc) {
    const text = [], walker = doc.createTreeWalker(doc.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const parent = walker.currentNode.parentElement;
      if (parent && !parent.closest("script,style,template,noscript,[hidden]")) text.push(walker.currentNode.nodeValue);
    }
    return text.join(" ");
  }

  const qrPath = "/qr_consultor/qr_global/index.php";
  function qrUrl(reference) {
    if (!/^[A-Za-z0-9]{20}$/.test(reference || "")) return "";
    const link = new URL(qrPath, origin);
    link.searchParams.set("m","19");
    link.searchParams.set("q",reference);
    return link.href;
  }
  function consultationLink(value) {
    try {
      const link = new URL(value, origin);
      if (link.origin === origin && link.pathname === qrPath && !link.hash &&
          [...link.searchParams.keys()].sort().join(",") === "m,q" &&
          link.searchParams.get("m") === "19" &&
          /^[A-Za-z0-9]{20}$/.test(link.searchParams.get("q") || "")) return link.href;
    } catch (_) {}
    return "";
  }
  function receiptLink(value) {
    const consultation = consultationLink(value);
    if (consultation) return consultation;
    try {
      const link = new URL(value, origin);
      // Only observed, read-only receipt/print/PDF links on the official origin.
      if (link.origin === origin && !link.hash && !link.username && !link.password &&
          (/^\/liquidacion_salario(?:_[a-z0-9]+)*_(?:print|pdf|recibo|comprobante)\.php$/i.test(link.pathname)
           || /^\/[a-z0-9/_-]+\.pdf$/i.test(link.pathname)) &&
          ![...link.searchParams.keys()].some(k=>/^(?:action|a|delete|confirm|update|save|insert|submit|token|password)$/i.test(k))) return link.href;
    } catch (_) {}
    return "";
  }
  function candidates(doc, rows, base) {
    const byNumber = new Map(rows.map(row=>[row.number,row]));
    const links = new Map();
    for (const a of doc.querySelectorAll("a[href]")) {
      const href = a.getAttribute("href");
      if (!href || !/^(?:https:\/\/|\/|[a-z0-9_]+\.php)/i.test(href)) continue;
      let resolved;
      try { resolved = receiptLink(new URL(href,base).href); } catch (_) { continue; }
      if (!resolved) continue;
      let parent = a.parentElement;
      while (parent && parent !== doc.body) {
        const numbers = [...fold(parent.textContent).matchAll(/n(?:[°ºo]|ro)\.?\s*(?:de\s+)?liquidacion salario\s*:\s*(\d+)\b/g)];
        if (numbers.length > 1) break;
        if (numbers.length === 1) {
          const row = byNumber.get(numbers[0][1]);
          if (row && row.document && fold(parent.textContent).includes(row.document.toLowerCase())) {
            const found = links.get(row.number) || new Set();
            found.add(resolved); links.set(row.number,found);
            break;
          }
        }
        parent = parent.parentElement;
      }
    }
    for (const row of rows) {
      if (!/^(confirmado|confirmada)$/i.test(row.status || "")) continue;
      const found = links.get(row.number) || new Set();
      const qrLinks = [...found].filter(consultationLink);
      const candidate = qrUrl(row.receipt);
      // A constancia is only a candidate. The consultation response must prove
      // the receipt number and the full worker/payment identity before binding.
      if (qrLinks.length === 1 && (!candidate || candidate === qrLinks[0])) row.qrCandidate = qrLinks[0];
      else if (!qrLinks.length && found.size === 1) row.qrCandidate = [...found][0];
      else if (!found.size && candidate) row.qrCandidate = candidate;
    }
    return rows;
  }
  async function readReceipt(patronal, candidate) {
    checkAccount(accountNumbers(document.body?.innerText),patronal);
    if (location.origin !== origin || location.pathname !== path) throw new Error("Abrí Liquidación Salario en REOP.");
    const url = receiptLink(candidate);
    if (!url || url !== candidate) throw new Error("Enlace de comprobante no reconocido.");
    const response = await fetch(url,{credentials:"same-origin",cache:"no-store",redirect:"error",signal:AbortSignal.timeout(15000)});
    if (!response.ok || response.url !== url) throw new Error("REOP no devolvió el comprobante.");
    const maxBytes = 750000;
    const reader = response.body?.getReader();
    if (!reader) throw new Error("Comprobante sin contenido.");
    let size = 0;
    const chunks = [];
    try {
      for (;;) {
        const {value,done} = await reader.read();
        if (done) break;
        size += value.length;
        if (size > maxBytes) throw new Error("Comprobante demasiado grande.");
        chunks.push(value);
      }
    } finally { await reader.cancel().catch(()=>{}); }
    const bytes = new Uint8Array(size);
    let offset=0;
    for (const chunk of chunks) { bytes.set(chunk,offset); offset+=chunk.length; }
    const decoder = new TextDecoder();
    if (decoder.decode(bytes.slice(0,4)) === "%PDF") {
      let binary="";
      for(let i=0;i<bytes.length;i+=8192) binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
      return {pdf:btoa(binary),url:consultationLink(url)};
    }
    const html=decoder.decode(bytes);
    const doc=new DOMParser().parseFromString(html,"text/html");
    if (!doc.body || doc.querySelector('input[type="password"]')) throw new Error("Sesión REOP no disponible.");
    const links=[...new Set([...doc.querySelectorAll("a[href]")].map(a=>consultationLink(a.getAttribute("href"))).filter(Boolean))];
    const official=consultationLink(url) || (links.length===1 ? links[0] : "");
    if (!official || links.some(link=>link!==official)) throw new Error("REOP no mostró una referencia de consulta única.");
    const lines=[],walker=doc.createTreeWalker(doc.body,NodeFilter.SHOW_TEXT);
    while(walker.nextNode()) {
      const parent=walker.currentNode.parentElement;
      if (parent && !parent.closest("script,style,template,noscript,[hidden]")) {
        const line=walker.currentNode.nodeValue.trim();
        if(line) lines.push(line);
      }
    }
    const text=lines.join("\n");
    if (!text || text.length>16000) throw new Error("Contenido de comprobante no reconocido.");
    return {text,url:official};
  }

  async function read(patronal, period) {
    if (location.origin !== origin || location.pathname !== path || !/^\d{1,20}$/.test(patronal)
        || !/^20\d{2}-(0[1-9]|1[0-2])$/.test(period)) {
      throw new Error("Abrí Liquidación Salario y verificá la empresa y el mes en Digit.");
    }
    checkAccount(accountNumbers(document.body?.innerText), patronal);
    const deadline = Date.now() + 105000;
    let url = new URL(path + "?goto=1", origin);
    return collect(async page => {
      const remaining = deadline - Date.now();
      if (remaining <= 0) throw new Error("REOP tardó en devolver el listado completo. Volvé a consultar.");
      let response, html;
      try {
        response = await fetch(url, {credentials:"same-origin", cache:"no-store", redirect:"error",
          signal:AbortSignal.timeout(Math.min(30000, remaining))});
        if (response.ok) html = await response.text();
      } catch (_) {
        throw new Error("Se interrumpió la lectura del listado. Revisá la sesión en REOP y volvé a intentar.");
      }
      if (!response.ok) throw new Error("REOP no devolvió el listado. Verificá tu sesión.");
      const doc = new DOMParser().parseFromString(html,"text/html");
      const reset = [...doc.querySelectorAll('a[href*="a=showall"],[data-itemtype="search_reset"]')].some(el =>
        !el.closest('[hidden],.rnr-hidden,.r-hidden,[style*="display: none"],[style*="display:none"]') &&
        /mostrar todo|quitar filtro|limpiar busqueda/.test(fold(el.textContent)));
      if (reset || doc.querySelector('input[id^="ctlSearchFor"]')?.value.trim()) throw new Error("Quitá los filtros del listado en REOP.");
      const data = parsePage(listingText(doc),patronal,period);
      candidates(doc,data.rows,url);
      const next = [...doc.querySelectorAll("a[href]")].map(a => {
        try { return new URL(a.getAttribute("href"),url); } catch (_) { return null; }
      }).find(l => l?.origin === origin && l.pathname === path && [...l.searchParams.keys()].every(k=>k==="goto")
        && l.searchParams.get("goto") === String(page+1));
      // Some versions render the pager as a JavaScript button. The next range
      // and the distinct liquidation numbers still have to prove continuity.
      url = next || new URL(path + "?goto=" + (page + 1), origin);
      return {...data, hasNext:data.last < data.total};
    },patronal,period);
  }
  globalThis.DigitSalaryList = {read, readReceipt, receiptLink, consultationLink, qrUrl, parsePage, collect, accountNumbers, currentAccount};
})();
