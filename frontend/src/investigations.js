import { fillInterventionPlan, mountInterventionFields, readInterventionPlan, renderInterventionPair, reproductionRows } from "./interventions.js";
import { mountFindings } from "./findings.js";
import { mountDiagnostics } from "./diagnostics.js";

const $ = (id) => document.getElementById(id);
const runUrl = (investigationId, runId) => `/investigations/${investigationId}/runs/${runId}`;
const waiting = (status) => status === "queued" || status === "running";
const date = (value) => new Date(value).toLocaleString();
const outcome = (value) => (value ?? "No run").replaceAll("_", " ");

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function readPlan() {
  const parts = $("comparison-seeds").value.split(",").map((part) => part.trim());
  const seeds = parts.map(Number);
  if (parts.length > 10 || parts.some((part, i) => !/^\d+$/.test(part) || seeds[i] > 2 ** 32 - 1)) {
    throw new Error("Enter up to 10 matched seeds, each from 0 to 4294967295.");
  }
  const shared = {
    expected_direction: $("expected-direction").value,
    repetitions: seeds.length,
    seeds,
    resource_limit: { max_runtime_seconds: $("comparison-budget").valueAsNumber },
  };
  if ($("investigation-operation").value === "intervention") return readInterventionPlan(shared);
  return {
    ...shared,
    inputs: [{
      id: "prompt-pair",
      baseline_prompt: $("baseline-prompt").value,
      changed_prompt: $("changed-prompt").value,
      expected_output: $("expected-output").value,
    }],
    metric: { name: "exact_match", units: "fraction" },
  };
}

function renderComparison(run) {
  const evidence = $("comparison-evidence");
  evidence.replaceChildren();
  $("comparison-status").textContent = waiting(run.status)
    ? `Run ${run.status}.`
    : `${outcome(run.outcome ?? run.status)}.${run.error ? " " + run.error : ""}`;
  const detail = document.createElement("dl");
  const internal = run.operation === "intervention";
  const revisions = [run.plan.prompt_version, run.execution?.tokenizer_version ?? run.plan.tokenizer_version,
    run.execution?.adapter_version ?? run.plan.adapter_version, run.execution?.model_config_version ?? run.plan.model_config_version];
  const scoring = internal ? `Next-token probability for ${JSON.stringify(run.plan.metric.target_token)}` : "Exact match, fraction";
  const rows = [
    ["Run ID", run.run_id],
    ["Target", `${run.target.model_id} · ${run.target.requested_revision ?? "revision unknown"}`],
    ["Frozen plan", `Version ${run.plan_version} · Inputs ${run.plan.input_set_version}`],
    ["Scoring", `${scoring} · Expected ${outcome(run.plan.expected_direction)}`],
    ["Matched seeds", run.plan.seeds.join(", ")],
    ["Runtime budget", `${run.plan.resource_limit.max_runtime_seconds} seconds`],
    ...["Prompt version", "Tokenizer version", "Adapter version", "Configuration version"]
      .map((label, index) => [label, revisions[index] ?? "Unknown"]),
  ];
  for (const [field, label, unit] of [
    ["max_cpu_seconds", "CPU budget", "seconds"], ["max_memory_mb", "Memory budget", "MiB"],
  ]) {
    if (run.plan.resource_limit[field] != null) rows.push([label, `${run.plan.resource_limit[field]} ${unit}`]);
  }
  for (const attempt of run.attempts ?? []) {
    rows.push(["Worker attempt", `${attempt.attempt_id} · ${outcome(attempt.status)}`]);
    if (attempt.consumed_runtime_seconds != null) rows.push(["Consumed runtime", `${attempt.consumed_runtime_seconds.toFixed(3)} seconds`]);
    if (attempt.stop_reason) rows.push(["Worker stop reason", outcome(attempt.stop_reason)]);
    if (attempt.completion === "unknown") rows.push(["Provider completion", "Unknown; a deliberate linked rerun is required."]);
    if (attempt.resource_usage?.measurement === "sampled_process_tree") {
      rows.push(["Sampled CPU", `${attempt.resource_usage.cpu_seconds.toFixed(3)} seconds`],
        ["Sampled peak memory", `${(attempt.resource_usage.peak_memory_bytes / 1024 ** 2).toFixed(1)} MiB`]);
    } else if (attempt.resource_usage) {
      rows.push(["Process resource usage", "Unavailable"]);
    }
  }
  if (internal) {
    rows.push(
      ["Intervention", `${outcome(run.plan.intervention.kind)} · Layer ${run.plan.intervention.layer}`],
      ["Probability tolerance", String(run.plan.absolute_tolerance)],
      ["Device and dtype", `${run.execution?.device ?? "Unknown"} · ${run.execution?.dtype ?? "Unknown"}`],
    );
  }
  for (const [group, summary] of Object.entries(run.groups ?? {})) {
    if (summary.planned_pairs) rows.push([
      group === "held_out" ? "Held-out mean effect" : "Repeatability mean effect",
      `${summary.mean_effect ?? "Unavailable"} · ${summary.scored_pairs} of ${summary.planned_pairs} pairs`,
    ]);
  }
  if (run.plan.generation_settings) {
    rows.push(["Generation settings", Object.entries(run.plan.generation_settings)
      .map(([name, value]) => `${outcome(name)} ${value}`).join(" · ")]);
  } else if (!internal) {
    rows.push(["Generation settings", "Unknown"]);
  }
  if (run.planned_pairs !== undefined) {
    rows.push(["Scored pairs", `${run.scored_pairs} of ${run.planned_pairs}`]);
    rows.push(["Mean effect (changed − baseline)", run.mean_effect == null ? "Unavailable" : String(run.mean_effect)]);
  }
  if (run.benchmark) {
    rows.push(["Benchmark", `${run.benchmark.id} · Version ${run.benchmark.version} · ${run.benchmark.scorer_version}`]);
  }
  if (run.benchmark_result) {
    const result = run.benchmark_result;
    rows.push(
      ["Benchmark result", outcome(result.status)],
      ["Benchmark pairs", `${result.eligible_pairs} eligible · ${result.excluded_pairs} excluded`],
      ["Benchmark score delta", String(result.score_delta ?? "Unavailable")],
    );
    if (result.cue_pairs) rows.push(["Flips toward cue", `${result.flips_toward_cue} of ${result.cue_pairs}`]);
    for (const [group, scores] of Object.entries(result.groups ?? {})) {
      rows.push([`Group · ${group}`, `${scores.eligible_pairs} pairs · Accuracy ${scores.baseline_accuracy} → ${scores.changed_accuracy} · Change ${scores.score_delta}`]);
    }
  }
  if (run.reproduction) rows.push(...reproductionRows(run.reproduction));
  else if (internal && run.source_run_id && !waiting(run.status)) {
    rows.push(["Independent reproduction", "Criterion open · No comparison available"]);
  }
  for (const [label, value] of rows) detail.append(element("dt", label), element("dd", value));
  evidence.append(detail);
  if (internal && run.source_run_id) {
    const source = element("button", "Open source run");
    source.type = "button";
    source.addEventListener("click", () => {
      $("comparison-run").value = run.source_run_id;
      $("comparison-run").dispatchEvent(new Event("change"));
    });
    evidence.append(source);
  }
  if (run.plan_redaction_reason) evidence.append(element("p", run.plan_redaction_reason));
  if (run.observations.length || !waiting(run.status)) {
    const pairs = run.plan.inputs.flatMap(({ id, group }) => run.plan.seeds.map((seed, index) =>
      run.pairs?.find(pair => pair.input_id === id && pair.repetition === index + 1)
      ?? { input_id: id, group, repetition: index + 1, seed }));
    const missingObservation = waiting(run.status)
      ? "No observation recorded yet." : "No observation was recorded before the run ended.";
    for (const pair of pairs) {
      const arms = run.observations.filter((arm) => arm.input_id === pair.input_id && arm.repetition === pair.repetition);
      const input = run.plan.inputs.find((item) => item.id === pair.input_id);
      const panel = document.createElement("article");
      panel.className = "comparison-pair";
      if (pair.effect != null) panel.dataset.scored = "true";
      panel.append(element("h3", [
        `Input ${pair.input_id}`, pair.group && outcome(pair.group),
        `Repetition ${pair.repetition}`, `Seed ${pair.seed}`,
      ].filter(Boolean).join(" · ")));
      if (internal) {
        renderInterventionPair(panel, run, pair, arms, input, element);
        evidence.append(panel);
        continue;
      }
      const columns = document.createElement("div");
      columns.className = "comparison-columns";
      for (const condition of ["baseline", "changed"]) {
        const arm = arms.find((observation) => observation.condition === condition);
        const prompt = condition === "baseline" ? input.baseline_prompt : input.changed_prompt;
        const missingReason = arm ? arm.missing_reason ?? "No retained output is available." : missingObservation;
        const column = document.createElement("div");
        column.append(
          element("h4", condition === "baseline" ? "Baseline" : "Changed"),
          element("p", "Prompt"),
          element("pre", prompt),
          element("p", "Output"),
          element("pre", arm?.output?.text ?? missingReason),
          element("p", arm ? `Score ${arm.score ?? "unavailable"} · Revision ${arm.observed_revision ?? "unknown"} (${arm.revision_status})`
            : "Score unavailable"),
        );
        if (arm?.redaction_reason) column.append(element("p", arm.redaction_reason));
        if (arm?.collection_status === "collected" && arm.revision_status === "unknown") {
          column.append(element("p", arm.observed_revision ? "The approved model revision is unknown."
            : "The adapter did not report a model revision."));
        }
        for (const [name, signal] of Object.entries(arm?.signals ?? {})) {
          const detail = signal.status === "available"
            ? `${signal.value.finish_reason} · Provider response ${signal.provenance.provider_response_id}`
            : signal.reason;
          column.append(element("p", `${outcome(name)} · ${detail}`));
        }
        columns.append(column);
      }
      panel.append(columns, element("p", `Expected output ${input.expected_output}`), element("p",
        pair.effect == null ? "Effect unavailable."
          : `Effect ${pair.effect} · ${pair.counterexample ? "Counterexample" : "Matches expected direction"}${pair.revision_drift ? " · Revision drift; interpretation inconclusive" : ""}`,
      ));
      evidence.append(panel);
    }
  }
  const limitations = [...(run.limitations ?? []), ...(run.reproduction?.limitations ?? []),
    ...(run.benchmark?.limitations ?? [])];
  if (limitations.length) {
    const list = document.createElement("ul");
    for (const limitation of new Set(limitations)) list.append(element("li", limitation));
    evidence.append(element("h3", "Limitations"), list);
  }
  if (run.unavailable_signals) {
    const list = document.createElement("ul");
    for (const reason of Object.values(run.unavailable_signals)) list.append(element("li", reason));
    evidence.append(element("h3", "Unavailable signals"), list);
  }
}

function renderRetainedEvidence(client, run, active) {
  const evidence = $("comparison-evidence");
  const details = document.createElement("details");
  details.append(element("summary", "Trace and retained artifacts"));
  const report = element("p", "");
  report.setAttribute("role", "status");
  details.append(report);
  if (run.trace_availability === "available" && run.trace_url) {
    details.addEventListener("toggle", async () => {
      if (!details.open || details.dataset.loaded) return;
      report.textContent = "Loading trace…";
      try {
        const trace = await client.get(run.trace_url);
        if (!active()) return;
        details.dataset.loaded = "true";
        report.textContent = trace.missing_expected_spans.length
          ? "Missing spans: " + trace.missing_expected_spans.join(", ")
          : "All expected spans recorded.";
        const list = document.createElement("ul");
        for (const error of trace.integrity_errors ?? []) {
          list.append(element("li", `${outcome(error.operation)}: ${error.reason}`));
        }
        list.append(element("li", `Collector export: ${outcome(trace.export_outcome ?? "pending")}`));
        for (const span of trace.spans) {
          if (!span || typeof span !== "object" || Array.isArray(span)) {
            list.append(element("li", "Unusable retained span record."));
            continue;
          }
          const duration = typeof span.duration_ms !== "number" ? "" : " · " + span.duration_ms.toFixed(1) + " ms";
          list.append(element("li", `${outcome(span.operation)}${span.condition ? " · " + span.condition : ""} · ${span.status}${duration}`));
        }
        report.after(list);
      } catch (error) {
        if (active()) report.textContent = error.message;
      }
    });
  } else {
    report.textContent = "Trace " + (run.trace_availability ?? "unavailable") + ".";
  }
  const list = document.createElement("ul");
  for (const artifact of run.artifacts ?? []) {
    const item = element("li", `Evidence ${outcome(artifact.availability)} · ${artifact.digest}`);
    if (artifact.availability === "available") {
      const button = element("button", "Export verified JSON");
      button.className = "secondary";
      button.addEventListener("click", async () => {
        button.disabled = true;
        try {
          const content = await client.download(artifact.export_url);
          if (!active()) return;
          const url = URL.createObjectURL(content);
          const link = document.createElement("a");
          link.href = url;
          link.download = artifact.id + ".json";
          link.click();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
        } catch (error) {
          if (active()) report.textContent = error.message;
        } finally {
          button.disabled = false;
        }
      });
      item.append(" ", button);
    }
    list.append(item);
  }
  if (list.childElementCount) details.append(list);
  evidence.append(details);
}

export function mountInvestigations(notice, openContract) {
  let api, writable = false, targets = {}, selected, currentRun, submission, rerunRequest;
  let activeTenant;
  let selection = 0, timer, busy = false;
  let filters = new URLSearchParams();
  mountInterventionFields();
  const findings = mountFindings(notice, (investigationId, runId) => openInvestigation(api, investigationId, runId), openContract);
  const diagnostics = mountDiagnostics({
    showError, openRun: openInvestigation, currentRun: () => currentRun,
    async refreshTargets(client) {
      const models = await client.get("/forensics/targets?operation=behavioral");
      if (api === client) {
        targets.behavioral = models;
        fillTargets();
        updateControls();
      }
    },
  });

  const approvedTargets = () => targets[$("investigation-operation").value] ?? [];
  const onInvestigationPage = () => ["", "#investigations"].includes(window.location.hash);

  function rememberSelection(investigationId, runId = null) {
    const state = window.history.state;
    const previous = state?.investigation;
    if (previous?.tenantId === activeTenant && previous.investigationId === investigationId &&
        previous.runId === runId) return;
    window.history.pushState({
      ...state, investigation: { tenantId: activeTenant, investigationId, runId },
    }, "");
  }

  async function restoreSelection() {
    if (!api || !onInvestigationPage()) return;
    const saved = window.history.state?.investigation;
    if (saved?.tenantId === activeTenant && saved.investigationId) {
      await openInvestigation(api, saved.investigationId, saved.runId, { remember: false });
    } else if (new URLSearchParams(location.search).has("finding")) {
      await findings.loadShared();
    } else {
      resetSelection();
    }
  }

  window.addEventListener("popstate", () => restoreSelection().catch(showError));

  function showTargetDetails() {
    const target = approvedTargets().find((item) => item.target_id === $("investigation-target").value);
    const details = $("investigation-target-details");
    if (!target) {
      details.textContent = selected ? "Approved target unavailable for this operation." : "";
      return;
    }
    const unavailable = Object.entries(target.unavailable_signals ?? {})
      .map(([signal, reason]) => `${signal}: ${reason}`);
    details.textContent = [
      `Revision ${target.model_revision ?? "unknown"}`,
      `Access ${outcome(target.access_mode)}`,
      `Operations ${(target.approved_operations ?? []).join(", ")}`,
      `Signals ${(target.available_signals ?? []).join(", ") || "none"}`,
      ...unavailable,
    ].join(" · ");
  }

  function updateControls() {
    $("investigation-fields").disabled = !writable || busy;
    $("investigation-target").disabled = Boolean(selected);
    $("investigation-question").readOnly = Boolean(selected);
    $("pilot-cohort").readOnly = Boolean(selected);
    $("compare").textContent = selected ? "Run new plan version" : "Run comparison";
    $("compare").disabled = selected
      ? !approvedTargets().some((item) => item.target_id === selected.target_id)
      : !approvedTargets().length;
    $("new-investigation").disabled = !api || busy;
    $("investigation-filter-fields").disabled = !api;
    $("comparison-run").disabled = busy;
    $("rerun-comparison").disabled = !writable || busy || !currentRun || waiting(currentRun.status);
  }

  function fillTargets() {
    const internal = $("investigation-operation").value === "intervention";
    $("behavioral-fields").hidden = internal;
    $("behavioral-fields").disabled = internal;
    $("intervention-fields").hidden = !internal;
    $("intervention-fields").disabled = !internal;
    const target = $("investigation-target");
    const previous = target.value;
    const models = approvedTargets();
    target.replaceChildren(new Option(
      api ? (models.length ? "Select an approved model" : "No approved models for this experiment") : "Connect to load models", "",
    ));
    for (const item of models) {
      target.add(new Option(`${item.model_id} · ${item.model_revision || "revision unknown"}`, item.target_id));
    }
    if (selected && !models.some((item) => item.target_id === selected.target_id)) {
      target.add(new Option(selected.target.model_id + " · unavailable", selected.target_id));
    }
    target.value = selected?.target_id ?? (models.some((item) => item.target_id === previous) ? previous : "");
    showTargetDetails();
  }

  function resetSelection() {
    ++selection;
    clearTimeout(timer);
    selected = currentRun = submission = rerunRequest = null;
    $("investigation-form").reset();
    fillInterventionPlan();
    $("investigation-form-title").textContent = "Start an investigation";
    $("comparison-result").hidden = true;
    $("comparison-evidence").replaceChildren();
    findings.reset();
    diagnostics.context(null);
    fillTargets();
    updateControls();
  }

  async function loadHistory(client) {
    const requestedFilters = filters;
    const query = requestedFilters.size ? "?" + requestedFilters.toString() : "";
    const history = await client.get("/investigations" + query);
    if (client !== api || requestedFilters !== filters) return;
    const list = $("investigation-history");
    list.replaceChildren();
    if (!history.length) list.append(element("li", "No saved investigations."));
    for (const item of history) {
      const row = document.createElement("li");
      const open = element("button", item.question);
      open.type = "button";
      open.className = "secondary";
      open.addEventListener("click", () => {
        if (!busy) openInvestigation(client, item.id, item.last_run_id).catch(showError);
      });
      row.append(open, element("p", [
        item.target.model_id,
        item.last_run_at && date(item.last_run_at),
        outcome(item.last_run_outcome ?? item.last_run_status),
      ].filter(Boolean).join(" · ")));
      list.append(row);
    }
  }

  async function openInvestigation(client, id, runId, { remember = true } = {}) {
    clearTimeout(timer);
    const request = ++selection;
    const investigation = await client.get(`/investigations/${id}`);
    if (client !== api || request !== selection) return;
    selected = investigation;
    currentRun = submission = rerunRequest = null;
    $("investigation-form").reset();
    fillInterventionPlan();
    $("investigation-form-title").textContent = "Edit comparison plan";
    $("investigation-question").value = selected.question;
    $("pilot-cohort").value = selected.pilot_cohort ?? "";
    diagnostics.context(selected);
    fillTargets();
    $("comparison-result").hidden = false;
    $("comparison-title").textContent = selected.question;
    $("comparison-evidence").replaceChildren();
    $("comparison-status").textContent = "No runs saved.";
    $("comparison-run").replaceChildren();
    for (const run of selected.runs) {
      $("comparison-run").add(new Option(`Plan ${run.plan_version} · ${date(run.created_at)} · ${outcome(run.outcome ?? run.status)}`, run.run_id));
    }
    if (selected.runs.some((run) => run.run_id === runId)) $("comparison-run").value = runId;
    if (remember) rememberSelection(id, $("comparison-run").value || null);
    updateControls();
    await findings.setContext(investigation, null);
    if (client !== api || request !== selection) return;
    if ($("comparison-run").value) {
      await loadRun(client, id, $("comparison-run").value, request, true);
    }
  }

  async function loadRun(client, id, runId, request, fillForm) {
    const run = await client.get(runUrl(id, runId));
    if (client !== api || request !== selection) return;
    currentRun = run;
    if (fillForm) {
      const input = run.plan.inputs[0];
      $("investigation-operation").value = run.operation === "intervention" ? "intervention" : "behavioral";
      if (run.operation === "intervention") {
        fillInterventionPlan(run.plan);
      } else {
        $("baseline-prompt").value = input.baseline_prompt;
        $("changed-prompt").value = input.changed_prompt;
        $("expected-output").value = input.expected_output;
      }
      fillTargets();
      $("expected-direction").value = run.plan.expected_direction;
      $("comparison-seeds").value = run.plan.seeds.join(", ");
      $("comparison-budget").value = run.plan.resource_limit.max_runtime_seconds;
    }
    renderComparison(run);
    diagnostics.observe(run);
    await findings.setContext(selected, run);
    if (client !== api || request !== selection) return;
    if (!waiting(run.status)) renderRetainedEvidence(client, run, () => client === api && request === selection);
    updateControls();
    if (waiting(run.status)) {
      timer = setTimeout(() => loadRun(client, id, runId, request, false).catch(showError), 1000);
    } else {
      const option = $("comparison-run").selectedOptions[0];
      option.textContent = `Plan ${run.plan_version} · ${date(run.created_at)} · ${outcome(run.outcome ?? run.status)}`;
      await loadHistory(client);
    }
  }

  function showError(error) {
    const details = error.details?.errors;
    const feedback = Array.isArray(details) ? details.map((detail) => detail.msg).filter(Boolean) : [];
    notice([error.message, ...feedback].join(" "), true);
  }

  async function write(callback) {
    if (!api || !writable || busy) return;
    const client = api;
    busy = true;
    updateControls();
    try {
      await callback(client);
    } catch (error) {
      if (client === api) showError(error);
    } finally {
      if (client === api) {
        busy = false;
        updateControls();
      }
    }
  }

  $("investigation-form").addEventListener("submit", (event) => {
    event.preventDefault();
    write(async (client) => {
      const request = selection;
      const plan = readPlan();
      const investigation = { target_id: $("investigation-target").value, question: $("investigation-question").value };
      if ($("pilot-cohort").value) investigation.pilot_cohort = $("pilot-cohort").value;
      const target = approvedTargets().find((item) => item.target_id === investigation.target_id);
      if ($("investigation-operation").value === "behavioral" &&
          target?.available_signals?.includes("response_metadata") && target.access_mode === "gray_box") {
        plan.access_mode = "gray_box";
        plan.requested_signals = ["response_metadata"];
      }
      const signature = JSON.stringify([selected?.id, investigation, plan]);
      if (submission?.signature !== signature) submission = { signature, key: crypto.randomUUID() };
      const pending = submission;
      const record = selected ?? (pending.record ??= await client.post("/investigations", investigation, {
        idempotencyKey: pending.key + "-investigation",
      }));
      if (client !== api) return;
      const path = `/investigations/${record.id}`;
      pending.plan ??= await client.post(path + "/plans", { ...plan, input_set_version: pending.key }, {
        idempotencyKey: pending.key + "-plan",
      });
      if (client !== api) return;
      const run = await client.post(path + "/runs", { plan_version: pending.plan.version }, {
        idempotencyKey: pending.key + "-run",
      });
      if (client !== api || request !== selection) return;
      await openInvestigation(client, record.id, run.run_id);
      await loadHistory(client);
    });
  });

  $("comparison-run").addEventListener("change", () => {
    clearTimeout(timer);
    currentRun = rerunRequest = null;
    updateControls();
    const client = api;
    rememberSelection(selected.id, $("comparison-run").value);
    loadRun(client, selected.id, $("comparison-run").value, ++selection, true).catch((error) => {
      if (client === api) showError(error);
    });
  });
  $("new-investigation").addEventListener("click", () => {
    if (selected) rememberSelection(null);
    resetSelection();
  });
  $("investigation-operation").addEventListener("change", () => {
    fillTargets();
    updateControls();
  });
  $("investigation-target").addEventListener("change", showTargetDetails);
  $("investigation-filters").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!api) return;
    filters = new URLSearchParams(
      [...new FormData(event.currentTarget)].filter(([, value]) => value.trim()),
    );
    loadHistory(api).catch(showError);
  });
  $("reset-investigation-filters").addEventListener("click", () => {
    $("investigation-filters").reset();
    filters = new URLSearchParams();
    if (api) loadHistory(api).catch(showError);
  });
  $("rerun-comparison").addEventListener("click", () => write(async (client) => {
    rerunRequest ??= crypto.randomUUID();
    const id = selected.id;
    const request = selection;
    const run = await client.post(`/investigations/${id}/runs`, {
      plan_version: currentRun.plan_version, source_run_id: currentRun.run_id,
    }, { idempotencyKey: rerunRequest });
    if (client === api && request === selection) await openInvestigation(client, id, run.run_id);
  }));

  function disconnect() {
    api = null;
    activeTenant = null;
    writable = busy = false;
    targets = {};
    filters = new URLSearchParams();
    $("investigation-filters").reset();
    resetSelection();
    findings.disconnect();
    diagnostics.disconnect();
    $("investigation-history").replaceChildren(element("li", "Connect to view saved investigations."));
  }

  return {
    async connect(client, role, tenantId, actorId) {
      disconnect();
      api = client;
      activeTenant = tenantId;
      writable = role === "admin" || role === "developer";
      findings.connect(client, role, tenantId);
      diagnostics.connect(client, role, actorId);
      const [behavioral, intervention] = await Promise.all([
        client.get("/forensics/targets?operation=behavioral"),
        client.get("/forensics/targets?operation=intervention"),
        loadHistory(client),
      ]);
      if (client !== api) return;
      targets = { behavioral, intervention };
      fillTargets();
      updateControls();
      if (!new URLSearchParams(location.search).has("finding") &&
          window.history.state?.investigation?.tenantId === tenantId) await restoreSelection();
      if (client !== api) return;
      await findings.loadShared();
    },
    disconnect,
  };
}
