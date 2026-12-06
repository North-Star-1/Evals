/** Part 19 workspace data contracts. Browser interactions await implementation. */
import { test } from "node:test";
import assert from "node:assert/strict";

const forensics = () => import("../src/forensics.js");

test("API-only workspace identifies unavailable internal signals", async () => {
  const { forensicsWorkspaceView } = await forensics();
  const view = forensicsWorkspaceView({
    capabilities: { mode: "black_box", allowed_signals: ["text"], can_intervene: false },
    capture: null, intervention: null,
  });
  assert.equal(view.mode, "black_box");
  assert.equal(view.activationsAvailable, false);
  assert.equal(view.interventionEnabled, false);
});

test("gray-box logits alone keep activation controls disabled", async () => {
  const { forensicsWorkspaceView } = await forensics();
  const view = forensicsWorkspaceView({
    capabilities: { mode: "gray_box", allowed_signals: ["text", "logits"], can_intervene: false },
    capture: null, intervention: null,
  });
  assert.equal(view.activationsAvailable, false);
  assert.equal(view.interventionEnabled, false);
});

test("workspace preserves model revision and activation summaries", async () => {
  const { forensicsWorkspaceView } = await forensics();
  const capture = {
    model_revision: "a".repeat(40),
    summaries: { "layer.0": { element_count: 2, mean: 2 } },
    raw_tensors: null,
  };
  const view = forensicsWorkspaceView({
    capabilities: { mode: "white_box", allowed_signals: ["activations"], can_intervene: true },
    capture, intervention: null,
  });
  assert.equal(view.modelRevision, capture.model_revision);
  assert.deepEqual(view.summaries, capture.summaries);
});

test("missing activation capture stays unavailable", async () => {
  const { forensicsWorkspaceView } = await forensics();
  const view = forensicsWorkspaceView({
    capabilities: { mode: "white_box", allowed_signals: ["activations"], can_intervene: true },
    capture: null, intervention: null,
  });
  assert.equal(view.summaries, null);
});

test("workspace retains intervention counterexamples and limitations", async () => {
  const { forensicsWorkspaceView } = await forensics();
  const intervention = {
    mean_effect: 0.125, counterexample_seeds: [22],
    limitations: ["Observed effect applies to the matched synthetic inputs."],
  };
  const view = forensicsWorkspaceView({
    capabilities: { mode: "white_box", allowed_signals: ["activations"], can_intervene: true },
    capture: null, intervention,
  });
  assert.equal(view.meanEffect, intervention.mean_effect);
  assert.deepEqual(view.counterexampleSeeds, [22]);
  assert.deepEqual(view.limitations, intervention.limitations);
});
