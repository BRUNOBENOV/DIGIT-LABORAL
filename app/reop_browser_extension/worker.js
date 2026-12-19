"use strict";

const APP = "https://digit-laboral-app.onrender.com";
const REOP = "https://regobpat.mtess.gov.py";
const PATH = "/app/compliance/salary-import";
const BONUS_PATHS = ["/app/compliance/aguinaldo-import", "/app/reports/liquidaciones-aguinaldo/reop"];
const BONUS_STATE = "digit-reop-bonus-pending";
const BONUS_DELIVERED = "digit-reop-bonus-delivered";
const BONUS_EXPIRY = "digit-reop-bonus-expiry";
const SALARY_PATH = "/liquidacion_salario_list.php";
const EXPIRES = "digit-reop-expiry";
const STATE = "digit-reop-pending";
const TRACKING = "digit-reop-tracking";
const DELIVERED = "digit-reop-delivered-fingerprints";
const DELIVERED_TTL = 30 * 60 * 1000;
const DELIVERED_EXPIRY = "digit-reop-delivered-expiry";
const PORTAL_TAB = "digit-reop-tab";
const FINAL_TAB = "digit-reop-final-pdf";
const MAX_BYTES = 5 * 1024 * 1024;
const TTL = 10 * 60 * 1000;
const TRACKING_TTL = 30 * 60 * 1000;
const PROTOCOL = 1;

const RECONCILIATION_PATH = "/app/compliance/portal-reconciliation";
const IPS_ORIGIN = "https://servicios.ips.gov.py";
const IPS_SHEET_PATH = "/newrei/rei/Gestion/ConsultaPlanillas";

/* This function is injected into an already visible, authenticated IPS tab.
   It only reads DOM cells; it never clicks, submits, navigates or writes. */
function captureVisibleIpsPlanilla() {
  const fold = value => String(value || "").normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/\s+/g, " ").trim();
  const visible = element => element.getClientRects().length > 0 &&
    getComputedStyle(element).visibility !== "hidden";
  const tables = [...document.querySelectorAll("table")].filter(visible);
  const matches = [];
  for (const table of tables) {
    const heads = [...(table.tHead?.rows?.[0]?.cells || table.rows?.[0]?.cells || [])]
      .map(cell => fold(cell.innerText || cell.textContent));
    const find = term => heads.findIndex(head => head.includes(term));
    const col = {
      document: find("cedula"),
      name: find("apellido"),
      days: find("dias trab"),
      real: find("salario real"),
      paid: find("salario a pagar"),
      movement: find("movimiento"),
    };
    if (Object.values(col).some(index => index < 0)) continue;
    const shell = table.closest('[role="dialog"],.modal,.modal-dialog,.modal-content') ||
      table.parentElement?.parentElement?.parentElement || document.body;
    // Require a visible planilla heading and patronal in the same logical sheet.
    const context = shell.innerText || "";
    const fallback = document.body.innerText || "";
    const findMeta = pattern => context.match(pattern) || fallback.match(pattern);
    const header = findMeta(/PLANILLA\s+(ENERO|FEBRERO|MARZO|ABRIL|MAYO|JUNIO|JULIO|AGOSTO|SEPTIEMBRE|OCTUBRE|NOVIEMBRE|DICIEMBRE)\s*\/\s*(20\d{2})/i);
    const patronal = findMeta(/NRO\.?\s*PATRONAL\s*:?\s*([\d][\d.\-]{2,25})/i);
    if (!header || !patronal) continue;
    const months = {ENERO:1,FEBRERO:2,MARZO:3,ABRIL:4,MAYO:5,JUNIO:6,
      JULIO:7,AGOSTO:8,SEPTIEMBRE:9,OCTUBRE:10,NOVIEMBRE:11,DICIEMBRE:12};
    const month = months[header[1].toUpperCase()];
    const rows = [];
    const rawRows = [...(table.tBodies?.[0]?.rows || table.rows)].slice(table.tHead ? 0 : 1);
    for (const tr of rawRows) {
      if (!visible(tr)) continue;
      const values = [...tr.cells].map(cell => String(cell.innerText || cell.textContent || "").trim());
      const doc = values[col.document] || "";
      if (!/\d{4,}/.test(doc)) continue;
      const amount = value => {
        const raw = String(value || "").replace(/\s|₲|Gs\.?/gi, "");
        return /^[\d.,]+$/.test(raw) ? Number(raw.replace(/[.,]/g, "")) : NaN;
      };
      rows.push({
        document: doc,
        name: values[col.name] || "",
        days_ips: amount(values[col.days]),
        salary_real_ips: amount(values[col.real]),
        salary_paid_ips: amount(values[col.paid]),
        movement: values[col.movement] || "",
      });
      if (rows.length > 500) return {error: "La planilla visible supera el límite de 500 trabajadores."};
    }
    if (rows.length) matches.push({
      source: "IPS_REI",
      period: header[2] + "-" + String(month).padStart(2, "0"),
      patronal: patronal[1],
      rows,
      captured_at: new Date().toISOString(),
    });
  }
  if (matches.length > 1) return {error: "Hay varias planillas visibles. Dejá abierta solo la que quieras conciliar."};
  return matches[0] || null;
}

const IPS_CAPTURE = "digit-ips-capture";
const IPS_CAPTURE_TTL = 5 * 60 * 1000;
const IPS_EXPIRES = "digit-ips-capture-expiry";
function isIpsSheetPage(url) {
  const parsed = parseUrl(url);
  return parsed?.origin === IPS_ORIGIN && parsed.pathname === IPS_SHEET_PATH;
}

async function captureIpsWithActiveTab(tab) {
  // Called only by the user clicking the extension action on an IPS tab.
  // Chrome grants activeTab for that tab; no persistent host permission needed.
  return serialize(async () => {
    if (!Number.isInteger(tab.id) || tab.incognito || !isIpsSheetPage(tab.url)) return;
    const frames = await chrome.scripting.executeScript({
      target: {tabId: tab.id, allFrames: true},
      func: captureVisibleIpsPlanilla,
    });
    const candidates = frames.map(frame => frame.result).filter(Boolean);
    const problem = candidates.find(value => value.error);
    if (problem) throw new Error(problem.error);
    if (candidates.length !== 1) {
      throw new Error("Abrí el detalle de una sola planilla de IPS y pulsá de nuevo el asistente.");
    }
    await chrome.storage.session.set({
      [IPS_CAPTURE]: {at: Date.now(), snapshot: candidates[0]},
    });
    await chrome.alarms.create(IPS_EXPIRES, {when: Date.now() + IPS_CAPTURE_TTL});
    await chrome.action.setBadgeText({tabId: tab.id, text: "IPS"});
    await chrome.action.setTitle({tabId: tab.id, title: "Planilla IPS capturada. Regresá a Conciliación en Digit Laboral."});
  }).catch(error => {
    chrome.action.setBadgeText({tabId: tab.id, text: "!"}).catch(() => {});
    chrome.action.setTitle({tabId: tab.id, title: error.message || "No se pudo leer la planilla IPS."}).catch(() => {});
  });
}

async function readVisibleIpsSnapshot() {
  const captured = (await chrome.storage.session.get(IPS_CAPTURE))[IPS_CAPTURE];
  if (!captured || !Number.isSafeInteger(captured.at) ||
      Date.now() - captured.at > IPS_CAPTURE_TTL) {
    await chrome.storage.session.remove(IPS_CAPTURE);
    await chrome.alarms.clear(IPS_EXPIRES);
    throw new Error("Abrí la planilla IPS en Chrome y pulsá primero el ícono del asistente en esa pestaña.");
  }
  await chrome.storage.session.remove(IPS_CAPTURE);
  await chrome.alarms.clear(IPS_EXPIRES);
  return captured.snapshot;
}

let pendingOperation = Promise.resolve();
function serialize(operation) {
  const result = pendingOperation.then(operation);
  pendingOperation = result.catch(() => {});
  return result;
}

function parseUrl(value) {
  try { return new URL(value); } catch (_) { return null; }
}

function isSalaryPage(url) {
  const parsed = parseUrl(url);
  return parsed?.origin === REOP && parsed.pathname === SALARY_PATH;
}

// Only a PDF tab chosen with the toolbar can supply the original. Never
// accept a fetch URL or receipt number from the requesting Digit page.
function isFinalPdf(value) {
  const url = parseUrl(value);
  if (url?.origin !== REOP || url.username || url.password || value.length > 1500) return false;
  return /^\/[a-z0-9_./%-]+\.pdf$/i.test(url.pathname) ||
    /^\/(?:[a-z0-9_-]+\/)*liquidacion_(?:terminacion|final|haberes)(?:_[a-z0-9]+)*_(?:pdf|print|recibo|comprobante)\.php$/i.test(url.pathname);
}

async function readFinalPdf() {
  const pending = (await chrome.storage.session.get(FINAL_TAB))[FINAL_TAB];
  const tab = await readPortalTab(pending?.id);
  const error = "Abrí el PDF de terminación de REOP y pulsá el ícono del asistente, o subí el PDF descargado.";
  await chrome.storage.session.remove(FINAL_TAB);
  if (!tab || !isFinalPdf(tab.url) || tab.url !== pending.url || pending.expiresAt <= Date.now()) throw new Error(error);
  const target = new URL(tab.url);
  target.hash = "";
  try {
    const response = await fetch(target.href, {method:"GET", credentials:"include", redirect:"error",
      cache:"no-store", signal:AbortSignal.timeout(15000)});
    if (!response.ok || response.url !== target.href ||
        !/^application\/pdf\b/i.test(response.headers.get("content-type") || "")) throw new Error(error);
    const reader = response.body.getReader();
    let binary = "";
    try {
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        if (binary.length + value.length > 2097152) throw new Error(error);
        for (let i = 0; i < value.length; i += 8192) {
          binary += String.fromCharCode(...value.subarray(i, i + 8192));
        }
      }
    } finally {
      await reader.cancel().catch(() => {});
    }
    if (!binary.startsWith("%PDF-") || (await readPortalTab(tab.id))?.url !== tab.url) throw new Error(error);
    return {pdf:btoa(binary)};
  } catch (_) {
    throw new Error(error);
  } finally {
    await chrome.action.setBadgeText({tabId:tab.id, text:""}).catch(() => {});
  }
}

async function readPortalTab(tabId) {
  if (!Number.isInteger(tabId)) return null;
  try {
    const tab = await chrome.tabs.get(tabId);
    return !tab.incognito && parseUrl(tab.url)?.origin === REOP ? tab : null;
  } catch (_) {
    return null;
  }
}

function injectPortal(tabId) {
  return chrome.scripting.executeScript({target: {tabId}, files: ["salary-list.js", "portal.js"]});
}

async function clearPending() {
  await chrome.storage.session.remove(STATE);
  await chrome.alarms.clear(EXPIRES);
  await chrome.action.setBadgeText({text: ""});
}

async function readPending() {
  const pending = (await chrome.storage.session.get(STATE))[STATE];
  if (!pending || pending.expiresAt > Date.now()) return pending;
  await clearPending();
  return null;
}

async function readTracking() {
  const entries = (await chrome.storage.session.get(TRACKING))[TRACKING] || {};
  const now = Date.now();
  return Object.fromEntries(Object.entries(entries).filter(([, entry]) => entry.expiresAt > now));
}

async function readDelivered() {
  const entries = (await chrome.storage.session.get(DELIVERED))[DELIVERED] || {};
  const now = Date.now();
  return Object.fromEntries(Object.entries(entries).filter(([, expiry]) => Number.isFinite(expiry) && expiry > now));
}
function deliveryKey(entry) {
  return [entry.patronal, entry.period, entry.sha256].join(":");
}
async function rememberDelivery(entry) {
  const entries = await readDelivered();
  entries[deliveryKey(entry)] = Date.now() + DELIVERED_TTL;
  await chrome.storage.session.set({[DELIVERED]: entries});
  await chrome.alarms.create(DELIVERED_EXPIRY, {when: Math.min(...Object.values(entries))});
}

function sameSource(entry, sender) {
  return entry?.sourceTab === sender.tab.id && entry.sourceDocument === sender.documentId;
}

function portalProgress(message, rows) {
  const {phase, valid, errors, imported} = message;
  if (phase === "attached" || phase === "validation-requested") return {phase, rows};
  if (!["processing", "corrections", "prevalidated", "imported"].includes(phase) ||
      ![valid, errors, imported].every(count => Number.isSafeInteger(count) && count >= 0 && count <= rows) ||
      valid + errors > rows || imported > valid ||
      (phase === "corrections" && errors === 0) ||
      (phase === "prevalidated" && (valid !== rows || errors !== 0 || imported !== 0)) ||
      (phase === "imported" && (valid !== rows || errors !== 0 || imported !== rows))) {
    throw new Error("El estado observado en REOP no coincide con el lote.");
  }
  const progress = {phase, rows, valid, errors, imported};
  const {step, jobsAhead} = message;
  if (phase !== "processing" || !["validation-queued", "validating", "import-queued", "importing"].includes(step)) return progress;
  if ((step === "validation-queued" && valid + errors !== 0) || (step === "import-queued" && imported !== 0)) {
    throw new Error("El estado de la cola de REOP no coincide con las filas del lote.");
  }
  progress.step = step;
  if (step.endsWith("-queued") && Number.isSafeInteger(jobsAhead) && jobsAhead >= 0 && jobsAhead <= 999999) {
    progress.jobsAhead = jobsAhead;
  }
  return progress;
}

function reply(operation, readOnly = () => false) {
  return (message, sender, sendResponse) => {
    const run = () => operation(message || {}, sender);
    // Reading a long listing must not block progress reports or expiry of other lots.
    (readOnly(message) ? run() : serialize(run))
      .then(data => sendResponse({ok: true, ...data}))
      .catch(error => sendResponse({ok: false, message: error.message || "La extensión no pudo completar la operación."}));
    return true;
  };
}

async function prepareWorkbook(message) {
  const {batchId, period, patronal, rows, filename, base64, sha256} = message;
  if (!/^\d{1,12}$/.test(batchId) || !/^20\d{2}-(0[1-9]|1[0-2])$/.test(period) ||
      !/^\d{1,20}$/.test(patronal) || !/^[1-9]\d{0,6}$/.test(rows) ||
      typeof filename !== "string" || !/^reop_salarios_[a-zA-Z0-9_-]{1,150}\.xlsx$/.test(filename) ||
      typeof base64 !== "string" || base64.length > 4 * Math.ceil(MAX_BYTES / 3) ||
      !/^[a-f0-9]{64}$/.test(sha256)) {
    throw new Error("La planilla preparada no es válida para el asistente REOP.");
  }
  let binary;
  try { binary = atob(base64); } catch (_) {
    throw new Error("El contenido de la planilla no se pudo leer.");
  }
  if (!binary.startsWith("PK\x03\x04") || binary.length > MAX_BYTES) {
    throw new Error("El asistente requiere un Excel XLSX de hasta 5 MB.");
  }
  const bytes = Uint8Array.from(binary, char => char.charCodeAt(0));
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  const hex = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
  if (hex !== sha256) throw new Error("La huella del Excel no coincide con la del lote de Digit Laboral.");
  return {batchId, period, patronal, rows, filename, base64, sha256, expiresAt: Date.now() + TTL};
}

chrome.runtime.onMessageExternal.addListener(reply(async (message, sender) => {
  const source = parseUrl(sender.url);
  const settlement = /^\/app\/liquidaciones\/[1-9][0-9]*$/.test(source?.pathname);
  if (source?.origin !== APP || (!settlement && ![PATH, RECONCILIATION_PATH, ...BONUS_PATHS].includes(source.pathname)) ||
      sender.frameId !== 0 || !Number.isInteger(sender.tab?.id) || sender.tab.incognito) {
    throw new Error("Abrí Digit Laboral en tu sesión autorizada.");
  }
  if (settlement) {
    if (message.type !== "read-settlement-pdf" || message.protocol !== PROTOCOL) {
      throw new Error("Solo se admite la lectura del PDF de terminación.");
    }
    return readFinalPdf();
  }
  if (BONUS_PATHS.includes(source.pathname)) {
    if (message.type === "bonus-ping") return {bonus:true};
    if (message.type !== "bonus-stage" || message.protocol !== PROTOCOL) throw new Error("Actualizá el asistente para aguinaldos.");
    const {patronal,year,rows,filename,base64,sha256} = message;
    if (!/^\d{1,20}$/.test(patronal) || !Number.isInteger(year) || year < 1900 || year > 2100 ||
        !Number.isSafeInteger(rows) || rows < 1 || rows > 10000 ||
        filename !== `Aguinaldo-${patronal}-${year}.xlsx` ||
        typeof base64 !== "string" || base64.length > 4*Math.ceil(MAX_BYTES/3) || !/^[a-f0-9]{64}$/.test(sha256)) {
      throw new Error("Lote de aguinaldos inválido.");
    }
    const binary=atob(base64);
    if (!binary.startsWith("PK\x03\x04") || binary.length>MAX_BYTES) throw new Error("Excel inválido.");
    const bytes=Uint8Array.from(binary,ch=>ch.charCodeAt(0));
    const digest=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",bytes)),b=>b.toString(16).padStart(2,"0")).join("");
    if (digest!==sha256) throw new Error("La huella del Excel no coincide.");
    const previous=(await chrome.storage.session.get(BONUS_STATE))[BONUS_STATE];
    if (previous?.expiresAt>Date.now()) throw new Error("Ya existe un lote de aguinaldos pendiente. Abrí el importador o aguardá su vencimiento.");
    const key=patronal+":"+year+":"+sha256;
    const delivered=(await chrome.storage.session.get(BONUS_DELIVERED))[BONUS_DELIVERED] || {};
    if (delivered[key]>Date.now()) throw new Error("La misma planilla ya fue adjuntada; verificá REOP antes de repetir.");
    await chrome.storage.session.set({[BONUS_STATE]:{patronal,year,rows,filename,base64,sha256,key,sourceTab:sender.tab.id,expiresAt:Date.now()+TTL}});
    await chrome.alarms.create(BONUS_EXPIRY,{when:Date.now()+TTL});
    return {staged:true};
  }
  if (source.pathname === RECONCILIATION_PATH) {
    if (message.type !== "read-ips-planilla" || message.protocol !== PROTOCOL) {
      throw new Error("Esta pantalla solo permite lectura de la planilla IPS.");
    }
    return {snapshot: await readVisibleIpsSnapshot()};
  }
  if (["salary-context", "read-salary-list"].includes(message.type) && message.protocol === PROTOCOL) {
    const contextOnly = message.type === "salary-context";
    const {period, patronal} = message;
    if (!contextOnly && (!/^20\d{2}-(0[1-9]|1[0-2])$/.test(period) || !/^\d{1,20}$/.test(patronal))) {
      throw new Error("Seleccioná una patronal y un período válidos.");
    }
    const tab = await readPortalTab((await chrome.storage.session.get(PORTAL_TAB))[PORTAL_TAB]);
    const activate = "Abrí Liquidación Salario en REOP y pulsá el ícono del asistente en esa pestaña.";
    if (!tab || !isSalaryPage(tab.url)) {
      if (contextOnly) return {context:{state:"tab"}};
      throw new Error(activate);
    }
    let frame;
    try {
      const target = {tabId: tab.id};
      await chrome.scripting.executeScript({target, files:["salary-list.js"]});
      if (contextOnly) {
        [frame] = await chrome.scripting.executeScript({target, func:() => globalThis.DigitSalaryList.currentAccount()});
        return {context:frame?.result || {state:"tab"}};
      }
      [frame] = await chrome.scripting.executeScript({
        target, args:[patronal, period],
        func:async (employer, month) => {
          try { return {snapshot:await globalThis.DigitSalaryList.read(employer, month)}; }
          catch (error) { return {error:error.message}; }
        },
      });
    } catch (_) {
      if (contextOnly) return {context:{state:"tab"}};
      throw new Error(activate);
    }
    if (!frame?.result?.snapshot) throw new Error(frame?.result?.error || "No se pudo leer el listado de REOP.");
    return frame.result;
  }
  if (message.type === "read-salary-qr" && message.protocol === PROTOCOL) {
    const {patronal, period, candidate} = message;
    if (!/^\d{1,20}$/.test(patronal) || !/^20\d{2}-(0[1-9]|1[0-2])$/.test(period) ||
        typeof candidate !== "string" || candidate.length > 600) throw new Error("Referencia REOP inválida.");
    const tab = await readPortalTab((await chrome.storage.session.get(PORTAL_TAB))[PORTAL_TAB]);
    if (!tab || !isSalaryPage(tab.url)) throw new Error("Abrí Liquidación Salario en REOP y habilitá el asistente.");
    const target = {tabId:tab.id};
    await chrome.scripting.executeScript({target, files:["salary-list.js"]});
    const [frame] = await chrome.scripting.executeScript({target,args:[patronal,candidate],
      func:async (employer,link) => {
        try { return {evidence:await globalThis.DigitSalaryList.readReceipt(employer,link)}; }
        catch(error) { return {error:error.message}; }
      }});
    if (!frame?.result?.evidence) throw new Error(frame?.result?.error || "No se pudo recuperar el comprobante.");
    return frame.result;
  }
  const existing = await readPending();
  if (message.type === "ping") {
    return {protocol: PROTOCOL, busy: Boolean(existing), separateWindows: true, tracking: true, directPrevalidation: true, startFromDigit: true, resume: true, salaryList: true, salaryContext: true, salaryQr: true};
  }
  if (message.type === "resume") {
    if (!/^[A-Za-z0-9_-]{32,100}$/.test(message.resumeKey || "")) {
      throw new Error("Volvé a abrir el lote desde Digit Laboral.");
    }
    const entries = await readTracking();
    const match = Object.values(entries).find(entry =>
      entry.batchId === message.batchId && entry.resumeKey === message.resumeKey);
    if (!match) return {active: false};
    match.sourceTab = sender.tab.id;
    match.sourceDocument = sender.documentId;
    await chrome.storage.session.set({[TRACKING]: entries});
    return {active: true, progress: match.progress};
  }
  if (message.type === "status" || message.type === "open-portal") {
    const entries = await readTracking();
    const track = Object.entries(entries).find(([, entry]) => entry.batchId === message.batchId && sameSource(entry, sender));
    const waiting = existing?.batchId === message.batchId && sameSource(existing, sender);
    if (message.type === "status") {
      return {active: Boolean(track || waiting), progress: track?.[1].progress || null,
        review: waiting ? existing.review : track && !track[1].targetDocument ? "portal" : null};
    }
    if (!track && !waiting) throw new Error("Abrí REOP para revisar el lote.");
    const tabId = track ? Number(track[0]) : existing.targetTab ?? (await chrome.storage.session.get(PORTAL_TAB))[PORTAL_TAB];
    const tab = await readPortalTab(tabId);
    if (tab) {
      await chrome.tabs.update(tab.id, {active: true});
      await chrome.windows.update(tab.windowId, {focused: true});
    } else {
      await chrome.tabs.create({url: REOP + SALARY_PATH});
    }
    return {};
  }
  if (message.type !== "stage" || message.protocol !== PROTOCOL) {
    throw new Error("Actualizá la extensión de Digit Laboral.");
  }
  if (existing) throw new Error("Ya hay un lote pendiente. Adjuntalo o descartalo desde el asistente en REOP.");
  // The pending handoff is consumed after delivery, but the workbook stays in tracking.
  // Deduplicate the same workbook even across new batch IDs; corrected files have a different hash.
  const delivered = await readDelivered();
  const alreadyDelivered = Boolean(delivered[deliveryKey(message)]) || Object.values(await readTracking()).some(entry =>
    entry.patronal === message.patronal && entry.period === message.period &&
    entry.sha256 === message.sha256);
  if (alreadyDelivered) {
    throw new Error("Esta misma planilla ya fue entregada a REOP. Revisá su seguimiento antes de otra carga.");
  }
  const pending = {
    ...await prepareWorkbook(message),
    sourceTab: sender.tab.id,
    sourceDocument: sender.documentId,
    autoPrevalidate: message.prevalidate === true,
    resumeKey: /^[A-Za-z0-9_-]{32,100}$/.test(message.resumeKey || "") ? message.resumeKey : "",
  };
  const tab = pending.autoPrevalidate ? await readPortalTab((await chrome.storage.session.get(PORTAL_TAB))[PORTAL_TAB]) : null;
  if (tab && isSalaryPage(tab.url) && tab.status !== "loading" && !tab.discarded && !tab.frozen) {
    pending.targetTab = tab.id;
  }
  await chrome.storage.session.set({[STATE]: pending});
  await chrome.alarms.create(EXPIRES, {when: pending.expiresAt});
  await chrome.action.setBadgeText({text: "1"});
  if (pending.targetTab !== undefined) {
    try {
      await injectPortal(pending.targetTab);
      return {batchId: pending.batchId, autoStarted: true};
    } catch (_) {
      delete pending.targetTab;
      await chrome.storage.session.set({[STATE]: pending});
    }
  }
  return {batchId: pending.batchId, autoStarted: false};
}, message => ["salary-context", "read-salary-list", "read-salary-qr"].includes(message?.type)));

// Attach only to a visible, unambiguous aguinaldo importer in the operator's
// authenticated tab. Never click a final submit or guess a government endpoint.
function attachBonusWorkbook(batch) {
  const fold=s=>String(s||"").normalize("NFD").replace(/[\u0300-\u036f]/g,"").toLowerCase().replace(/\s+/g," ").trim();
  const visible=e=>e.getClientRects().length>0 && getComputedStyle(e).visibility!=="hidden";
  if(location.origin!=="https://regobpat.mtess.gov.py" || document.querySelector('input[type="password"]')) return {attached:false};
  const account=/\busuario\b(?:(?!\busuario\b).){0,80}?\bcon\s+(?:nro\.?|n\.?\s*[°º]|numero)\s*patronal\s*:?\s*(\d{1,20})\b(?![.\/-]\d)/g;
  const numbers=new Set(Array.from(fold(document.body?.innerText).matchAll(account),m=>m[1]));
  if(numbers.size!==1 || !numbers.has(batch.patronal)) return {attached:false,reason:"Patronal no verificada"};
  const panels=[...document.querySelectorAll('[role="dialog"],dialog,.modal')].filter(visible);
  const candidates=panels.filter(panel=>{
    const label=fold(panel.innerText);
    return /aguinaldo/.test(label) && /import|planilla/.test(label) && !/recibo salarial|liquidacion de salarios/.test(label);
  });
  if(candidates.length!==1) return {attached:false,reason:"Abrí el importador de aguinaldo"};
  const files=[...candidates[0].querySelectorAll('input[type="file"]')].filter(e=>!e.disabled && visible(e));
  if(files.length!==1 || files[0].files?.length) return {attached:false,reason:"Archivo no identificable o ya adjuntado"};
  const input=files[0];
  try {
    if(input.form?.action && new URL(input.form.action,location.href).origin!==location.origin) return {attached:false};
    const transfer=new DataTransfer();
    transfer.items.add(new File([Uint8Array.from(atob(batch.base64),ch=>ch.charCodeAt(0))],batch.filename,{type:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}));
    input.files=transfer.files;
    input.dispatchEvent(new Event("input",{bubbles:true}));
    input.dispatchEvent(new Event("change",{bubbles:true}));
    return {attached:true};
  } catch (_) {return {attached:false,reason:"El portal rechazó el archivo"};}
}

async function transferBonus(tab) {
  const batch=(await chrome.storage.session.get(BONUS_STATE))[BONUS_STATE];
  if(!batch) return;
  if(batch.expiresAt<=Date.now()) {await chrome.storage.session.remove(BONUS_STATE);return;}
  if(!Number.isInteger(tab?.id) || tab.incognito || parseUrl(tab.url)?.origin!==REOP || isSalaryPage(tab.url)) return;
  const [frame]=await chrome.scripting.executeScript({target:{tabId:tab.id},func:attachBonusWorkbook,args:[batch]});
  if(!frame?.result?.attached) {
    await chrome.action.setBadgeText({tabId:tab.id,text:"!"});
    await chrome.action.setTitle({tabId:tab.id,title:frame?.result?.reason || "No se identificó el importador de aguinaldos"});
    return;
  }
  const delivered=(await chrome.storage.session.get(BONUS_DELIVERED))[BONUS_DELIVERED] || {};
  const entries=Object.fromEntries(Object.entries(delivered).filter(([,expiry])=>expiry>Date.now()));
  entries[batch.key]=Date.now()+DELIVERED_TTL;
  await chrome.storage.session.set({[BONUS_DELIVERED]:entries});
  await chrome.storage.session.remove(BONUS_STATE);
  await chrome.alarms.clear(BONUS_EXPIRY);
  await chrome.action.setBadgeText({tabId:tab.id,text:"OK"});
  await chrome.action.setTitle({tabId:tab.id,title:"Excel adjuntado. Revisá y prevalidá en REOP."});
}

function openPortal(tab) {
  if (isIpsSheetPage(tab?.url)) return captureIpsWithActiveTab(tab);
  if (!Number.isInteger(tab.id) || tab.incognito || parseUrl(tab.url)?.origin !== REOP) {
    if (Number.isInteger(tab.id)) {
      chrome.action.setBadgeText({tabId: tab.id, text: "REOP"}).catch(() => {});
      chrome.action.setTitle({tabId: tab.id, title: "Abrí REOP para usar la planilla preparada"}).catch(() => {});
    }
    return;
  }
  // Remember only the salary tab the operator activates through the toolbar.
  return serialize(async () => {
    if (isFinalPdf(tab.url)) {
      await chrome.storage.session.set({[FINAL_TAB]:{id:tab.id, url:tab.url, expiresAt:Date.now()+120000}});
      await chrome.action.setBadgeText({tabId:tab.id, text:"PDF"});
      await chrome.action.setTitle({tabId:tab.id, title:"En Digit, elegí Traer PDF de REOP dentro de la liquidación final."});
      return;
    }
    if (!isSalaryPage(tab.url)) return transferBonus(tab);
    const pending = await readPending();
    await chrome.storage.session.set({[PORTAL_TAB]: tab.id});
    if (pending) {
      const {targetDocument, ...unbound} = pending;
      await chrome.storage.session.set({[STATE]: {...unbound, targetTab: tab.id}});
    } else {
      // An explicit toolbar click reauthorizes tracking after REOP reloads.
      const entries = await readTracking();
      const entry = entries[tab.id];
      if (entry && !entry.targetDocument) {
        entry.rebindAllowed = true;
        await chrome.storage.session.set({[TRACKING]: entries});
      }
    }
  }).then(() => isSalaryPage(tab.url) ? injectPortal(tab.id) : undefined).catch(() => chrome.action.setBadgeText({tabId: tab.id, text: "!"}).catch(() => {}));
}
chrome.action.onClicked.addListener(openPortal);

chrome.runtime.onMessage.addListener(reply(async (message, sender) => {
  if (!isSalaryPage(sender.url) || sender.frameId !== 0 || !Number.isInteger(sender.tab?.id) || sender.tab.incognito) {
    throw new Error("Abrí el asistente desde la pestaña oficial de REOP.");
  }
  if (message.type === "progress") {
    const entries = await readTracking();
    const entry = entries[sender.tab.id];
    if (!entry || entry.targetDocument !== sender.documentId || entry.batchId !== message.batchId) {
      throw new Error("El seguimiento de este lote terminó.");
    }
    const progress = portalProgress(message, entry.rows);
    if (entry.progress?.phase !== "imported") {
      entry.progress = progress;
      await chrome.storage.session.set({[TRACKING]: entries});
    }
    return {};
  }
  const pending = await readPending();
  if (message.type === "info" && pending?.targetTab !== sender.tab.id) {
    const entries = await readTracking();
    const entry = entries[sender.tab.id];
    if (entry && (entry.targetDocument === sender.documentId || (!entry.targetDocument && entry.rebindAllowed))) {
      if (!entry.targetDocument) {
        entry.targetDocument = sender.documentId;
        delete entry.rebindAllowed;
        await chrome.storage.session.set({[TRACKING]: entries});
      }
      const {batchId, period, patronal, rows, filename, progress, expiresAt} = entry;
      return {batchId, period, patronal, rows, filename, progress, expiresAt, tracking: true};
    }
  }
  if (!pending && message.type === "info" && (await chrome.storage.session.get(PORTAL_TAB))[PORTAL_TAB] === sender.tab.id) {
    return {ready: true};
  }
  if (!pending) throw new Error("Prepará un lote en Digit Laboral y abrí el asistente en REOP.");
  if (pending.targetTab !== sender.tab.id) throw new Error("Volvé a abrir el asistente en esta pestaña de REOP.");
  if (message.type === "info") {
    const {batchId, period, patronal, rows, expiresAt, autoPrevalidate} = pending;
    await chrome.storage.session.set({[STATE]: {...pending, targetDocument: sender.documentId, autoPrevalidate: false}});
    return {batchId, period, patronal, rows, expiresAt, autoPrevalidate};
  }
  if (message.batchId !== pending.batchId || pending.targetDocument !== sender.documentId) {
    throw new Error("El lote cambió. Abrí el asistente otra vez.");
  }
  if (message.type === "review-needed") {
    if (!["patronal", "active-job", "importer", "login"].includes(message.reason)) {
      throw new Error("No se pudo interpretar el estado del asistente.");
    }
    await chrome.storage.session.set({[STATE]: {...pending, review: message.reason}});
    return {};
  }
  if (message.type === "discard") {
    await clearPending();
    return {};
  }
  if (message.type !== "take" || String(message.patronal).trim() !== pending.patronal) {
    throw new Error("La patronal abierta en REOP no coincide con la planilla.");
  }
  const {batchId, period, patronal, rows, sourceTab, sourceDocument, resumeKey} = pending;
  const filename = pending.filename.replace(/\.xlsx$/, `_lote-${batchId}.xlsx`);
  const expiresAt = Date.now() + TRACKING_TTL;
  const entries = await readTracking();
  entries[sender.tab.id] = {
    batchId, period, patronal, rows: Number(rows), filename, sha256: pending.sha256,
    sourceTab, sourceDocument, resumeKey,
    targetDocument: sender.documentId, expiresAt, progress: null,
  };
  await chrome.storage.session.set({[TRACKING]: entries});
  await rememberDelivery(pending);
  await clearPending();
  return {base64: pending.base64, filename, expiresAt};
}));

chrome.alarms.onAlarm.addListener(alarm => {
  if (alarm.name === EXPIRES) serialize(readPending).catch(() => {});
  if (alarm.name === BONUS_EXPIRY) serialize(() => chrome.storage.session.remove(BONUS_STATE)).catch(() => {});
  if (alarm.name === DELIVERED_EXPIRY) serialize(async () => {
    const entries = await readDelivered();
    await chrome.storage.session.set({[DELIVERED]: entries});
    if (Object.keys(entries).length) await chrome.alarms.create(DELIVERED_EXPIRY, {when: Math.min(...Object.values(entries))});
  }).catch(() => {});
  if (alarm.name === IPS_EXPIRES) {
    serialize(() => chrome.storage.session.remove(IPS_CAPTURE)).catch(() => {});
  }
});

function clearForTab(tabId, removed = false) {
  serialize(async () => {
    if ((await chrome.storage.session.get(FINAL_TAB))[FINAL_TAB]?.id === tabId) {
      await chrome.storage.session.remove(FINAL_TAB);
    }
    const bonus=(await chrome.storage.session.get(BONUS_STATE))[BONUS_STATE];
    if (bonus?.sourceTab===tabId) await chrome.storage.session.remove(BONUS_STATE);
    const pending = await readPending();
    if (pending?.sourceTab === tabId) {
      await clearPending();
    } else if (pending?.targetTab === tabId) {
      const {targetTab, targetDocument, ...unbound} = pending;
      await chrome.storage.session.set({[STATE]: {...unbound, review: "portal"}});
    }
    const entries = await readTracking();
    const remaining = Object.entries(entries).filter(([target, entry]) =>
      !(Number(target) === tabId && removed) && (entry.sourceTab !== tabId || Boolean(entry.resumeKey)));
    for (const [target, entry] of remaining) {
      if (Number(target) === tabId) {
        delete entry.targetDocument;
        delete entry.rebindAllowed;
      }
    }
    await chrome.storage.session.set({[TRACKING]: Object.fromEntries(remaining)});
    if (removed && (await chrome.storage.session.get(PORTAL_TAB))[PORTAL_TAB] === tabId) {
      await chrome.storage.session.remove(PORTAL_TAB);
    }
  }).catch(() => {});
}
chrome.tabs.onRemoved.addListener(tabId => clearForTab(tabId, true));
chrome.tabs.onUpdated.addListener((tabId, change) => {
  if (change.status === "loading") clearForTab(tabId);
});
