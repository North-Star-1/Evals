import test from "node:test";
import assert from "node:assert/strict";
import { selectRevision } from "../src/findings.js";
import { fixtureDigest, pilotSummary } from "../src/diagnostics.js";

test("fixture bytes match the backend for reordered keys and Unicode prompts", async () => {
  const cases = [{ id: "q", arms: { changed: "😀", baseline: "é" } }];
  assert.equal(await fixtureDigest(cases), "sha256:fe6bea67c499dee0cf6069fa54cdb877149ec1f2d95c04995654d90e0c85fdfe");
});

test("explicit finding links cannot silently resolve to another revision", () => {
  const history = [{ revision: 1 }, { revision: 2 }];
  assert.equal(selectRevision(history, 1), history[0]);
  assert.equal(selectRevision(history), history[1]);
  for (const number of [0, 3, NaN]) assert.throws(() => selectRevision(history, number), /unavailable/);
});

test("pilot summary keeps unavailable reruns in the denominator and handles empty cohorts", () => {
  const report = { investigations: [{}, {}], inconclusive: 1, complete_traces: 2,
    attempted_runs: 4, reviewed: 3, reproduced: 1, unavailable: 1 };
  assert.deepEqual(pilotSummary(report), [
    "2 investigations · 1 closed as inconclusive", "Complete traces 2/4", "Reproduced findings 1/3 · 1 unavailable",
  ]);
  const empty = pilotSummary({ investigations: [], inconclusive: 0, attempted_runs: 0, reviewed: 0, unavailable: 0 });
  assert.ok(empty.slice(1).every((line) => line.includes("Unavailable (0/0)")));
});
