const test=require("node:test");
const assert=require("node:assert/strict");
const {signature}=require("../../app/static/report-workspace-285.js");
test("applied filters distinguish changed company, period, status and order",()=>{
  const base={q:"abc",company_id:"5",employee_id:"7",status:"Aprobado",year:"2026",period:"2026-10",sort:"date"};
  for(const [key,value] of Object.entries({q:"otro",company_id:"8",employee_id:"9",status:"Borrador",year:"2025",period:"2026-11",sort:"name"})){
    assert.notEqual(signature(base),signature({...base,[key]:value}));
  }
  assert.notEqual(signature(base),signature(base,"desc"));
  assert.equal(signature(base,"desc"),signature({...base,sort:"-date"},"desc"));
});
test("equivalent empty and trimmed filters remain unchanged",()=>{
  assert.equal(signature({q:" abc ",company_id:5}),signature({q:"abc",company_id:"5",employee_id:""}));
});
