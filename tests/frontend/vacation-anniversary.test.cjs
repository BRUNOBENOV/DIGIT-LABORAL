const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

test("vacaciones precarga por aniversario sin fechas, incluye cero y conserva edición", async () => {
  const handlers = new Map(), fields = new Map();
  for (const name of ["employee_id","period_year","entitled_days","used_days","start_date","end_date","status","paid_amount","payment_date"]) {
    fields.set(name,{value:"",addEventListener(type,fn){const key=name+":"+type;handlers.set(key,[...(handlers.get(key)||[]),fn]);},setCustomValidity(){}});
  }
  fields.get("employee_id").value="123";
  fields.get("period_year").value="2026";
  fields.get("used_days").value="0";
  fields.get("status").value="Pendiente";
  const panel=()=>({textContent:"",classList:{toggle(){}}});
  const reference=panel(), planning=panel(), balance=panel(), note=panel();
  const form={dataset:{},elements:{namedItem:name=>fields.get(name)||null},addEventListener(){},querySelector(s){return {"[data-vac-planning]":planning,"[data-vac-balance-preview]":balance,"[data-vac-balance-note]":note,".vac-modal-balance":panel()}[s];}};
  let scheduled, response={legal_days:12,available:12,admission:"2021-02-01",acquired:"2026-02-01",acquired_years:5,days:null,amount:null,warnings:[],historical_count:0,entitlement_pending:false};
  const fire=async(name,type)=>{for(const fn of handlers.get(name+":"+type)||[])fn();if(scheduled){const callback=scheduled;scheduled=null;await callback();}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,"../../app/static/vacations-workspace-2693.js"),"utf8"),{
    document:{readyState:"complete",getElementById:id=>id==="vacationFormV24"?form:reference},
    window:{addEventListener(){}},URLSearchParams,Date,Number,Boolean,String,
    setTimeout(fn){scheduled=fn;return 1;},clearTimeout(){scheduled=null;},
    fetch:async url=>{assert.ok(!url.includes("start_date"));return {ok:true,json:async()=>response};}
  });
  await scheduled(); scheduled=null;
  assert.equal(fields.get("entitled_days").value,"12");
  assert.match(reference.textContent,/01\/02\/2026.*5 años.*12 días/);
  fields.get("entitled_days").value="6";
  await fire("entitled_days","change");
  assert.equal(fields.get("entitled_days").value,"6");
  response={...response,available:0};
  fields.get("employee_id").value="124";
  await fire("employee_id","change");
  assert.equal(fields.get("entitled_days").value,"0");
  response={...response,entitlement_pending:true};
  fields.get("employee_id").value="125";
  await fire("employee_id","change");
  assert.equal(fields.get("entitled_days").value,"");
  assert.match(reference.textContent,/pendiente de conciliación/);
});
