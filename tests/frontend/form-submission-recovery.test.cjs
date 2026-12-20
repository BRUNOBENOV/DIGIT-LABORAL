const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../../app/static/v20.js'), 'utf8');

function setup() {
  const events = {}, callbacks = [], winEvents = {};
  vm.runInNewContext(source, {
    document: {querySelector: () => null, querySelectorAll: () => [], addEventListener: (n, f) => events[n] = f},
    window: {setTimeout: f => callbacks.push(f), addEventListener: (n, f) => winEvents[n] = f}
  });
  const button = {tagName:'BUTTON', disabled:false, isConnected:true, childNodes:['Guardar', 'icon'], textContent:'Guardar',
    hasAttribute: () => false, getAttribute: () => null,
    replaceChildren(...children) { this.childNodes = children; this.textContent = children[0]; }};
  const form = {method:'post', target:'', hasAttribute: () => false};
  const event = {target:form, submitter:button, defaultPrevented:false};
  return {button, form, event, events, winEvents, flush: () => callbacks.splice(0).forEach(f => f())};
}

test('validation or AJAX cancellation does not lock the button even after submit listener', () => {
  const s = setup();
  s.events.submit(s.event);
  s.event.defaultPrevented = true;
  s.flush();
  assert.equal(s.button.disabled, false);
  assert.equal(s.button.textContent, 'Guardar');
});
test('native submission only changes the real submitter and restores on page return', () => {
  const s = setup();
  s.events.submit(s.event);
  assert.equal(s.button.disabled, false);
  s.flush();
  assert.equal(s.button.disabled, true);
  assert.equal(s.button.textContent, 'Procesando…');
  s.winEvents.pageshow();
  assert.equal(s.button.disabled, false);
  assert.equal(s.button.textContent, 'Guardar');
  assert.deepEqual(s.button.childNodes, ['Guardar', 'icon']);
});
test('explicit keep enabled and downloads never lock the submitter', () => {
  const s = setup();
  s.button.hasAttribute = name => name === 'data-keep-enabled';
  s.events.submit(s.event);
  s.flush();
  assert.equal(s.button.disabled, false);
  s.button.hasAttribute = () => false;
  s.form.hasAttribute = name => name === 'data-download-form';
  s.events.submit(s.event);
  s.flush();
  assert.equal(s.button.disabled, false);
});
