const $ = (id) => document.getElementById(id);
const inputRows = () => [...$("intervention-inputs").children];
const field = (row, name) => row.querySelector(`[data-field="${name}"]`);
const isPatch = () => $("investigation-intervention").value === "patch";
const score = (value) => value == null ? "Unavailable" : String(value);

function updateInputs() {
  const rows = inputRows();
  $("add-intervention-input").disabled = rows.length >= 20;
  for (const row of rows) {
    field(row, "donor-fields").disabled = !isPatch();
    field(row, "donor-fields").hidden = !isPatch();
    field(row, "remove").disabled = rows.length === 1;
  }
}

function addInput(input = {}) {
  const row = $("intervention-input-template").content.firstElementChild.cloneNode(true);
  row.dataset.inputId = input.id ?? crypto.randomUUID();
  field(row, "group").value = input.group ?? "held_out";
  field(row, "prompt").value = input.prompt ?? "";
  field(row, "donor_prompt").value = input.donor_prompt ?? "";
  field(row, "recipient").value = input.token_alignment?.recipient_token_index ?? 0;
  field(row, "donor").value = input.token_alignment?.donor_token_index ?? 0;
  field(row, "remove").addEventListener("click", () => {
    row.remove();
    updateInputs();
  });
  $("intervention-inputs").append(row);
  updateInputs();
}

export function mountInterventionFields() {
  $("add-intervention-input").addEventListener("click", () => addInput());
  $("investigation-intervention").addEventListener("change", updateInputs);
}

export function fillInterventionPlan(plan) {
  $("investigation-intervention").value = plan?.intervention.kind ?? "patch";
  $("intervention-layer").value = plan?.intervention.layer ?? 0;
  $("intervention-score-token").value = plan?.metric.target_token ?? "";
  $("intervention-tolerance").value = plan?.absolute_tolerance ?? 0.001;
  $("activation-element-budget").value = plan?.resource_limit.max_activation_elements ?? 4096;
  $("retain-experiment-tensors").checked = plan?.retain_raw_tensors ?? false;
  $("intervention-inputs").replaceChildren();
  const inputs = plan?.inputs ?? [{ group: "repeatability" }, { group: "held_out" }];
  for (const input of inputs) addInput(input);
}

export function readInterventionPlan(shared) {
  return {
    ...shared,
    operation: "intervention",
    inputs: inputRows().map((row) => ({
      id: row.dataset.inputId,
      group: field(row, "group").value,
      prompt: field(row, "prompt").value,
      ...(isPatch() && { donor_prompt: field(row, "donor_prompt").value }),
      token_alignment: {
        rule: "explicit_token_indices",
        recipient_token_index: field(row, "recipient").valueAsNumber,
        ...(isPatch() && { donor_token_index: field(row, "donor").valueAsNumber }),
      },
    })),
    metric: {
      name: "next_token_probability", units: "probability", target_token: $("intervention-score-token").value,
    },
    intervention: {
      kind: $("investigation-intervention").value, layer: $("intervention-layer").valueAsNumber,
    },
    absolute_tolerance: $("intervention-tolerance").valueAsNumber,
    retain_raw_tensors: $("retain-experiment-tensors").checked,
    resource_limit: {
      ...shared.resource_limit, max_activation_elements: $("activation-element-budget").valueAsNumber,
    },
  };
}

export function reproductionRows(report) {
  const rows = [
    ["Independent reproduction", report.independent_reproduction ? "Measurements reproduced" : "Criterion open"],
    ["Submitted by", report.independent_actor ? "Different account" : "Same or unverified account"],
    ["Comparable scores", `${report.measurements.length} of ${report.planned_measurements ?? "unknown"}`],
    ["Largest absolute difference", `${score(report.max_absolute_difference)} · Frozen tolerance ${report.absolute_tolerance}`],
  ];
  if (report.unknown_versions?.length) {
    rows.push(["Unknown versions", report.unknown_versions.map(name => name.replaceAll("_", " ")).join(", ")]);
  }
  return rows;
}

export function renderInterventionPair(panel, run, pair, arms, input, element) {
  const { intervention } = run.plan;
  const alignment = input.token_alignment;
  const role = input.group === "held_out" ? "Held out" : "Repeatability";
  panel.append(element("p", `${role} · Layer ${intervention.layer} · Recipient token ${alignment.recipient_token_index}`));
  panel.append(element("pre", input.prompt));
  if (input.donor_prompt) {
    panel.append(element("p", `Donor token ${alignment.donor_token_index} · Explicit token indices`),
      element("pre", input.donor_prompt));
  }
  const device = arms.find(arm => arm.device)?.device ?? run.execution?.inputs?.[input.id]?.device;
  const tokens = arms.find(arm => arm.condition === "baseline")?.output?.selected_tokens;
  if (device) panel.append(element("p", `Device ${device} · Alignment ${alignment.rule.replaceAll("_", " ")}`));
  for (const [role, token] of Object.entries(tokens ?? {})) {
    const description = token.omission_reason ?? `${JSON.stringify(token.text)} (ID ${token.id})`;
    panel.append(element("p", `Selected ${role} token ${description}`));
  }
  const columns = element("div", "");
  columns.className = "comparison-columns intervention-arms";
  const report = run.reproduction;
  const matches = row => row.input_id === pair.input_id && row.repetition === pair.repetition && row.seed === pair.seed;
  const comparisons = [...(report?.measurements ?? []), ...(report?.missing_measurements ?? [])].filter(matches);
  for (const condition of ["baseline", "sham", "intervention"]) {
    const arm = arms.find(item => item.condition === condition) ?? { condition, missing_reason: "No observation recorded." };
    const column = element("div", "");
    const label = { baseline: "Baseline", sham: "Sham", intervention: "Intervention" }[arm.condition];
    column.append(element("h4", label), element("p", `Probability ${score(arm.score)}`),
      element("p", `Revision ${arm.observed_revision ?? "unknown"}`));
    if (Number.isFinite(arm.score) && arm.score >= 0 && arm.score <= 1) {
      const bar = element("meter", "");
      bar.min = 0;
      bar.max = 1;
      bar.value = arm.score;
      bar.ariaLabel = label + " next-token probability";
      bar.className = "probability " + condition;
      column.append(bar);
    }
    if (arm.missing_reason) column.append(element("p", arm.missing_reason));
    const comparison = comparisons.find(item => item.condition === condition);
    if (comparison) {
      if ("source_score" in comparison) column.append(element("p", `Source probability ${score(comparison.source_score)}`));
      if (comparison.source_reason) column.append(element("p", `Source: ${comparison.source_reason}`));
      const difference = comparison.absolute_difference;
      const verdict = difference == null ? "Not comparable"
        : difference <= report.absolute_tolerance ? "Within tolerance" : "Outside tolerance";
      column.append(element("p", `Absolute difference ${score(difference)} · ${verdict}`));
    }
    if (arm.hook_cleanup?.forward_hooks_restored) {
      column.append(element("p", "Forward hooks restored after inference."));
    }
    if (arm.activation_summaries) {
      const details = element("details", "");
      details.append(element("summary", "Activation summary"),
        element("pre", JSON.stringify(arm.activation_summaries, null, 2)));
      column.append(details);
    }
    columns.append(column);
  }
  panel.append(columns,
    element("p", `Intervention − baseline: ${score(pair.effect)} · Sham − baseline: ${score(pair.sham_effect)}`));
  if (pair.control_passed === false) panel.append(element("p", "Sham control exceeded tolerance. Excluded from the mean."));
  else if (pair.control_passed === true) panel.append(element("p", "Sham control passed."));
  else panel.append(element("p", "Sham control unavailable."));
  const source = report?.source_pairs?.find(matches);
  if (source) {
    const control = source.control_passed == null ? "unavailable" : source.control_passed ? "passed" : "failed";
    panel.append(element("p", `Source effect ${score(source.effect)} · Sham effect ${score(source.sham_effect)} · Control ${control}`));
  }
}
