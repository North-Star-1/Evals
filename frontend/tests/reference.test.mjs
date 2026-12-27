import assert from "node:assert/strict";
import { test } from "node:test";
import { groupArms } from "../src/reference.js";

test("paired comparison preserves measured zero, missing arms and the selected group", () => {
  const cell = { group_id: "g1", input_id: "i1", repetition: 0, seed: 7, scores: { clean: 0, changed: -1, patched: 2 } };
  const result = { branches: [
    { role: "reference", cells: [cell, { ...cell, group_id: "g2" }] },
    { role: "reference_repeat", cells: [cell] },
    { role: "candidate", cells: [{ ...cell, scores: { ...cell.scores, patched: 0.5 } }] },
  ] };
  const rows = groupArms(result, "g1");
  assert.deepEqual(rows.map((row) => row[0]), ["Reference", "Reference repeat", "Candidate"]);
  assert.deepEqual(rows[0].slice(4, 10), ["0", "-1", "Unavailable", "Unavailable", "2", "Unavailable"]);
  assert.equal(rows[2][8], "0.5");
  assert.deepEqual(groupArms(undefined, "g1"), []);
});
