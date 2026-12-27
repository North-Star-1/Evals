/** Part 15. Read the same labels and probabilities a reviewer sees. */
import { test } from "node:test";
import assert from "node:assert/strict";
import { renderInterventionPair, reproductionRows } from "../src/interventions.js";

function element(tag, text = "") {
  return {
    tag, text, children: [],
    append(...nodes) { this.children.push(...nodes); },
  };
}

function lines(node) {
  return [node.text, ...node.children.flatMap(lines)].filter(Boolean);
}

function render(kind, pair, arms, reproduction) {
  const input = {
    prompt: "The capital of France is", group: "held_out",
    token_alignment: { rule: "explicit_token_indices", recipient_token_index: 4 },
  };
  if (kind === "patch") {
    input.donor_prompt = "They moved to Paris last year";
    input.token_alignment.donor_token_index = 3;
  }
  const panel = element("article");
  renderInterventionPair(panel, { reproduction, plan: { intervention: { kind, layer: 7 } } }, pair, arms, input, element);
  return panel;
}

test("reproduction shows the matching seed, inclusive boundary and missing source score", () => {
  const pair = { input_id: "held", seed: 7, repetition: 2 };
  const report = {
    absolute_tolerance: 0.125, planned_measurements: 6, independent_actor: true,
    measurements: [
      { ...pair, repetition: 1, condition: "baseline", source_score: 0.99, absolute_difference: 0.49 },
      { ...pair, condition: "baseline", source_score: 0.375, absolute_difference: 0.125 },
      { ...pair, condition: "sham", source_score: 0.25, absolute_difference: 0.25 },
    ],
    missing_measurements: [{ ...pair, condition: "intervention", source_score: null, source_reason: "Alignment failed." }],
    source_pairs: [{ ...pair, effect: null, sham_effect: -0.125, control_passed: true }],
  };
  const text = lines(render("patch", pair, [
    { condition: "baseline", score: 0.5 }, { condition: "sham", score: 0.5 },
    { condition: "intervention", score: 0.75 },
  ], report));
  assert.ok(text.includes("Source probability 0.375"));
  assert.ok(!text.includes("Source probability 0.99"));
  assert.ok(text.includes("Absolute difference 0.125 · Within tolerance"));
  assert.ok(text.includes("Absolute difference 0.25 · Outside tolerance"));
  assert.ok(text.includes("Source: Alignment failed."));
  assert.ok(text.includes("Source effect Unavailable · Sham effect -0.125 · Control passed"));
  assert.equal(Object.fromEntries(reproductionRows(report))["Independent reproduction"], "Criterion open");
});

test("reviewer can reconstruct both patch effects from labeled probabilities", () => {
  const panel = render("patch", { effect: -0.25, sham_effect: 0.03125, control_passed: true }, [
    { condition: "intervention", score: 0.375 },
    { condition: "baseline", score: 0.625 },
    { condition: "sham", score: 0.65625 },
  ]);
  const text = lines(panel);
  assert.ok(text.includes("Held out · Layer 7 · Recipient token 4"));
  assert.ok(text.includes("Donor token 3 · Explicit token indices"));
  assert.ok(text.includes("The capital of France is"));
  assert.ok(text.includes("They moved to Paris last year"));
  const columns = panel.children.find(node => node.className?.includes("intervention-arms"));
  const scores = Object.fromEntries(columns.children.map(column => {
    const [label, probability] = lines(column);
    return [label, Number(probability.match(/^Probability (.+)$/)[1])];
  }));
  assert.deepEqual(scores, { Baseline: 0.625, Sham: 0.65625, Intervention: 0.375 });
  const effects = text.find(line => line.startsWith("Intervention − baseline"));
  const [, effect, sham] = effects.match(/^Intervention − baseline: (.+) · Sham − baseline: (.+)$/);
  assert.equal(Number(effect), scores.Intervention - scores.Baseline);
  assert.equal(Number(sham), scores.Sham - scores.Baseline);
});

test("ablation shows a failed sham and retains the measured effect without a donor", () => {
  const text = lines(render("ablate", { effect: 0.25, sham_effect: -0.125, control_passed: false }, [
    { condition: "baseline", score: 0.5 }, { condition: "sham", score: 0.375 },
    { condition: "intervention", score: 0.75 },
  ])).join("\n");
  assert.doesNotMatch(text, /Donor/);
  assert.match(text, /Sham control exceeded tolerance/);
  assert.match(text, /Intervention − baseline: 0\.25/);
  assert.match(text, /Sham − baseline: -0\.125/);
  assert.doesNotMatch(text, /Counterexample/);
});

test("unusable donor alignment distinguishes missing patch from zero sham effect", () => {
  const text = lines(render("patch", { effect: null, sham_effect: 0 }, [
    { condition: "baseline", score: 0.5 }, { condition: "sham", score: 0.5 },
    { condition: "intervention", score: null, missing_reason: "Donor token alignment is unavailable." },
  ])).join("\n");
  assert.match(text, /Probability Unavailable/);
  assert.match(text, /Donor token alignment is unavailable/);
  assert.match(text, /Intervention − baseline: Unavailable · Sham − baseline: 0/);
  assert.doesNotMatch(text, /NaN|Counterexample/);
});

test("small effects remain reconstructable alongside the selected tokens and device", () => {
  const baseline = 0.50000001, changed = 0.50000002;
  const selected_tokens = { recipient: { id: 12, text: " is" }, donor: { id: 33, text: " Paris" } };
  const text = lines(render("patch", { effect: changed - baseline, sham_effect: 0, control_passed: true }, [
    { condition: "baseline", score: baseline, device: "cpu", output: { selected_tokens } },
    { condition: "sham", score: baseline }, { condition: "intervention", score: changed },
  ]));
  const probabilities = text.filter(line => line.startsWith("Probability ")).map(line => Number(line.split(" ")[1]));
  assert.deepEqual(probabilities, [baseline, baseline, changed]);
  assert.ok(text.includes('Selected recipient token " is" (ID 12)'));
  assert.ok(text.includes('Selected donor token " Paris" (ID 33)'));
  assert.ok(text.some(line => line.startsWith("Device cpu")));
  assert.ok(text.includes("Sham control passed."));
});

test("probability bars distinguish measured zero from a missing result", () => {
  const panel = render("patch", { effect: null, sham_effect: 0 }, [
    { condition: "baseline", score: 0 },
    { condition: "sham", score: 0.001 },
    { condition: "intervention", score: null },
  ]);
  const meters = node => node.tag === "meter" ? [node] : node.children.flatMap(meters);
  assert.deepEqual(meters(panel).map(bar => [bar.ariaLabel, bar.value, bar.max]), [
    ["Baseline next-token probability", 0, 1],
    ["Sham next-token probability", 0.001, 1],
  ]);
});
