const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function setup() {
  const listeners = new Map();
  const node = (value="") => ({
    value, disabled:false, inert:false, textContent:"",
    addEventListener(type, cb) { if (!listeners.has(this)) listeners.set(this,{}); (listeners.get(this)[type] ||= []).push(cb); },
    emit(type, fields={}) {
      const event = {target:this, defaultPrevented:false, preventDefault(){this.defaultPrevented=true;}, stopImmediatePropagation(){}, ...fields};
      for (const cb of listeners.get(this)?.[type] || []) cb(event);
      return event;
    },
    setAttribute(){}, removeAttribute(){},
  });
  const company=node("10"), employee=node("20"), help=node(), button=node(), layout=node();
  const form=node(), selection=node(), win=node();
  const identity={company_id:node("10"),employee_id:node("20")};
  form.elements={namedItem:name=>identity[name]};
  form.closest=()=>layout;
  selection.querySelector=()=>button;
  let navigations=0, confirmed=false;
  selection.requestSubmit=()=>{const event=selection.emit("submit"); if(!event.defaultPrevented) navigations++;};
  win.confirm=()=>confirmed;
  const doc={getElementById:id=>({"labor-form":form,"ctx-company":company,"ctx-employee":employee,"context-help":help})[id]||null,
    querySelector:s=>s==="[data-salary-context]"?selection:null,querySelectorAll:()=>[]};
  vm.runInNewContext(fs.readFileSync("app/static/labor-suite.js","utf8"),{document:doc,window:win});
  return {company,employee,form,selection,layout,win,button,get navigations(){return navigations;},confirm(){confirmed=true;}};
}
test("changing company doesn't navigate; selecting employee navigates once and blocks stale data",()=>{
  const s=setup();
  assert.equal(s.layout.inert,false);
  s.company.value="11"; s.employee.value=""; s.company.emit("change");
  assert.equal(s.navigations,0);
  assert.equal(s.layout.inert,true);
  assert.equal(s.form.emit("submit").defaultPrevented,true);
  s.employee.value="21"; s.employee.emit("change");
  assert.equal(s.navigations,1);
  assert.equal(s.layout.inert,true);
  assert.equal(s.button.disabled,true);
});
test("user edits aren't silently discarded; reverting selection restores editable data",()=>{
  const s=setup();
  s.form.emit("input",{isTrusted:true});
  s.employee.value="21";s.employee.emit("change");
  assert.equal(s.navigations,0);
  s.selection.requestSubmit();
  assert.equal(s.navigations,0);
  s.employee.value="20";s.employee.emit("change");
  assert.equal(s.layout.inert,false);
  s.employee.value="21";s.employee.emit("change");
  s.confirm();s.selection.requestSubmit();
  assert.equal(s.navigations,1);
});
test("pending hydration prevents editing until settled",()=>{
  const s=setup();
  s.selection.emit("digit:selection-pending",{target:s.employee,detail:{pending:true}});
  assert.equal(s.layout.inert,true);
  s.selection.emit("digit:selection-pending",{target:s.employee,detail:{pending:false}});
  assert.equal(s.layout.inert,false);
});
