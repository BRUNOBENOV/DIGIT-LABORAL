const test=require("node:test");
const assert=require("node:assert/strict");
const {filterModules}=require("../../app/static/workspace-polish-2744.js");
const items=[{label:"Liquidación final",group:"Cálculo"},{label:"Vacaciones",group:"Cálculo"},{label:"Usuarios y permisos",group:"Mantenimientos"}];
test("module search ignores accents and supports multiple terms",()=>{
  assert.deepEqual(filterModules(items,"liquidacion calculo"),[items[0]]);
  assert.deepEqual(filterModules(items,"CALCULO"),items.slice(0,2));
  assert.deepEqual(filterModules(items,""),items);
  assert.deepEqual(filterModules(items,"ips"),[]);
});
test("module aliases are scoped to the available links and combine with category terms",()=>{
  const salary={label:"Salario",group:"Cálculo",terms:"sueldos recibos"};
  const employees={label:"Funcionarios",group:"Mantenimientos",terms:"legajos personal"};
  assert.deepEqual(filterModules([salary,employees],"sueldos calculo"),[salary]);
  assert.deepEqual(filterModules([employees],"sueldos"),[]);
  assert.deepEqual(filterModules([salary,employees],"legajo"),[employees]);
});
