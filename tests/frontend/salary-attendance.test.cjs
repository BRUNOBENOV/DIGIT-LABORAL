'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

test('un timeout de asistencia libera el formulario y permite carga manual', async () => {
  const listeners = {};
  const values = new Map();
  for (const name of [
    'days_worked', 'hours_worked', 'payment_method', 'period_start', 'period_end',
    'attendance_override', 'month', 'attendance_source_id', 'attendance_source_sha256',
    'company_id', 'employee_id',
  ]) {
    values.set(name, {
      value: '', checked: false, disabled: false, readOnly: false, validity: '',
      setCustomValidity(message) { this.validity = message; },
      addEventListener(type, handler) { listeners[name + ':' + type] = handler; },
    });
  }
  const payment = values.get('payment_method');
  Object.assign(payment, {
    tagName: 'SELECT', value: 'Efectivo',
    options: ['Efectivo','Cheque','Banco','Giro'].map(value => ({value})),
    hasAttribute() { return false; },
    querySelectorAll() { return []; },
    append(option) { this.options.push(option); },
  });
  values.get('month').value = '2026-10';
  values.get('company_id').value = '10';
  values.get('employee_id').value = '20';
  const status = {textContent: ''};
  const guide = {textContent: ''};
  const panel = {querySelector(selector) {
    if (selector === '[data-attendance-status]') return status;
    if (selector === '[data-mtess-hours-guide]') return guide;
    return null;
  }};
  const form = {
    elements: {namedItem(name) { return values.get(name) || null; }},
    querySelector(selector) {
      return selector === '[data-salary-attendance]' ? panel : null;
    },
    addEventListener(type, handler) { listeners['form:' + type] = handler; },
    dispatchEvent() { return true; },
  };
  let timeout;
  const window = {
    location: {pathname: '/app/liquidaciones', href: 'https://example.test/app/liquidaciones?tipo=salary&month=2026-10'},
    history: {state: null, replaceState() {}},
    setTimeout(handler, ms) {
      assert.equal(ms, 8000);
      timeout = handler;
      return 1;
    },
    clearTimeout() {},
  };
  const document = {
    getElementById(id) { return id === 'labor-form' ? form : null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  function fetch(_url, {signal}) {
    return new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => {
        const err = new Error('Request aborted');
        err.name = 'AbortError';
        reject(err);
      });
    });
  }
  const code = readFileSync(join(__dirname, '../../app/static/salary-attendance.js'), 'utf8');
  vm.runInNewContext(code, {document, window, fetch, AbortController, URL, URLSearchParams, Date, Event});
  assert.equal(typeof listeners['month:change'], 'function');
  assert.equal(typeof listeners['form:submit'], 'function');
  listeners['month:change']();
  assert.equal(values.get('attendance_override').disabled, true);
  assert.equal(payment.disabled, true);
  assert.equal(payment.value, 'Efectivo');
  let prevented = 0;
  listeners['form:submit']({preventDefault() { prevented += 1; }});
  assert.equal(prevented, 1, 'se bloquea únicamente mientras la consulta está pendiente');
  assert.equal(typeof timeout, 'function');
  timeout();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(values.get('attendance_override').disabled, false);
  assert.equal(payment.disabled, false);
  assert.equal(payment.value, 'Efectivo');
  assert.equal(values.get('attendance_override').checked, true);
  assert.equal(values.get('days_worked').validity, '');
  assert.equal(values.get('period_start').value, '2026-10-01');
  assert.equal(values.get('period_end').value, '2026-10-31');
  assert.match(status.textContent, /carga manual/);
  listeners['form:submit']({preventDefault() { prevented += 1; }});
  assert.equal(prevented, 1, 'el guardado vuelve a permitirse al vencer la consulta');
  // El calendario es una orientación, no modifica horas ni días declarados.
  values.get('period_start').value = '2026-10-12';
  values.get('days_worked').value = '19';
  values.get('hours_worked').value = '144';
  listeners['period_start:change']();
  assert.match(guide.textContent, /15 días de lunes a viernes, 3 sábados y 2 domingos/);
  assert.match(guide.textContent, /120 h/);
  assert.match(guide.textContent, /132 h/);
  assert.match(guide.textContent, /144 h/);
  assert.match(guide.textContent, /no asistencia verificada/);
  assert.equal(values.get('days_worked').value, '19');
  assert.equal(values.get('hours_worked').value, '144');

  values.get('period_start').value = '2026-11-12';
  listeners['period_start:change']();
  assert.match(guide.textContent, /Indicá fechas válidas del mes/);

});


test('novedades no consulta legajo cero y conserva la evidencia al reintentar', async () => {
  const nodes = new Map();
  function node(value = '') {
    return {value, checked:false, disabled:false, textContent:'', listeners:{},
      addEventListener(type, fn) { this.listeners[type] = fn; },
      replaceChildren() {}, appendChild() {}, dispatchEvent() {}};
  }
  const inputs = new Map(Object.entries({company_id:'1', employee_id:'0', month:'2026-11',
    pay_basis:'monthly', novelties_applied:'on', novelties_attendance_confirmed:'',
    novelties_fingerprint:'original', advances_confirmed:'', advances_fingerprint:'',
    advances:'', days_paid:'28', days_worked:'', hours_worked:''}).map(([k,v])=>[k,node(v)]));
  const panel = {open:false, querySelector(s) {
    if (!nodes.has(s)) nodes.set(s,node());
    return nodes.get(s);
  }};
  const form = {querySelector:()=>panel, elements:{namedItem:n=>inputs.get(n)}, dispatchEvent(){}};
  let calls=0;
  const document={getElementById:()=>form, createElement:()=>node(), querySelector:()=>null};
  const fetch=async()=>{calls++;return {ok:true,json:async()=>({
    fingerprint:'changed', events:[], warnings:[], daily_attendance:[],
    unpaid_days:0, observed_worked_days:0, observed_ordinary_hours:0,
    auto_new_salary:true, vacation_planned_offset_total:913200, vacation_offset_total:0
  })}};
  const code=readFileSync(join(__dirname,'../../app/static/salary-novelties.js'),'utf8');
  vm.runInNewContext(code,{document,fetch,AbortController,URLSearchParams,Event});
  assert.equal(calls,0);
  assert.match(nodes.get('[data-novelties-status]').textContent,/Seleccioná/);
  assert.equal(inputs.get('novelties_fingerprint').value,'original');
  inputs.get('employee_id').value='20';
  await inputs.get('employee_id').listeners.change();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls,1);
  assert.equal(inputs.get('novelties_fingerprint').value,'original');
  assert.equal(inputs.get('novelties_applied').value,'on');
  assert.equal(panel.open,true);
  assert.match(nodes.get('[data-novelties-status]').textContent,/fuentes cambiaron/);
  assert.match(nodes.get('[data-vacation-offset-status]').textContent,/no repetir el descuento/);
  inputs.get('employee_id').value='0';
  await inputs.get('employee_id').listeners.change();
  assert.equal(calls,1);
});
