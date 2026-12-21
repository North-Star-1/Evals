import { expect, test } from "bun:test";
import { groupArms } from "../src/reference.js";

test("paired comparison preserves measured zero, missing arms and the selected group", () => {
  const cell = { group_id: "g1", input_id: "i1", repetition: 0, seed: 7, scores: { clean: 0, changed: -1, patched: 2 } };
  const result = { branches: [
    { role: "reference", cells: [cell, { ...cell, group_id: "g2" }] },
    { role: "reference_repeat", cells: [cell] },
    { role: "candidate", cells: [{ ...cell, scores: { ...cell.scores, patched: 0.5 } }] },
  ] };
  const rows = groupArms(result, "g1");
  expect(rows.map((row) => row[0])).toEqual(["Reference", "Reference repeat", "Candidate"]);
  expect(rows[0].slice(4, 10)).toEqual(["0", "-1", "Unavailable", "Unavailable", "2", "Unavailable"]);
  expect(rows[2][8]).toBe("0.5");
  expect(groupArms(undefined, "g1")).toEqual([]);
});
