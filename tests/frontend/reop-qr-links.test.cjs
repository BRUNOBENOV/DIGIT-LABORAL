const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const context={URL,Set,Map};
vm.createContext(context);
vm.runInContext(fs.readFileSync("app/reop_browser_extension/salary-list.js","utf8"),context);
const api=context.DigitSalaryList;
test("QR consultation accepts only observed-format official references and read-only receipt URLs",()=>{
  const ref="Abc1234567890DefGhiJ";
  const url=api.qrUrl(ref);
  assert.equal(url,"https://regobpat.mtess.gov.py/qr_consultor/qr_global/index.php?m=19&q="+ref);
  assert.equal(api.consultationLink(url),url);
  assert.equal(api.qrUrl("015/01"),"");
  assert.equal(api.receiptLink(url.replace("regobpat.mtess.gov.py","example.com")),"");
  assert.equal(api.receiptLink(url+"&m=20"),"");
  assert.equal(api.receiptLink("https://regobpat.mtess.gov.py/liquidacion_salario_list.php?a=delete"),"");
  assert.equal(api.receiptLink("https://regobpat.mtess.gov.py/liquidacion_salario_print.php?editid1=12"),"https://regobpat.mtess.gov.py/liquidacion_salario_print.php?editid1=12");
});
