const $ = (id) => document.getElementById(id);
const inputRows = () => [...$("intervention-inputs").children];
const field = (row, name) => row.querySelector(`[data-field="${name}"]`);
const isPatch = () => $("investigation-intervention").value === "patch";
const score = (value) => value == null ? "Unavailable" : Number(value).toPrecision(6);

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
  const columns = element("div", "");
  columns.className = "comparison-columns intervention-arms";
  for (const arm of arms) {
    const column = element("div", "");
    const label = { baseline: "Baseline", sham: "Sham", intervention: "Intervention" }[arm.condition];
    column.append(element("h4", label), element("p", `Probability ${score(arm.score)}`),
      element("p", `Revision ${arm.observed_revision ?? "unknown"}`));
    if (arm.missing_reason) column.append(element("p", arm.missing_reason));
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
  if (pair.control_passed === false) panel.append(element("p", "Sham control exceeded tolerance."));
  if (pair.counterexample === true) panel.append(element("p", "Counterexample to the expected direction."));
}
