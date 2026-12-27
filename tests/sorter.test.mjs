// node --test tests/sorter.test.mjs
import test from "node:test";
import assert from "node:assert/strict";
import { Palette, suggestions, DraftIndex, tagStates, parentPath } from "../web/sorter.js";
import { repairChoices } from "../web/recovery.js";
import { migrationCounts } from "../web/migration.js";
import { restoreSelection } from "../web/storage.js";

test("switching storage remaps only selected rows, including new ID zero",()=>{
  const selected=new Set([2,3,7]);
  const ids=JSON.parse('{"2":9,"3":0,"5":1}');
  assert.deepEqual(restoreSelection(ids,selected,2,3),{selection:new Set([9,0]),anchor:9,focused:0});
  assert.deepEqual(restoreSelection({},selected,2,7),{selection:new Set(),anchor:undefined,focused:undefined});
  assert.deepEqual([...selected],[2,3,7]);
});

test("migration summary counts unavailable folders by item",()=>{
  assert.deepEqual(migrationCounts([{status:"done"},{status:"partial"},{status:"pending"},
    {error:"missing"},{error:"unavailable",count:3}]),{done:1,partial:1,pending:1,conflict:4});
});

test("metadata repair keeps worker row IDs and rejects shared destinations",()=>{
  assert.deepEqual(repairChoices(["","0","keep","forget",""]),{duplicate:false,choices:[
    {row:1,action:"bind",target:0},{row:2,action:"keep"},{row:3,action:"forget"}
  ]});
  assert.ok(repairChoices(["0","","0"]).duplicate);
  assert.deepEqual(repairChoices(["",""]),{duplicate:false,choices:[]});
});

test("search makes creation explicit and prioritizes existing names",()=>{
  const tags=["портфолио","избранное","Фото","фото","МИР"];
  assert.deepEqual(suggestions(tags," избр "),{matches:["избранное"],create:"избр"});
  assert.deepEqual(suggestions(tags,"фото"),{matches:["фото","Фото"],create:""});
  assert.deepEqual(suggestions(tags,"новый"),{matches:[],create:"новый"});
  assert.equal(suggestions(["ΟΣΑ"],"ΟΣ").matches.length,1);
});

test("six pins survive relaunch and sorting does not shuffle session tags after commit",()=>{
  const entries=new Map();
  globalThis.localStorage={getItem:key=>entries.get(key),setItem:(key,value)=>entries.set(key,value)};
  const palette=new Palette();
  assert.deepEqual(palette.order("A",[],["избр","пейзаж"]),["избр","пейзаж"]);
  assert.deepEqual(palette.order("A",["пейзаж"],["избр","пейзаж"]),["избр","пейзаж"]);
  for (const tag of ["a","b","c","d","e","f"]) assert.ok(palette.pin(tag));
  assert.equal(palette.pin("g"),false);
  const restored=new Palette();
  assert.deepEqual(restored.order("B",["g","e"],["b"]),["a","b","c","d","e","f","g"]);
  restored.pin("c");
  assert.ok(restored.pin("g"));
  assert.deepEqual(restored.order("B",[],[]),["a","b","d","e","f","g"]);
});

test("draft deltas preserve other folders and keep replacement files clean",()=>{
  const index=new DraftIndex();
  const a={path:"C:\\a.txt",tags:["one"]};
  const b={path:"C:\\data\\b.txt",tags:["two"]};
  index.update({files:[a,b]});
  assert.equal(parentPath(a.path),"C:\\");
  assert.equal(index.folders.size,2);
  index.rescan([a.path]);
  index.update({delta:[{...b,tags:["three"]}]});
  assert.equal(index.files.size,2);
  assert.equal(index.visible.has(a.path),false);
  assert.equal(index.folders.get("C:\\data"),1);
  index.update({delta:[{...a,tags:[]}]});
  assert.equal(index.folders.size,1);
  index.update({delta:[a]});
  assert.deepEqual(index.visible.get(a.path),a);
  index.update({files:[]});
  assert.equal(index.visible.size,0);
  assert.equal(index.folders.size,0);
});

test("mixed counts distinguish original tags and additions",()=>{
  const rows=[{path:"a",tags:["one","one"]},{path:"b",tags:[]},{path:"c",tags:[]}];
  const states=tagStates(rows,new Map([["b",{tags:["one","two"]}]]));
  assert.deepEqual(states.get("one"),{saved:1,added:1});
  assert.deepEqual(states.get("two"),{saved:0,added:1});
});
