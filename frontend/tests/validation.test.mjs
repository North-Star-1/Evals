import test from "node:test";
import assert from "node:assert/strict";
import {pairsById,sweepCells,number} from "../src/validation_charts.js";

test("match held-out pairs by identity even with different worker orders",()=>{
  const a={item_id:"1",foil_token:" hot",target_token:" cold",patched:3,random_control:1};
  const b={...a,item_id:"2",patched:0};
  const rows=pairsById([{pairs:[a,b]},{pairs:[b,{...a,patched:-2}]}]);
  assert.deepEqual(rows.map(p=>p.values.map(r=>r.effect)),[[2,-3],[-1,-1]]);
});
test("sweep orders positions, keeps the two special sites and excludes ablation",()=>{
  const arm=(name,layer,position)=>({name,settings:{layer,position},evals:{prob_diff:0}});
  const cells=sweepCells([arm("output_state_restoration",23,4),arm("sweep_8_4",8,4),arm("patched",8,3),arm("zero_ablation",8,3)]);
  assert.deepEqual(cells.map(x=>[x.layer,x.pos]),[[8,3],[8,4],[23,4]]);
});
test("rare probabilities, missing measurements and zero are distinct",()=>{
  assert.notEqual(number(1.602e-6),number(4.415e-6));
  assert.equal(number(null),"—");
  assert.equal(number(0),"0");
});
