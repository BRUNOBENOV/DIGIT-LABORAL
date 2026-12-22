const test = require("node:test");
const assert = require("node:assert/strict");
const {intent, matches, guideFor} = require("../../app/static/victoria.js");
const day = "2026-12-21";
const companies = [{id:1,name:"Álamo Norte",code:"004"}, {id:2,name:"Álamo Sur",code:"005"}];
const read = question=>intent(question,day,companies);
const cards = [
  {topic:"cumplimiento",title:"REI",days:null,priority:1,pending:true},
  {topic:"solicitudes",title:"Alta",days:0,priority:0,pending:true},
  {topic:"agenda",title:"Tarea",days:-1,priority:0,pending:true},
  {topic:"vacaciones",title:"Persona",days:7,priority:1,recent:true,pending:true},
  {topic:"cumplimiento",title:"REOP",days:1,priority:1,pending:true},
  {topic:"avisos",title:"Mensajes",days:null,priority:1,recent:true,pending:false},
  {topic:"movimientos",title:"Anticipos",days:null,priority:1,pending:true}
];
const matching = text=>cards.filter(c=>matches(c,read(text))).map(c=>c.title);

test("Localiza plazos y no interpreta una fecha ausente como vencida",()=>{
  assert.deepEqual(matching("¿Qué vence HOY?"),["Alta"]);
  assert.deepEqual(matching("Ya vencidos"),["Tarea"]);
  assert.deepEqual(matching("Mañana"),["REOP"]);
  assert.deepEqual(matching("Esta semana"),["Alta","REOP"]);
  assert.deepEqual(matching("¿Qué hay de nuevo?"),["Persona","Mensajes"]);
  assert.deepEqual(matching("¿Qué pendientes hay de vacaciones en los próximos 7 días?"),["Persona"]);
  assert.deepEqual(matching("Novedades pendientes"),["Persona"]);
});

test("Distingue REI, REOP, anticipos y plazos",()=>{
  assert.deepEqual(matching("¿Qué pasa con IPS?"),["REI"]);
  assert.deepEqual(matching("REOP mañana"),["REOP"]);
  assert.deepEqual(matching("REI y REOP"),["REI","REOP"]);
  assert.deepEqual(matching("Anticipo pendiente"),["Anticipos"]);
  assert.deepEqual(matching("Urgentes"),["Alta","Tarea"]);
  assert.equal(read("¿Qué reviso primero?").first,true);
});

test("Interpreta períodos en español y el cambio de año",()=>{
  assert.equal(read("Salarios pendientes de noviembre").period,"2026-11");
  assert.equal(read("Sueldos de setiembre de 2024").period,"2024-09");
  assert.equal(read("nómina 10/2026").period,"2026-10");
  assert.equal(read("nomina 2025-02").period,"2025-02");
  assert.equal(intent("sueldos del mes pasado","2026-01-07").period,"2025-12");
  assert.equal(intent("sueldos de diciembre","2026-01-07").period,"2025-12");
  assert.equal(read("¿Qué vence hoy?").period,"");
});

test("Nunca elige una empresa ambigua o ajena por descarte",()=>{
  assert.equal(read("Salarios de la empresa Alamo").company,null);
  assert.equal(read("Empresa ajena").company,null);
  assert.equal(read("Sueldos de ÁLAMO sur").company,"2");
  assert.equal(read("Código de empresa 004").company,"1");
  assert.equal(read("Todas mis empresas").company,"");
  assert.equal(read("Agenda").company,undefined);
});

test("Ofrece solo rutas de consulta para cada cuenta, sin ejecutar órdenes",()=>{
  const data = {company:1,employee:{id:5,name:"Caso"},period:"2026-11"};
  const staff = guideFor(data,"contador");
  assert.ok(staff.some(row=>row.href === "/app/salarios/automatizar?company_id=1&period=2026-11"));
  assert.ok(staff.some(row=>row.href === "/app/employees/5"));
  assert.ok(staff.every(row=>row.href.startsWith("/app/")));
  assert.ok(!guideFor(data,"auxiliar").some(row=>row.topic==="examenes"));
  assert.deepEqual(guideFor(data,"empresa").map(r=>r.topic),["solicitudes","agenda","documentos","avisos","guia"]);
  assert.deepEqual(guideFor(data,"abogado").map(r=>r.topic),["solicitudes","avisos","guia"]);
  assert.equal(read("¿Dónde cargo un reposo?").guide,true);
  assert.equal(read("Pagá los salarios").guide,true);
  assert.equal(read("¿Cómo puedo preparar una nómina?").guide,true);
  assert.equal(read("¿Va a llover?").known,false);
});
