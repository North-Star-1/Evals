import test from "node:test";
import assert from "node:assert/strict";
import { hypothesisStatus, number, verdict, visibleToken } from "../src/lab.js";

test("tiny measured probabilities stay distinct from each other and zero",()=>{
  assert.equal(number(0.00000160265459),"1.6027e-6");
  assert.equal(number(0.000004414622),"4.4146e-6");
  assert.equal(number(0),"0");
  assert.equal(number(null),"Unavailable");
});
test("the effect and the control determine the displayed conclusion",()=>{
  const pair={control_passed:true,effect:0.000002811967};
  assert.equal(verdict(pair,0.001),"Increase within tolerance");
  assert.equal(verdict({...pair,effect:-0.001},0.001),"Decrease within tolerance");
  assert.equal(verdict({...pair,effect:0.01},0.001),"Increase beyond tolerance");
  assert.match(verdict({...pair,control_passed:false},0.001),/exclude/);
  assert.equal(verdict({...pair,effect:null},0.001),"Insufficient evidence");
});
test("show whitespace literally",()=>{
  assert.equal(visibleToken(" green"),"␠green");
  assert.equal(visibleToken("green"),"green");
});

test("historical small increase with counterexample flag remains inconclusive",()=>{
  const pair={effect:2.8119674235264424e-6, counterexample:true, control_passed:true};
  assert.equal(hypothesisStatus(pair,"increase",0.001),"inconclusive");
  assert.equal(hypothesisStatus(pair,"decrease",0.001),"inconclusive");
  assert.equal(hypothesisStatus(pair,"no_change",0.001),"supported");
  assert.equal(hypothesisStatus(pair,"increase",0),"supported");
  assert.equal(hypothesisStatus(pair,"decrease",0),"contradicted");
  assert.equal(hypothesisStatus({...pair,control_passed:false},"increase",0),"invalid");
});
