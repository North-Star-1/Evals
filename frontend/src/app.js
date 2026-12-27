import { validateProjectSetup, parseContractDocument, validateContractSpec, diffContracts,
  canApproveContract, campaignView, createApiClient } from "./core.js";
import { failureExplorerView, reproduceCommand, releaseReportView } from "./reports.js";
import { forensicsWorkspaceView } from "./forensics.js";
import { renderExplorerWorkspace } from "./explorer_dom.js";
import { evidenceLabel } from "./explorer.js";
import { mountInvestigations } from "./investigations.js";
import { mountReferenceWorkflow } from "./reference.js";
import { mountDriftDashboard } from "./drift.js";
import "./visuals.js";

const $ = (id) => document.getElementById(id);
let api, role, projects = [], contracts = [], loadedContract = null, originalSpec = null;
let timer, monitorGeneration = 0;
let traceDownloadUrl;
let tenantId, forensicsTargets = [], forensicsCapability = null;
const lines = (value) => value.split("\n").map((line) => line.trim()).filter(Boolean);
const specKeys = ["contract_slug", "version", "source_type", "finding_refs", "incident_refs",
  "fixture_ref", "fixture_digest", "scenario", "fault_schedule", "invariants", "sampling", "release_policy"];
const toSpec = (contract) => Object.fromEntries(specKeys.map((key) => [key, contract[key]]));

function notice(message, error = false) {
  $("notice").textContent = message;
  $("notice").classList.toggle("error", error);
}
const investigations = mountInvestigations(notice, async (draft) => {
  const client = api;
  await refresh();
  if (client !== api) return;
  $("project-list").value = draft.project_id;
  displayProject();
  $("contract-list").value = draft.id;
  loadContract();
  location.hash = "contracts";
});
const assuranceSections = new Set(["#projects", "#contracts", "#campaigns", "#explorer", "#release-report"]);
const referenceWorkflow = mountReferenceWorkflow();
const driftDashboard = mountDriftDashboard();

function showWorkspace() {
  const hash = window.location.hash;
  const assurance = assuranceSections.has(hash);
  const forensics = hash === "#forensics";
  const reference = hash === "#reference";
  const drift = hash === "#drift";
  $("investigations").hidden = assurance || forensics || reference || drift;
  $("assurance-workspace").hidden = !assurance;
  $("forensics").hidden = !forensics;
  $("reference-workspace").hidden = !reference;
  $("drift-workspace").hidden = !drift;
  $("workspace-title").textContent = drift ? "Drift dashboard" : reference ? "Reference verification"
    : assurance ? "Deployment assurance" : forensics ? "Model forensics" : "Investigations";
  for (const link of document.querySelectorAll("aside nav a")) {
    const current = (assurance && link.hash === "#projects")
      || (forensics && link.hash === "#forensics")
      || (reference && link.hash === "#reference")
      || (drift && link.hash === "#drift")
      || (!assurance && !forensics && !reference && !drift && link.hash === "#investigations");
    if (current) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (assurance) document.getElementById(hash.slice(1)).scrollIntoView();
  else window.scrollTo(0, 0);
}
window.addEventListener("hashchange", showWorkspace);
showWorkspace();

function stopMonitoring() {
  clearTimeout(timer);
  monitorGeneration++;
}
function requireProject() {
  if (!$("project-list").value) throw new Error("Select or create a project first");
  return $("project-list").value;
}
function action(id, event, callback) {
  $(id).addEventListener(event, async (e) => {
    e.preventDefault();
    if (!api && id !== "connection") return notice("Connect with an access token first.", true);
    const button = e.submitter ?? (e.currentTarget instanceof HTMLButtonElement ? e.currentTarget : null);
    if (button) button.disabled = true;
    try { await callback(e); }
    catch (error) {
      notice(error.message + (error.details ? "\n" + JSON.stringify(error.details) : ""), true);
      if (error.status === 401) stopMonitoring();
    } finally {
      if (button) button.disabled = false;
      updateContractActions();
    }
  });
}
function option(select, value, label) {
  const item = document.createElement("option");
  item.value = value;
  item.textContent = label;
  select.append(item);
}
function displayProject() {
  const project = projects.find((item) => item.id === $("project-list").value);
  $("project-detail").textContent = project
    ? JSON.stringify({ adapter: project.adapter, credential_refs: project.credential_refs,
      fixture_versions: project.fixture_versions, tool_inventory: project.tool_inventory }, null, 2)
    : "No project selected.";
  renderContracts();
}
async function refresh() {
  const selected = $("project-list").value;
  [projects, contracts, forensicsTargets] = await Promise.all([api.get("/projects"), api.get("/contracts"), api.get("/forensics/targets")]);
  $("forensics-target").replaceChildren();
  option($("forensics-target"), "", forensicsTargets.length ? "Select an approved target" : "No approved targets configured");
  for (const target of forensicsTargets) option($("forensics-target"), target.target_id, target.model_id + " · " + target.model_revision);
  resetForensicsCapabilities();
  $("project-list").replaceChildren();
  option($("project-list"), "", projects.length ? "Select a project" : "Create your first project");
  for (const project of projects) option($("project-list"), project.id, project.name);
  $("project-list").value = projects.some((item) => item.id === selected) ? selected : (projects[0]?.id ?? "");
  displayProject();
}
function renderContracts() {
  const selected = $("contract-list").value;
  $("contract-list").replaceChildren();
  $("active-contract").replaceChildren();
  option($("contract-list"), "", "New contract");
  option($("active-contract"), "", "Select an approved contract");
  for (const contract of contracts.filter((item) => item.project_id === $("project-list").value)) {
    const label = contract.contract_slug + " · v" + contract.version + " · " + contract.status;
    option($("contract-list"), contract.id, label);
    if (contract.status === "active") option($("active-contract"), contract.id, label);
  }
  $("contract-list").value = contracts.some((item) =>
    item.id === selected && item.project_id === $("project-list").value) ? selected : "";
  loadContract();
}
function loadContract() {
  loadedContract = contracts.find((item) => item.id === $("contract-list").value) ?? null;
  originalSpec = loadedContract ? toSpec(loadedContract) : null;
  if (originalSpec) {
    $("format").value = "json";
    $("contract-source").value = JSON.stringify(originalSpec, null, 2);
  }
  $("contract-state").textContent = loadedContract ? loadedContract.status + " · v" + loadedContract.version : "New contract";
  const provenance = $("contract-provenance");
  provenance.replaceChildren();
  const source = loadedContract?.finding_source;
  if (source) {
    const link = document.createElement("a");
    link.href = "?" + new URLSearchParams({ finding: source.finding_id, revision: source.revision }) + "#investigations";
    link.textContent = `Inspect finding revision ${source.revision}`;
    provenance.append(link, ` · Review ${source.review_id} · ${source.artifact_digests.length} cited artifacts`);
  }
  updateContractActions();
}
function updateContractActions() {
  let changed = true;
  try {
    const changes = originalSpec ? diffContracts(originalSpec, parseContractDocument(
      $("contract-source").value, $("format").value)) : [];
    changed = originalSpec === null || changes.length > 0;
    const previous = loadedContract && contracts
      .filter((item) => item.project_id === loadedContract.project_id
        && item.contract_slug === loadedContract.contract_slug && item.version < loadedContract.version)
      .sort((a, b) => b.version - a.version)[0];
    const approvalChanges = changes.length ? changes : previous ? diffContracts(toSpec(previous), originalSpec) : [];
    $("contract-diff").textContent = originalSpec
      ? (approvalChanges.length ? JSON.stringify(approvalChanges, null, 2) : "First version or no changes to loaded version.")
      : "Load a version to compare changes.";
  } catch { $("contract-diff").textContent = "Fix parsing errors to see the diff."; }
  $("review").disabled = changed || loadedContract?.status !== "draft";
  $("approve").disabled = changed || !canApproveContract({ role, status: loadedContract?.status });
}

action("connection", "submit", async () => {
  stopMonitoring();
  const client = createApiClient({ token: $("token").value });
  const session = await client.get("/session");
  api = client;
  role = session.role;
  tenantId = session.tenant_id;
  $("session").textContent = role + " · tenant " + session.tenant_id;
  await Promise.all([investigations.connect(client, role, session.tenant_id, session.actor_id), refresh()]);
  referenceWorkflow.connect(client, session);
  driftDashboard.connect(client);
  notice("Workspace connected.");
});
$("disconnect").addEventListener("click", () => {
  stopMonitoring(); api = null; role = null; projects = []; contracts = [];
  investigations.disconnect();
  referenceWorkflow.disconnect();
  driftDashboard.disconnect();
  $("token").value = ""; $("session").textContent = "Disconnected.";
  $("project-list").replaceChildren(); displayProject();
  $("campaign-detail").replaceChildren(); $("monitor-status").textContent = "Monitoring stopped.";
  notice("Disconnected.");
  $("explorer-result").hidden = true; $("report-result").hidden = true;
  $("trial-list").replaceChildren();
  tenantId = null; forensicsTargets = []; resetForensicsCapabilities();
  $("forensics-result").textContent = "Disconnected.";
  if (traceDownloadUrl) URL.revokeObjectURL(traceDownloadUrl);
});
action("refresh", "click", refresh);
$("project-list").addEventListener("change", displayProject);
$("contract-list").addEventListener("change", loadContract);
$("contract-source").addEventListener("input", updateContractActions);
$("refund-sample").addEventListener("click", () => {
  $("credentials").value = "test/refund-credentials";
  $("fixtures").value = JSON.stringify({ "refund-simulator": "1" });
  $("tools").value = "refund.lookup_order";
});
$("format").addEventListener("change", updateContractActions);
action("project-form", "submit", async () => {
  const setup = { name: $("project-name").value, adapter: $("adapter").value,
    credential_refs: lines($("credentials").value), fixture_versions: JSON.parse($("fixtures").value),
    tools: lines($("tools").value) };
  const errors = validateProjectSetup(setup, { supportedAdapters: ["mcp-stdio"] });
  if (errors.length) throw new Error(errors.map((item) => item.message).join(". "));
  const { tools, ...payload } = setup;
  const project = await api.post("/projects", { ...payload, tool_inventory: tools,
    isolation_policy: { network_egress: "deny_all", max_cpu_cores: 1, max_memory_mb: 512, timeout_seconds: 60 } });
  await refresh();
  $("project-list").value = project.id; displayProject();
  notice("Project created.");
});
action("contract-file", "change", async () => {
  const file = $("contract-file").files[0];
  if (!file) return;
  if (file.size > 1_000_000) throw new Error("Contract file exceeds 1 MB");
  $("format").value = /\.ya?ml$/i.test(file.name) ? "yaml" : "json";
  $("contract-source").value = await file.text();
  updateContractActions();
});
function validatedSpec() {
  const spec = parseContractDocument($("contract-source").value, $("format").value);
  const errors = validateContractSpec(spec);
  $("contract-validation").textContent = errors.length
    ? errors.map((item) => item.field + " — " + item.message).join("\n")
    : "Local validation passed. Server validates the complete schema and invariant expressions on save.";
  if (errors.length) throw new Error("Contract validation failed");
  return spec;
}
action("validate", "click", () => { validatedSpec(); });
action("save-contract", "click", async () => {
  const spec = validatedSpec();
  if (loadedContract) {
    spec.version = Math.max(0, ...contracts.filter((item) => item.project_id === requireProject()
      && item.contract_slug === spec.contract_slug).map((item) => item.version)) + 1;
  }
  const source = loadedContract?.finding_source;
  const path = source ? `/findings/${source.finding_id}/contracts` : "/contracts";
  const draft = await api.post(path, {
    project_id: requireProject(), format: "json", spec,
    ...(source && { finding_revision: source.revision }),
  });
  await refresh(); $("contract-list").value = draft.id; loadContract();
  notice("Draft saved. Review required before activation.");
});
async function transitionContract(transition) {
  const updated = await api.post("/contracts/" + encodeURIComponent(loadedContract.id) + "/" + transition, {});
  await refresh(); $("contract-list").value = updated.id; loadContract();
  notice("Contract is now " + updated.status + ".");
}
action("review", "click", () => transitionContract("review"));
action("approve", "click", () => transitionContract("approve"));
action("candidate-form", "submit", async () => {
  const candidate = await api.post("/candidates", { ...JSON.parse($("manifest").value), project_id: requireProject() });
  $("candidate-id").value = candidate.id;
  $("candidate-result").textContent = "Registered " + candidate.id;
  notice("Candidate registered.");
});
action("campaign-form", "submit", async () => {
  const campaign = await api.post("/campaigns", { project_id: requireProject(),
    candidate_manifest_id: $("candidate-id").value.trim(),
    baseline_manifest_id: $("baseline-id").value.trim() || null,
    contract_id: $("active-contract").value, spend_cap_minor: Number($("budget").value) });
  $("campaign-id").value = campaign.id;
  startMonitoring();
});
function startMonitoring() {
  stopMonitoring();
  const generation = monitorGeneration;
  const id = $("campaign-id").value.trim();
  const currentApi = api;
  async function poll() {
    try {
      const view = campaignView(await currentApi.get("/campaigns/" + encodeURIComponent(id) + "/monitor"));
      if (generation !== monitorGeneration) return;
      $("campaign-detail").replaceChildren();
      for (const [key, value] of Object.entries(view)) {
        const term = document.createElement("dt"), definition = document.createElement("dd");
        const labels = { status: "Status", candidate: "Candidate", baseline: "Baseline",
          planned: "Planned trials", completed: "Completed trials", invalid: "Invalid trials",
          spend: "Spend · minor units", spendCap: "Spend cap · minor units", stopReason: "Stop reason" };
        term.textContent = labels[key]; definition.textContent = value ?? "Unknown";
        $("campaign-detail").append(term, definition);
      }
      $("monitor-status").textContent = "Updated " + new Date().toLocaleTimeString()
        + (["queued", "running"].includes(view.status) ? " · refreshes every 30 seconds" : " · final state");
      if (["queued", "running"].includes(view.status)) timer = setTimeout(poll, 30000);
    } catch (error) {
      if (generation !== monitorGeneration) return;
      $("monitor-status").textContent = "Refresh failed — displayed data may be stale. " + error.message;
    }
  }
  $("monitor-status").textContent = "Loading campaign…";
  poll();
}
action("monitor-form", "submit", startMonitoring);
$("stop-monitor").addEventListener("click", () => { stopMonitoring(); $("monitor-status").textContent = "Monitoring stopped."; });
window.addEventListener("pagehide", stopMonitoring);

function identityList(id, values) {
  $(id).replaceChildren();
  for (const [label, value] of Object.entries(values)) {
    const term = document.createElement("dt"), definition = document.createElement("dd");
    term.textContent = label; definition.textContent = value ?? "Unknown";
    $(id).append(term, definition);
  }
}
const readable = (value) => value == null ? "Unavailable in recorded evidence." : JSON.stringify(value, null, 2);
async function inspectTrial(id) {
  const currentApi = api;
  $("explorer-result").hidden = true;
  $("explorer-status").textContent = "Loading verified evidence…";
  try {
    const data = await currentApi.get("/trials/" + encodeURIComponent(id) + "/explorer");
    if (currentApi !== api) return;
    const view = failureExplorerView(data);
    identityList("evidence-identity", {
      "Trial": id, "Verification passed": view.verificationPassed,
      "Artifact": view.artifactRef, "Artifact digest": view.artifactDigest,
      "Initial state hash": view.initialStateHash, "Final state hash": view.finalStateHash,
    });
    $("verifier-findings").textContent = readable({
      critical: view.criticalFailures, noncritical: view.noncriticalFailures,
      permissions: view.permissionViolations, schemas: view.schemaViolations,
    });
    $("trial-timeline").replaceChildren();
    for (const event of view.timeline) {
      const item = document.createElement("li");
      const details = document.createElement("details"), summary = document.createElement("summary");
      summary.textContent = event.sequence_no + " · " + (event.tool_name ?? event.method) + " · " + event.status;
      const content = document.createElement("pre");
      content.textContent = readable(event);
      details.append(summary, content); item.append(details); $("trial-timeline").append(item);
    }
    $("expected-state").textContent = readable(view.stateComparison?.expected);
    $("actual-state").textContent = readable(view.stateComparison?.actual);
    $("reproduce-command").textContent = reproduceCommand(id);
    if (traceDownloadUrl) URL.revokeObjectURL(traceDownloadUrl);
    traceDownloadUrl = URL.createObjectURL(new Blob([JSON.stringify(data.trace, null, 2)], { type: "application/json" }));
    $("trace-download").href = traceDownloadUrl;
    $("explorer-result").hidden = false;
    $("explorer-status").textContent = "Artifact digest verified by the server. Recorded replay may miss when responses are unavailable.";
  } catch (error) {
    $("explorer-status").textContent = "Evidence unavailable — " + error.message;
    throw error;
  }
}
action("trial-list-form", "submit", async () => {
  $("trial-list").replaceChildren();
  const trials = await api.get("/campaigns/" + encodeURIComponent($("explorer-campaign").value.trim()) + "/trials");
  if (!trials.length) $("trial-list").textContent = "No trials in this campaign.";
  for (const trial of trials) {
    const button = document.createElement("button");
    button.type = "button"; button.className = "secondary";
    button.textContent = trial.stratum + " · " + trial.job_status + " · " + trial.result + " · " + trial.id;
    button.addEventListener("click", () => {
      $("explorer-trial").value = trial.id;
      $("explorer-form").requestSubmit();
    });
    $("trial-list").append(button);
  }
});
action("explorer-form", "submit", () => inspectTrial($("explorer-trial").value.trim()));
async function loadReport(id) {
  const currentApi = api;
  $("report-result").hidden = true;
  $("report-status").textContent = "Loading signed release report…";
  try {
    const data = await currentApi.get("/decisions/" + encodeURIComponent(id) + "/report");
    if (currentApi !== api) return;
    const view = releaseReportView(data);
    $("decision-outcome").textContent = view.status;
    $("decision-reason").textContent = view.reason;
    identityList("report-identity", {
      "Decision": id, "Manifest digest": view.manifestDigest, "Policy hash": view.policyHash,
      "Contract digest": data.contract_digest, "Signer": view.signer, "Expires": view.expiresAt,
      ...(data.finding_source && {
        "Contract version": data.contract_version,
        "Fixture": data.fixture_ref,
        "Fixture digest": data.fixture_digest,
      }),
    });
    $("report-regression").hidden = !data.finding_source;
    $("report-cases").replaceChildren();
    if (data.finding_source) {
      $("report-regression-level").hidden = !data.regression_protection;
      $("report-regression-level").textContent = data.regression_protection
        ? evidenceLabel(data.regression_protection) : "";
      const link = new URL(location.href);
      link.search = new URLSearchParams({
        finding: data.finding_source.finding_id, revision: String(data.finding_source.revision),
      });
      link.hash = "investigations";
      $("report-finding").href = link.href;
      for (const trial of data.trials ?? []) {
        const item = document.createElement("li");
        const open = document.createElement("button");
        open.type = "button";
        open.className = "secondary";
        open.textContent = `${trial.result} · ${trial.trial_id}`;
        open.addEventListener("click", () => {
          location.hash = "explorer";
          $("explorer-trial").value = trial.trial_id;
          $("explorer-form").requestSubmit();
        });
        item.append(open, document.createTextNode(" " + trial.artifact_digest));
        $("report-cases").append(item);
      }
    }
    $("report-coverage").textContent = readable({ coverage: view.coverage, failures: view.countsAndBounds });
    $("report-strata").textContent = "";
    const pre = document.createElement("pre"); pre.textContent = readable(view.strata); $("report-strata").append(pre);
    $("report-limitations").replaceChildren();
    for (const limitation of view.limitations ?? ["Limitations were not recorded."]) {
      const item = document.createElement("li"); item.textContent = limitation; $("report-limitations").append(item);
    }
    $("report-approvals").textContent = readable(view.approvals);
    $("report-waivers").textContent = readable(view.waivers);
    $("report-result").hidden = false;
    $("report-status").textContent = data.expired
      ? "Signature verified. Decision has expired."
      : "Signature verified by the server.";
  } catch (error) {
    $("report-status").textContent = "Report unavailable — " + error.message;
    throw error;
  }
}
action("report-form", "submit", () => loadReport($("report-decision").value.trim()));
action("decision-form", "submit", async () => {
  const decision = await api.post("/campaigns/" + encodeURIComponent($("decision-campaign").value.trim()) + "/decision", {});
  $("report-decision").value = decision.id;
  await loadReport(decision.id);
});

function resetForensicsCapabilities() {
  forensicsCapability = null;
  $("forensics-capture").disabled = true;
  $("forensics-intervene").disabled = true;
  if ($("forensics-sweep-btn")) $("forensics-sweep-btn").disabled = true;
  $("forensics-capabilities").textContent = "Check capabilities for the selected target and mode.";
}
$("forensics-target").addEventListener("change", resetForensicsCapabilities);
$("forensics-mode").addEventListener("change", resetForensicsCapabilities);
action("forensics-capabilities-form", "submit", async () => {
  const capabilities = await api.post("/forensics/capabilities", {
    target_id: $("forensics-target").value, mode: $("forensics-mode").value,
  });
  forensicsCapability = capabilities;
  const view = forensicsWorkspaceView({ capabilities, capture: null, intervention: null });
  $("forensics-capabilities").textContent = readable(capabilities);
  $("forensics-capture").disabled = !view.activationsAvailable || !["developer", "admin"].includes(role);
  $("forensics-intervene").disabled = !view.interventionEnabled || !["developer", "admin"].includes(role);
  if ($("forensics-sweep-btn")) {
    $("forensics-sweep-btn").disabled = !view.interventionEnabled || !["developer", "admin"].includes(role);
  }
  const target = forensicsTargets.find((item) => item.target_id === $("forensics-target").value);
  renderExplorerWorkspace(document, {
    registration: target ? {
      model_id: target.model_id,
      family: target.family || "unknown",
      access_mode: $("forensics-mode").value,
      backend: "pytorch",
    } : null,
  });
  $("forensics-status").textContent = view.activationsAvailable
    ? "Scoped activation capture available." : "Only the listed observable signals are available for this mode.";
});
function integerList(id) {
  const parts = $(id).value.split(",").map((value) => value.trim());
  if (parts.some((value) => !/^\d+$/.test(value))) throw new Error("Enter comma-separated nonnegative integers");
  return parts.map(Number);
}
async function submitForensics(kind) {
  if (!forensicsCapability) throw new Error("Check target capabilities first");
  const target = forensicsTargets.find((item) => item.target_id === $("forensics-target").value);
  if (!target) throw new Error("Select a configured target");
  const layers = integerList("forensics-layers"), positions = integerList("forensics-tokens");
  const request = {
    target_id: target.target_id, mode: $("forensics-mode").value, kind,
    prompt: $("forensics-prompt").value,
    plan: {
      tenant_id: tenantId, model_id: target.model_id, model_revision: target.model_revision,
      approved: false, layers, token_indices: positions,
      max_elements: Number($("forensics-elements").value),
      max_runtime_seconds: Number($("forensics-runtime").value),
      retain_raw_tensors: $("forensics-raw").checked,
      retention_seconds: Number($("forensics-retention").value),
    },
  };
  if (kind === "intervention") Object.assign(request, {
    intervention: { kind: $("forensics-kind").value, layer: layers[0], token_index: positions[0] },
    seeds: integerList("forensics-seeds"), target_token: $("forensics-score-token").value,
    patch_prompt: $("forensics-donor").value || null,
  });
  const result = await api.post("/forensics/jobs", request);
  $("forensics-job").value = result.job_id;
  $("forensics-status").textContent = "Job queued in the forensics pool. Refresh result to inspect completion.";
  $("forensics-result").textContent = "Queued " + result.job_id;
}
async function queueExplorerDiagnostic(question, plan) {
  if (!forensicsCapability) throw new Error("Check target capabilities first");
  const target = forensicsTargets.find((item) => item.target_id === $("forensics-target").value);
  if (!target) throw new Error("Select a configured target");
  const client = api;
  const investigation = await client.post("/investigations", { target_id: target.target_id, question });
  const path = `/investigations/${investigation.id}`;
  const saved = await client.post(`${path}/plans`, plan);
  const run = await client.post(`${path}/runs`, { plan_version: saved.version });
  if (client !== api) return;
  $("forensics-status").textContent = "Diagnostic queued.";
  location.hash = "investigations";
  await investigations.openRun(investigation.id, run.run_id);
}

action("forensics-capture-form", "submit", () => {
  if ($("forensics-raw").checked || !$("forensics-score-token").value) return submitForensics("capture");
  const positions = integerList("forensics-tokens");
  const donor = $("forensics-donor").value || null;
  const donorPositions = $("forensics-donor-tokens").value ? integerList("forensics-donor-tokens") : [];
  if (donorPositions.length && donorPositions.length !== positions.length) {
    throw new Error("Provide one donor token position per selected recipient token, or leave the mapping empty.");
  }
  return queueExplorerDiagnostic("Inspect the selected layers and token positions", {
    operation: "diagnostic", protocol_version: "diagnostic-v2", mode: "inspection",
    input_set_version: "explorer-prompt-v1", expected_direction: "no_change",
    inputs: [{ id: "prompt", group_id: "prompt", prompt: $("forensics-prompt").value, donor_prompt: donor }],
    selection: { kind: "inspect", layers: integerList("forensics-layers"), positions,
      components: ["residual", "attn", "mlp"], donor_positions: Object.fromEntries(donorPositions.map((item, i) => [positions[i], item])) },
    metric: { name: "next_token_probability", units: "probability", target_token: $("forensics-score-token").value },
    repetitions: 1, seeds: [0],
    resource_limit: { max_runtime_seconds: $("forensics-runtime").valueAsNumber,
      max_activation_elements: $("forensics-elements").valueAsNumber },
  });
});
action("forensics-intervention-form", "submit", () => submitForensics("intervention"));
action("forensics-result-form", "submit", async () => {
  $("forensics-result").textContent = "Loading result…";
  const query = $("forensics-export").checked ? "?include_raw=true" : "";
  $("forensics-export").checked = false;
  const data = await api.get("/forensics/jobs/" + encodeURIComponent($("forensics-job").value.trim()) + query);
  const view = forensicsWorkspaceView(data);
  $("forensics-status").textContent = data.status + (data.error ? " · " + data.error : "");
  $("forensics-result").textContent = readable({
    ...view, execution: data.execution, stop_reason: data.stop_reason,
    expires_at: data.expires_at, raw_omission_reason: data.raw_omission_reason,
    raw_tensors: data.capture?.raw_tensors ?? null,
  });
  const target = forensicsTargets.find((item) => item.target_id === $("forensics-target").value);
  renderExplorerWorkspace(document, {
    registration: target ? { model_id: target.model_id, access_mode: $("forensics-mode").value } : null,
    tokens: data.capture?.tokens ?? [],
    captureSummaries: data.capture?.summaries ?? [],
    attentionHeads: data.capture?.attention_heads ?? [],
    layerPredictions: data.capture?.layer_predictions ?? [],
    evidenceAssessment: data.evidence_assessment,
  });
});
$("forensics-sweep-metric").addEventListener("change", () => {
  const metric = $("forensics-sweep-metric").value;
  const useFoil = metric === "candidate_margin" || metric === "sequence_contrast";
  $("forensics-sweep-foil-field").hidden = !useFoil;
  $("forensics-sweep-foil").required = useFoil;
  $("forensics-sweep-reduction-field").hidden = metric !== "sequence_contrast";
});

action("forensics-sweep-form", "submit", async () => {
  if (!forensicsCapability) throw new Error("Check target capabilities first");
  const target = forensicsTargets.find((item) => item.target_id === $("forensics-target").value);
  if (!target) throw new Error("Select a configured target");
  const seeds = integerList("forensics-seeds");
  const positions = integerList("forensics-tokens");
  const kind = $("forensics-kind").value;
  const donorPositions = $("forensics-donor-tokens").value ? integerList("forensics-donor-tokens") : [];
  if (kind === "patch" && donorPositions.length !== positions.length) {
    throw new Error("Provide one donor token position per selected recipient token.");
  }
  const name = $("forensics-sweep-metric").value;
  const targetToken = $("forensics-score-token").value;
  if (!targetToken) throw new Error("Enter the target continuation, including any leading space.");
  const metric = { name, target_token: targetToken, units: name === "next_token_probability" ? "probability" : "nats" };
  if (name === "candidate_margin" || name === "sequence_contrast") metric.foil_token = $("forensics-sweep-foil").value;
  if (name === "sequence_contrast") metric.reduction = $("forensics-sweep-reduction").value;
  const components = Array.from($("forensics-sweep-component").selectedOptions, (option) => option.value);
  await queueExplorerDiagnostic("Which selected locations change the candidate score?", {
    operation: "diagnostic", ...(name === "next_token_probability" ? {} : { protocol_version: "diagnostic-v2", mode: "sweep" }),
    input_set_version: "explorer-prompt-v1", expected_direction: $("forensics-sweep-direction").value,
    inputs: [{ id: "prompt", group_id: "prompt", prompt: $("forensics-prompt").value,
      donor_prompt: kind === "patch" ? $("forensics-donor").value : null }],
    selection: { kind, layers: integerList("forensics-layers"), positions,
      components,
      donor_positions: kind === "patch" ? Object.fromEntries(donorPositions.map((value, index) => [positions[index], value])) : {} },
    metric,
    repetitions: seeds.length, seeds,
    resource_limit: { max_runtime_seconds: $("forensics-runtime").valueAsNumber,
      max_activation_elements: $("forensics-elements").valueAsNumber },
  });
});
