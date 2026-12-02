const test=require("node:test");
const assert=require("node:assert/strict");
const {parseAmount,summarize}=require("../../app/static/workspace-refine-285.js");
const row={gross:"500000",ips_employee:"45000",total_discounts:"45000",net:"455000"};
const expected={gross:1000000,ips_employee:90000,total_discounts:90000,net:910000};
test("whole guarani amounts distinguish zero and absent values",()=>{
  assert.equal(parseAmount("0"),0);
  assert.equal(parseAmount("2147483647"),2147483647);
  for(const raw of ["","-1","1.2","NaN","Infinity","2147483648","1e3",null,true]) assert.equal(parseAmount(raw),null);
});
test("exact distribution matches original without recomputing amounts",()=>{
  assert.equal(summarize([row,row],expected).matching,true);
  assert.equal(summarize([row],expected).differences.net,-455000);
  assert.equal(summarize([row,{...row,net:""}],expected).incomplete,true);
});
test("equal aggregate cannot hide invalid individual net or IPS",()=>{
  const a={...row,net:"454000"},b={...row,net:"456000"};
  const result=summarize([a,b],expected);
  assert.equal(result.differences.net,0);
  assert.equal(result.invalidRows,2);
  assert.equal(result.matching,false);
  assert.equal(summarize([{...row,ips_employee:"46000"},row],expected).matching,false);
});
