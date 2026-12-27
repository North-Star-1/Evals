import test from "node:test";
import assert from "node:assert/strict";
import {chartSeries} from "../src/effect_chart.js";
const cell = delta => ({delta,availability:"available",control_passed:true});
test("chart retains negative and zero measurements, excludes missing and failed controls", () => {
  const data = [cell(0), cell(.2),cell(-.4),cell(null),cell(NaN),
    {...cell(3),control_passed:false},{...cell(4),availability:"unavailable"}];
  assert.deepEqual(chartSeries(data).map(x => [x.cell.delta,x.width]),[[-.4,99],[.2,49.5],[0,0]]);
  assert.equal(data[0].delta,0);
  assert.equal(chartSeries([cell(0)])[0].width,0);
});
test("chart bounds long sweeps without changing the underlying table", () => {
  const cells = Array.from({length:80}, (_,i) => cell(i));
  assert.equal(chartSeries(cells).length,24);
  assert.equal(chartSeries(cells)[0].cell.delta,79);
  assert.equal(cells.length,80);
});
