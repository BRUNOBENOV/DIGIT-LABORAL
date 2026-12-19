'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {createHash, webcrypto} = require('node:crypto');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const worker = readFileSync(join(__dirname, '../../app/reop_browser_extension/worker.js'), 'utf8');
const source = {
  url: 'https://digit-laboral-app.onrender.com/app/compliance/salary-import?period=2026-10',
  frameId: 0, documentId: 'source-doc', tab: {id: 4, windowId: 1},
};
const portal = {
  url: 'https://regobpat.mtess.gov.py/liquidacion_salario_list.php',
  frameId: 0, documentId: 'portal-doc', tab: {id: 5, windowId: 2},
};
const ipsSender = {
  url: 'https://digit-laboral-app.onrender.com/app/compliance/portal-reconciliation?period=2026-10',
  frameId: 0, documentId: 'ips-source', tab: {id: 8, windowId: 1},
};
const ipsTab = {
  id: 10, windowId: 2, status: 'complete', incognito: false,
  url: 'https://servicios.ips.gov.py/newrei/rei/Gestion/ConsultaPlanillas',
};
const ipsSnapshot = {
  source: 'IPS_REI', patronal: '0905-61-00498', period: '2026-10',
  rows: [{document: '6686557', name: 'Alejandro QA', days_ips: 2,
    salary_real_ips: 202933, salary_paid_ips: 202933, movement: 'ENTRADA'}],
};
const bytes = Buffer.from('PK\x03\x04 synthetic workbook');
const stage = {
  type: 'stage', protocol: 1, batchId: '7', period: '2026-10', patronal: '000123', rows: '2',
  filename: 'reop_salarios_800000-0_2026-10.xlsx', base64: bytes.toString('base64'),
  sha256: createHash('sha256').update(bytes).digest('hex'),
};

function extension({beforeList = async () => {}, account = '000123', bonusAttach = false, getPdf} = {}) {
  const listeners = {};
  const event = name => ({addListener: handler => { listeners[name] = handler; }});
  const data = {};
  const injected = [];
  const openTabs = new Map();
  const tabActions = [];
  let time = 0;
  const chrome = {
    storage: {session: {
      get: async key => ({[key]: data[key]}),
      set: async values => { Object.assign(data, values); },
      remove: async key => { delete data[key]; },
    }},
    alarms: {clear: async () => true, create: async () => {}, onAlarm: event('alarm')},
    runtime: {onMessageExternal: event('external'), onMessage: event('internal')},
    action: {onClicked: event('click'), setBadgeText: async () => {}, setTitle: async () => {}},
    scripting: {executeScript: async ({target, args, func}) => {
      injected.push(target.tabId);
      if (func && args?.length === 1 && args[0]?.filename?.startsWith('Aguinaldo-')) return [{result:{attached:bonusAttach}}];
      if (args?.length === 2) {
        const [patronal, period] = args;
        await beforeList();
        return [{result: {snapshot: {source:'REOP', patronal, period, total:0, inspected:0, complete:true, records:[]}}}];
      }
      if (func && !target.allFrames) return [{result:{state:'ready', patronal:account}}];
      return target.allFrames ? [{result: ipsSnapshot}] : undefined;
    }},
    tabs: {
      query: async () => [ipsTab],
      get: async id => {
        if (!openTabs.has(id)) throw new Error('Tab closed');
        return openTabs.get(id);
      },
      update: async (id, update) => { tabActions.push(['update', id, update.active]); },
      create: async ({url}) => { tabActions.push(['open', url]); },
      onRemoved: event('removed'), onUpdated: event('updated'),
    },
    windows: {update: async (id, update) => { tabActions.push(['focus', id, update.focused]); }},
  };
  vm.runInNewContext(worker, {chrome, URL, atob, btoa, AbortSignal, fetch:getPdf, crypto: webcrypto, Date: {now: () => time}});
  const send = (eventName, message, sender) => new Promise(resolve => {
    assert.equal(listeners[eventName](message, sender, resolve), true);
  });
  return {
    external: (message, sender = source) => send('external', message, sender),
    internal: (message, sender = portal) => send('internal', message, sender),
    click: (sender = portal) => {
      const tab = {...sender.tab, url: sender.url};
      openTabs.set(tab.id, tab);
      return listeners.click(tab);
    },
    revoke: id => { openTabs.get(id).url = undefined; },
    navigate: tabId => listeners.updated(tabId, {status: 'loading'}),
    expire: () => { time += 10 * 60 * 1000; listeners.alarm({name: 'digit-reop-expiry'}); },
    injected,
    tabActions,
  };
}

test('consulta el listado desde Digit solo en la pestaña habilitada y conserva la cola', async () => {
  const bridge = extension();
  const read = {type:'read-salary-list', protocol:1, patronal:'123456', period:'2026-10'};
  assert.equal((await bridge.external({type:'ping'})).salaryList, true);
  assert.equal((await bridge.external(read)).ok, false);
  await bridge.click();
  assert.equal((await bridge.external(read, ipsSender)).ok, false);
  assert.equal((await bridge.external(read, {...source, frameId:1})).ok, false);
  assert.equal((await bridge.external({...read, period:'2026-13'})).ok, false);
  const seen = await bridge.external(read);
  assert.equal(seen.ok, true);
  assert.equal(seen.snapshot.patronal, read.patronal);
  assert.deepEqual(bridge.tabActions, []);
  assert.equal((await bridge.external({type:'ping'})).busy, false);
});

test('la conexión indica la patronal de la pestaña habilitada sin iniciar una carga', async () => {
  const bridge = extension();
  const request = {type:'salary-context', protocol:1};
  assert.equal((await bridge.external(request)).context.state, 'tab');
  await bridge.click();
  const reply = await bridge.external(request);
  assert.equal(reply.context.patronal, '000123');
  assert.equal(reply.snapshot, undefined);
  assert.deepEqual(bridge.tabActions, []);
  assert.equal((await bridge.external(request, ipsSender)).ok, false);
  assert.equal((await bridge.external(request, {...source,frameId:1})).ok, false);
  bridge.revoke(portal.tab.id);
  assert.equal((await bridge.external(request)).context.state, 'tab');
  assert.equal((await bridge.external({type:'ping'})).busy, false);
});

test('el seguimiento de un lote responde mientras REOP sigue paginando el listado', {timeout:3000}, async () => {
  let started, finish;
  const reading = new Promise(resolve => { started = resolve; });
  const network = new Promise(resolve => { finish = resolve; });
  const bridge = extension({beforeList:() => { started(); return network; }});
  await bridge.click();
  const list = bridge.external({type:'read-salary-list', protocol:1, period:stage.period, patronal:stage.patronal});
  await reading;
  try {
    assert.equal((await bridge.external({type:'status', batchId:'7'})).active, false);
  } finally { finish(); }
  assert.equal((await list).snapshot.complete, true);
});

test('la planilla sale a la pestaña REOP activada, incluso en otra ventana, con la patronal correcta', async () => {
  const bridge = extension();
  const secondWindow = {...portal, tab: {id: 6, windowId: 2}};
  assert.equal((await bridge.external(stage, {...source, frameId: 1})).ok, false);
  assert.equal((await bridge.external(stage, {...source, url: source.url.replace('https:', 'http:')})).ok, false);
  assert.equal((await bridge.external({...stage, sha256: '0'.repeat(64)})).ok, false);
  assert.equal((await bridge.external(stage)).ok, true);
  const capabilities = await bridge.external({type: 'ping'});
  assert.equal(capabilities.separateWindows, true);
  assert.equal(capabilities.directPrevalidation, true);
  assert.equal((await bridge.external(stage)).ok, false);
  assert.equal((await bridge.internal({type: 'info'})).ok, false);
  await bridge.click({...portal, url: 'https://regobpat.mtess.gov.py.example.test/salary'});
  await bridge.click({...portal, tab: {...portal.tab, incognito: true}});
  assert.deepEqual(bridge.injected, []);
  await bridge.click();
  assert.equal((await bridge.internal({type: 'info'})).ok, true);
  assert.equal((await bridge.internal({type: 'info'}, secondWindow)).ok, false);
  await bridge.click(secondWindow);
  const info = await bridge.internal({type: 'info'}, secondWindow);
  assert.equal(info.patronal, '000123');
  assert.equal(info.base64, undefined);
  const take = {type: 'take', batchId: stage.batchId, patronal: stage.patronal};
  assert.equal((await bridge.internal({...take, patronal: '123'}, secondWindow)).ok, false);
  assert.equal((await bridge.internal(take)).ok, false);
  const results = await Promise.all([bridge.internal(take, secondWindow), bridge.internal(take, secondWindow)]);
  assert.equal(results.filter(result => result.ok).length, 1);
  assert.equal(results.find(result => result.ok).base64, stage.base64);
  assert.equal(results.find(result => result.ok).filename, 'reop_salarios_800000-0_2026-10_lote-7.xlsx');
  assert.equal((await bridge.external({type: 'ping'})).busy, false);
  const resumed = await bridge.internal({type: 'info'}, secondWindow);
  assert.equal(resumed.tracking, true);
  assert.equal(resumed.base64, undefined);
});

test('bloquea entregar dos veces el mismo Excel y permite una planilla corregida', async () => {
  const bridge = extension();
  assert.equal((await bridge.external(stage)).ok, true);
  await bridge.click();
  assert.equal((await bridge.internal({type: 'info'})).ok, true);
  const take = {type: 'take', batchId: stage.batchId, patronal: stage.patronal};
  assert.equal((await bridge.internal(take)).ok, true);
  for (const attempt of [stage, {...stage, batchId: '8'}]) {
    const duplicate = await bridge.external(attempt);
    assert.equal(duplicate.ok, false);
    assert.match(duplicate.message, /misma planilla ya fue entregada a REOP/);
  }
  const revised = Buffer.from('PK\x03\x04 corrected synthetic workbook');
  assert.equal((await bridge.external({
    ...stage, base64: revised.toString('base64'),
    sha256: createHash('sha256').update(revised).digest('hex'),
  })).ok, true);
});

test('el resultado observado queda vinculado al lote y a los documentos de origen y destino', async () => {
  const bridge = extension();
  const poll = {type: 'status', batchId: stage.batchId};
  const report = {type: 'progress', batchId: stage.batchId};
  assert.equal((await bridge.external(stage)).ok, true);
  assert.equal((await bridge.external(poll)).active, true);
  await bridge.click();
  assert.equal((await bridge.internal({type: 'info'})).ok, true);
  assert.equal((await bridge.internal({type: 'take', batchId: stage.batchId, patronal: stage.patronal})).ok, true);
  assert.equal((await bridge.internal({...report, phase: 'attached'}, {...portal, documentId: 'other-doc'})).ok, false);
  assert.equal((await bridge.internal({...report, phase: 'attached'})).ok, true);
  assert.equal((await bridge.external({...poll, batchId: '9'})).active, false);
  assert.equal((await bridge.external(poll, {...source, documentId: 'other-doc'})).active, false);
  assert.equal((await bridge.external(poll, {...source, tab: {id: 20, windowId: 1}})).active, false);
  assert.equal((await bridge.internal({...report, phase: 'imported', valid: 2, errors: 0, imported: 3})).ok, false);
  assert.equal((await bridge.internal({...report, phase: 'corrections', valid: 1, errors: 1, imported: 0, detail: 'dato no transferible'})).ok, true);
  const observed = (await bridge.external(poll)).progress;
  assert.equal(observed.errors, 1);
  assert.equal(observed.detail, undefined);
  assert.equal((await bridge.internal({...report, phase: 'imported', valid: 2, errors: 0, imported: 2})).ok, true);
  await bridge.internal({...report, phase: 'attached'});
  assert.equal((await bridge.external(poll)).progress.phase, 'imported');
  bridge.navigate(portal.tab.id);
  assert.equal((await bridge.external(poll)).active, true);
  assert.equal((await bridge.external(poll)).review, "portal");
  const refreshed = {...portal, documentId: 'portal-reloaded'};
  assert.equal((await bridge.internal({...report, phase: 'attached'}, refreshed)).ok, false);
  await bridge.click(refreshed);
  const resumed = await bridge.internal({type: 'info'}, refreshed);
  assert.equal(resumed.tracking, true);
  assert.equal(resumed.progress.phase, 'imported');
});

test('la copia temporal se descarta por vencimiento o al salir de la vista previa', async () => {
  const bridge = extension();
  assert.equal((await bridge.external(stage)).ok, true);
  bridge.expire();
  assert.equal((await bridge.external({type: 'ping'})).busy, false);
  assert.equal((await bridge.external(stage)).ok, true);
  bridge.navigate(source.tab.id);
  assert.equal((await bridge.external({type: 'ping'})).busy, false);
});

test('retoma un lote después de recargar únicamente con su clave de recuperación', async () => {
  const bridge = extension();
  const resumeKey = 'a'.repeat(43);
  const reloaded = {...source, documentId: 'reloaded-doc'};
  assert.equal((await bridge.external({...stage, resumeKey})).ok, true);
  await bridge.click();
  assert.equal((await bridge.internal({type: 'info'})).ok, true);
  await bridge.internal({type: 'take', batchId: stage.batchId, patronal: stage.patronal});
  await bridge.internal({type: 'progress', batchId: stage.batchId, phase: 'prevalidated', valid: 2, errors: 0, imported: 0});
  bridge.navigate(source.tab.id);
  assert.equal((await bridge.external({type: 'status', batchId: stage.batchId}, reloaded)).active, false);
  assert.equal((await bridge.external({type: 'resume', batchId: stage.batchId, resumeKey: 'b'.repeat(43)}, reloaded)).active, false);
  const resumed = await bridge.external({type: 'resume', batchId: stage.batchId, resumeKey}, reloaded);
  assert.equal(resumed.active, true);
  assert.equal(resumed.progress.phase, 'prevalidated');
  assert.equal((await bridge.external({type: 'status', batchId: stage.batchId}, source)).active, false);
  assert.equal((await bridge.external({type: 'status', batchId: stage.batchId}, reloaded)).active, true);
});

test('publica la cola del lote y descarta detalles o conteos que no corresponden a esa etapa', async () => {
  const bridge = extension();
  const batch = {batchId: stage.batchId};
  const poll = {type: 'status', ...batch};
  const report = {type: 'progress', phase: 'processing', valid: 0, errors: 0, imported: 0, ...batch};
  assert.equal((await bridge.external(stage)).ok, true);
  await bridge.click();
  assert.equal((await bridge.internal({type: 'info'})).ok, true);
  assert.equal((await bridge.internal({type: 'take', patronal: stage.patronal, ...batch})).ok, true);
  assert.equal((await bridge.internal({...report, step: 'validation-queued', jobsAhead: 3, valid: 1})).ok, false);
  assert.equal((await bridge.internal({...report, step: 'validation-queued', jobsAhead: 3, detail: 'texto ajeno'})).ok, true);
  const queued = (await bridge.external(poll)).progress;
  assert.equal(queued.step, 'validation-queued');
  assert.equal(queued.jobsAhead, 3);
  assert.equal(queued.detail, undefined);
  assert.equal((await bridge.internal({...report, step: 'validation-queued', jobsAhead: -1})).ok, true);
  assert.equal((await bridge.external(poll)).progress.jobsAhead, undefined);
  assert.equal((await bridge.internal({...report, step: 'validating', valid: 1, jobsAhead: 3})).ok, true);
  assert.equal((await bridge.external(poll)).progress.jobsAhead, undefined);
  assert.equal((await bridge.internal({...report, step: 'import-queued', valid: 2, jobsAhead: 1})).ok, true);
  assert.equal((await bridge.external(poll)).progress.step, 'import-queued');
});

test('prevalida desde Digit Laboral en la pestaña elegida y entrega el lote a un solo documento', async () => {
  const bridge = extension();
  const batch = {batchId: stage.batchId};
  const open = {type: 'open-portal', ...batch};
  await bridge.click();
  assert.equal((await bridge.internal({type: 'info'})).ready, true);
  assert.equal((await bridge.external({...stage, prevalidate: true})).autoStarted, true);
  assert.deepEqual(bridge.injected, [portal.tab.id, portal.tab.id]);
  assert.equal((await bridge.internal({type: 'info'}, {...portal, url: new URL('/login.php', portal.url).href})).ok, false);
  assert.equal((await bridge.internal({type: 'info'})).autoPrevalidate, true);
  assert.equal((await bridge.internal({type: 'info'})).autoPrevalidate, false);
  const take = {type: 'take', ...batch, patronal: stage.patronal};
  assert.equal((await bridge.internal(take, {...portal, documentId: 'new-doc'})).ok, false);
  assert.equal((await bridge.internal({type: 'review-needed', ...batch, reason: 'active-job'})).ok, true);
  assert.equal((await bridge.external({type: 'status', ...batch})).review, 'active-job');
  assert.equal((await bridge.external(open, {...source, documentId: 'other-doc'})).ok, false);
  assert.equal((await bridge.internal(take)).ok, true);
  assert.equal((await bridge.external(open)).ok, true);
  assert.deepEqual(bridge.tabActions, [['update', portal.tab.id, true], ['focus', portal.tab.windowId, true]]);
});

test('conserva el lote si Chrome revocó el acceso y arranca al pulsar el ícono en REOP', async () => {
  const bridge = extension();
  await bridge.click();
  bridge.revoke(portal.tab.id);
  assert.equal((await bridge.external({...stage, prevalidate: true})).autoStarted, false);
  assert.deepEqual(bridge.injected, [portal.tab.id]);
  assert.equal((await bridge.internal({type: 'info'})).ok, false);
  assert.equal((await bridge.external({type: 'open-portal', batchId: stage.batchId})).ok, true);
  assert.deepEqual(bridge.tabActions, [['open', portal.url]]);
  await bridge.click();
  assert.equal((await bridge.internal({type: 'info'})).autoPrevalidate, true);
  bridge.navigate(portal.tab.id);
  assert.equal((await bridge.external({type: 'status', batchId: stage.batchId})).review, 'portal');
});


test('captura IPS con activeTab explícito, consumo único y ningún envío', async () => {
  const bridge = extension();
  assert.equal((await bridge.external({type:'read-ips-planilla',protocol:1})).ok, false);
  assert.equal((await bridge.external({type:'stage',protocol:1}, ipsSender)).ok, false);
  assert.equal((await bridge.external({type:'read-ips-planilla',protocol:1}, ipsSender)).ok, false);
  await bridge.click({url: ipsTab.url, tab: ipsTab});
  const result = await bridge.external({type:'read-ips-planilla',protocol:1}, ipsSender);
  assert.equal(result.ok, true);
  assert.equal(result.snapshot.source, 'IPS_REI');
  assert.equal(result.snapshot.rows[0].salary_paid_ips, 202933);
  assert.deepEqual(bridge.injected, [ipsTab.id]);
  assert.deepEqual(bridge.tabActions, []);
  assert.equal((await bridge.external({type:'read-ips-planilla',protocol:1}, ipsSender)).ok, false);
});


test('mantiene la huella de una planilla anterior al entregar una rectificación en la misma pestaña', async () => {
  const bridge = extension();
  async function deliver(workbook) {
    assert.equal((await bridge.external(workbook)).ok, true);
    await bridge.click();
    assert.equal((await bridge.internal({type:'info'})).ok,true);
    assert.equal((await bridge.internal({type:'take', batchId:workbook.batchId,patronal:workbook.patronal})).ok,true);
  }
  await deliver(stage);
  const revised=Buffer.from('PK\x03\x04 correction synthetic workbook');
  await deliver({...stage,batchId:'8',base64:revised.toString('base64'),sha256:createHash('sha256').update(revised).digest('hex')});
  const duplicate=await bridge.external({...stage,batchId:'9'});
  assert.equal(duplicate.ok,false);
  assert.match(duplicate.message,/misma planilla ya fue entregada/);
});


test('aguinaldo handoff uses only its own source and portal, rejects altered bytes and duplicate handoff', async () => {
  const bridge = extension({bonusAttach:true});
  const bonusSource = {...source,url:'https://digit-laboral-app.onrender.com/app/compliance/aguinaldo-import?year=2026'};
  const bonusPortal = {...portal,url:'https://regobpat.mtess.gov.py/aguinaldo_list.php'};
  const batch={type:'bonus-stage',protocol:1,patronal:'000123',year:2026,rows:2,
    filename:'Aguinaldo-000123-2026.xlsx',base64:stage.base64,sha256:stage.sha256};
  assert.equal((await bridge.external({type:'bonus-ping'},bonusSource)).bonus,true);
  assert.equal((await bridge.external(batch,source)).ok,false);
  assert.equal((await bridge.external({...batch,sha256:'0'.repeat(64)},bonusSource)).ok,false);
  assert.equal((await bridge.external(batch,bonusSource)).staged,true);
  assert.equal((await bridge.external(batch,bonusSource)).ok,false);
  await bridge.click(portal);
  assert.equal((await bridge.external(batch,bonusSource)).ok,false);
  await bridge.click(bonusPortal);
  assert.equal((await bridge.external(batch,bonusSource)).ok,false);
});

test('el PDF de terminación requiere pestaña de REOP habilitada, origen, acción y plazo', async () => {
  const calls = [];
  const sender = {...source, url:'https://digit-laboral-app.onrender.com/app/liquidaciones/7'};
  const pdf = {...portal, url:'https://regobpat.mtess.gov.py/recibos/terminacion.pdf#page=2'};
  const read = {type:'read-settlement-pdf',protocol:1};
  const bridge = extension({getPdf:async (url, options) => {
    calls.push([url,options.method,options.redirect]);
    return {ok:true,url,headers:new Headers({'content-type':'application/pdf'}),body:new Response('%PDF-1.7 test').body};
  }});
  assert.equal((await bridge.external(read,sender)).ok,false);
  await bridge.click({...pdf,url:pdf.url.replace('mtess.gov.py','example.invalid')});
  assert.equal((await bridge.external(read,sender)).ok,false);
  await bridge.click(pdf);
  assert.equal((await bridge.external(read,source)).ok,false);
  assert.equal((await bridge.external(read,{...sender,frameId:5})).ok,false);
  assert.equal((await bridge.external(stage,sender)).ok,false);
  assert.equal((await bridge.external(read,{...sender,url:sender.url+'/copiar'})).ok,false);
  assert.equal(calls.length,0);
  const result = await bridge.external({...read,url:'https://example.invalid/never.pdf'},sender);
  assert.equal(atob(result.pdf),'%PDF-1.7 test');
  assert.deepEqual(calls,[[pdf.url.split('#')[0],'GET','error']]);
  assert.equal((await bridge.external(read,sender)).ok,false);
  await bridge.click(pdf);
  bridge.expire();
  assert.equal((await bridge.external(read,sender)).ok,false);
  await bridge.click(pdf);
  bridge.navigate(pdf.tab.id);
  assert.equal((await bridge.external(read,sender)).ok,false);
  assert.equal(calls.length,1);
});

test('asistente rechaza HTML, redirecciones y archivos demasiado grandes', async () => {
  const pdf = {...portal, url:'https://regobpat.mtess.gov.py/liquidacion_terminacion_print.php?id=44'};
  const sender = {...source,url:'https://digit-laboral-app.onrender.com/app/liquidaciones/9'};
  for (const response of [
    {body:'%PDF-1.7',type:'text/html'},
    {body:'%PDF-1.7',url:'https://example.invalid/file.pdf'},
    {body:'<html>Login</html>'},
    {body:'%PDF-1.7'+'x'.repeat(2097152)}
  ]) {
    const bridge=extension({getPdf:async url=>({
      url:response.url||url,ok:true,headers:new Headers({'content-type':response.type||'application/pdf'}),
      body:new Response(response.body).body
    })});
    await bridge.click(pdf);
    assert.equal((await bridge.external({type:'read-settlement-pdf',protocol:1},sender)).ok,false);
  }
});
