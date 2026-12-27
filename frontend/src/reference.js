const terminal = new Set(["succeeded", "failed", "rejected", "interrupted", "cancelled"]);
const idPattern = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const roles = { reference: "Reference", reference_repeat: "Reference repeat", candidate: "Candidate" };
const arms = ["clean", "changed", "clean_sham", "changed_sham", "patched", "matched_control", "reverse", "half_strength"];
const number = (value) => Number.isFinite(value) ? String(value) : "Unavailable";
const label = (value) => value.replaceAll("_", " ");

export function groupArms(result, group) {
  return (result?.branches ?? []).flatMap((branch) => branch.cells.filter((cell) => cell.group_id === group)
    .map((cell) => [roles[branch.role], cell.input_id, cell.repetition, cell.seed,
      ...arms.map((arm) => number(cell.scores?.[arm]))]));
}

function node(tag, value) {
  const item = document.createElement(tag);
  item.textContent = value;
  return item;
}

function download(blob, filename) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function mountReferenceWorkflow() {
  const element = (name) => document.getElementById("reference-" + name);
  const value = (name) => element(name).value.trim();
  const id = (name) => {
    const value_ = value(name);
    if (!idPattern.test(value_)) throw new Error("Enter a valid ID for " + element(name).labels[0].textContent);
    return value_;
  };
  const status = (text) => { element("status").textContent = text; };
  const summary = (name, ...items) => element(name + "-summary").replaceChildren(
    ...items.filter(Boolean).map((text) => node("p", text)),
  );
  const query = new URLSearchParams(location.search);
  element("finding").value = query.get("finding") ?? "";
  element("revision").value = query.get("revision") ?? "";
  let state;

  function render() {
    const { session, finding, contract, run, release } = state ?? {};
    const write = ["admin", "developer"].includes(session?.role);
    const approve = ["admin", "reviewer"].includes(session?.role);
    const reviewed = finding?.claim_kind === "mechanism_hypothesis" && finding.validation_status === "validated";
    const active = contract?.status === "active";
    element("compile").hidden = !(write && reviewed);
    element("source-download").hidden = !(session?.role === "admin" && reviewed);
    element("review").hidden = !(write && contract?.status === "draft");
    element("approve").hidden = !(approve && contract?.status === "review" && contract.created_by !== session.actor_id);
    element("activate").hidden = !(approve && contract?.status === "approved");
    element("subscribe").hidden = !(write && active && contract.execution);
    element("register").hidden = !(write && active);
    element("registration").hidden = !(session && active);
    element("submit").hidden = !(write && active);
    element("publish").hidden = !(approve && terminal.has(run?.status) && !run.rerun_of
      && (run.trigger !== "ci" || run.ci.required.length === 1));
    element("rerun").hidden = !(write && run?.status === "succeeded" && !run.rerun_of);
    element("run-download").hidden = !(run?.rerun_of && run.paired_result);
    element("bundle").hidden = !release?.current;
    element("group-fields").hidden = !run?.paired_result;
  }

  function listen(name, handler, event = "submit") {
    element(name).addEventListener(event, async (input) => {
      input.preventDefault();
      const current = state;
      if (!current) return status("Connect with an access token to continue.");
      if (current.pending) return;
      const button = input.submitter ?? (event === "click" ? element(name) : null);
      if (button) button.disabled = true;
      current.pending = true;
      status("Working…");
      try {
        const message = await handler(current, input);
        if (current === state) status(message);
      } catch (error) {
        if (current === state) status(error.message);
      } finally {
        if (button) button.disabled = false;
        current.pending = false;
        if (current === state) render();
      }
    });
  }

  async function loadFinding(current) {
    const findingId = id("finding");
    const revision = Number(value("revision"));
    const history = await current.api.get("/findings/" + findingId);
    const finding = history.revisions.find((record) => record.revision === revision);
    if (!finding) throw new Error("The requested finding revision is unavailable.");
    if (current !== state) return;
    current.finding = finding;
    summary("finding", finding.hypothesis, `Revision ${revision} · ${label(finding.claim_kind)}`,
      finding.reviews?.at(-1) ? `Review: ${finding.reviews.at(-1).disposition}` : "Awaiting independent review.");
    render();
    return "Finding revision opened.";
  }

  function contractPath(contract) {
    return `/v1/mechanistic-contracts/${contract.id}/versions/${contract.version}`;
  }

  function showContract(current, contract) {
    if (current !== state) return;
    current.contract = contract;
    element("contract-id").value = contract.id;
    element("contract-version").value = contract.version;
    summary("contract", `${contract.contract_slug} · Version ${contract.version} · ${contract.status}`, contract.contract_digest,
      `Loss allowance: ${contract.policy.D} ${contract.experiment.metric.units}`,
      contract.policy.paired_activation_limit ? `Paired activation limit ${contract.policy.paired_activation_limit} elements` : null,
      `${contract.decision?.minimum_eligible_groups ?? contract.experiment.dataset.sample_ids.length} planned groups`);
  }

  listen("source", loadFinding);
  listen("source-download", async ({ api, finding }) => {
    const file = await api.download(`/v1/findings/${finding.id}/revisions/${finding.revision}/capital-source`);
    if (state?.api === api) download(file, `capital-source-${finding.id}-${finding.revision}.zip`);
    return "Signed source ready.";
  }, "click");
  listen("compile", async (current) => {
    const { api, finding } = current;
    const policy = JSON.parse(value("policy"));
    if (policy.study && !policy.calibration_digest) {
      const calibration = await api.post("/v1/mechanistic-calibrations", {
        D: policy.D, F_ref: policy.F_ref, F_candidate: policy.F_candidate, study: policy.study,
      });
      if (current !== state) return;
      policy.calibration_digest = calibration.digest;
      element("policy").value = JSON.stringify(policy, null, 2);
    }
    const contract = await api.post(`/v1/findings/${finding.id}/revisions/${finding.revision}/mechanistic-contracts`, {
      contract_slug: value("slug"), reference_version_id: id("model"), policy,
    });
    showContract(current, contract);
    return "Draft compiled from the signed source.";
  });
  listen("contract", async (current) => {
    showContract(current, await current.api.get(contractPath({ id: id("contract-id"), version: Number(value("contract-version")) })));
    return "Contract version opened.";
  });
  for (const action of ["review", "approve", "activate"]) {
    listen(action, async (current) => {
      const contract = current.contract;
      showContract(current, await current.api.post(contractPath(contract) + "/" + action, { expected_digest: contract.contract_digest }));
      return "Contract state updated.";
    }, "click");
  }

  const selection = (contract) => ({
    contract_id: contract.id, contract_version: contract.version, contract_digest: contract.contract_digest,
  });
  listen("subscribe", async ({ api, contract }) => {
    const { contract_digest, ...identity } = selection(contract);
    const result = await api.post("/v1/subscriptions", {
      ...identity, expected_digest: contract_digest, family_id: contract.execution.candidate_family_id,
      trigger_types: ["registration"], reuse_fixture_for_surveillance: true,
    });
    return "Fixture subscription created. " + result.id;
  }, "click");

  async function showRegistration(current, eventId) {
    const event = await current.api.get("/v1/registration-events/" + eventId);
    if (current !== state) return;
    element("candidate").value = event.model_version_id;
    if (event.runs.length === 1) await openRun(current, event.runs[0]);
    if (event.runs.length > 1) summary("run", "Select a verification run.", ...event.runs);
    return `Registration: ${event.status}.` + (event.skipped.length
      ? " " + event.skipped.map((item) => label(item.reason)).join(", ") : "");
  }
  listen("register", async (current) => {
    const relationship = value("lineage");
    const referenceId = current.contract.execution?.reference.model_version_id;
    if (relationship && !referenceId) throw new Error("The contract has no registered reference for this lineage.");
    const receipt = await current.api.post("/v1/model-versions", {
      project_id: current.contract.source.binding.project_id, target_id: value("target"),
      ...(relationship && { parents: [{ version_id: referenceId, relationship }] }),
    });
    if (current !== state) return;
    element("event-id").value = receipt.event_id ?? receipt.status_url.split("/").at(-1);
    return showRegistration(current, id("event-id"));
  });
  listen("registration", (current) => showRegistration(current, id("event-id")));
  listen("submit", async (current, event) => {
    const request = { ...selection(current.contract), candidate_version_id: id("candidate") };
    if (event.submitter?.value === "challenge") request.compatibility_challenge = true;
    const receipt = await current.api.post("/v1/verifications", request);
    return openRun(current, receipt.run_id);
  });

  function renderArms() {
    const body = element("arms");
    const result = state?.run?.paired_result;
    const group = value("group");
    const groupEffect = result?.groups.find((item) => item.group_id === group);
    const excluded = result?.assessment?.exclusions.find((item) => item.group_id === group);
    const table = node("table", "");
    table.append(node("caption", `Retained scores (${result?.units ?? "unknown units"})`));
    const header = table.createTHead().insertRow();
    for (const heading of ["Branch", "Input", "Repeat", "Seed", ...arms.map(label)]) {
      const cell = node("th", heading);
      cell.scope = "col";
      header.append(cell);
    }
    const rows = table.createTBody();
    for (const values of groupArms(result, group)) rows.insertRow().append(...values.map((item) => node("td", item)));
    body.replaceChildren(node("p", groupEffect
      ? `Reference effect ${number(groupEffect.reference)} · Candidate effect ${number(groupEffect.candidate)} · Loss ${number(groupEffect.loss)}`
      : excluded?.reasons.map(label).join(", ") || "Group effect unavailable."), table);
  }
  element("group").addEventListener("change", renderArms);

  async function openRun(current, runId) {
    const run = await current.api.get("/v1/verifications/" + runId);
    if (current !== state) return;
    current.run = run;
    element("run-id").value = run.id;
    const result = run.paired_result;
    const coverage = result?.assessment;
    summary("run", `Verification ${label(run.status)}`, `Candidate ${run.model_version_id}`,
      `Contract version ${run.contract_version} · Plan ${run.plan_digest ?? "unavailable"}`,
      run.reason ? label(run.reason) : null, ...(run.compatibility_reasons ?? []).map(label),
      coverage ? `${coverage.eligible_groups} of ${coverage.planned_groups} eligible groups` : null,
      coverage ? `Signed mean loss ${number(coverage.mean_loss)} ${result.units}` : null);
    const groups = new Set(result?.branches[0]?.cells.map((cell) => cell.group_id));
    element("group").replaceChildren(...Array.from(groups, (group) => {
      const option = node("option", group);
      option.value = group;
      return option;
    }));
    if (result) renderArms();
    else element("arms").replaceChildren();
    return terminal.has(run.status) ? "Verification opened." : "Verification is in progress. Open the run again to refresh.";
  }
  listen("run", (current) => openRun(current, id("run-id")));
  listen("rerun", async (current) => {
    const receipt = await current.api.post(`/v1/verifications/${current.run.id}/rerun`);
    return openRun(current, receipt.run_id);
  }, "click");
  listen("run-download", async ({ api, run }) => {
    const file = await api.download(`/v1/verifications/${run.id}/receipt`);
    if (state?.api === api) download(file, `mechanistic-rerun-${run.id}.json`);
    return "Signed rerun ready.";
  }, "click");

  async function openRelease(current, decisionId) {
    const release = await current.api.get("/v1/release-decisions/" + decisionId);
    if (current !== state) return;
    current.release = release;
    const report = release.signed.report;
    element("decision-id").value = report.id;
    summary("decision", report.decision, release.current ? "Current signed decision" : "Historical decision · reliance ended",
      `Signed by key ${release.signed.signature.key_id}`, ...release.current_reasons.map(label),
      ...report.required.flatMap((component) => [
        `Contract version ${component.selection.contract_version} · ${component.decision}`,
        component.loss_interval ? `Loss interval ${component.loss_interval.map(number).join(" to ")} · Allowance ${number(component.allowance)}` : null,
        ...component.reasons.map(label),
      ]));
    const drift = node("a", "Open drift dashboard");
    drift.href = "?" + new URLSearchParams({ decision: report.id }) + "#drift";
    element("decision-summary").append(drift);
    return "Signed decision opened.";
  }
  listen("publish", async (current) => {
    const run = current.run;
    const signed = await current.api.post("/v1/release-decisions", {
      project_id: run.project_id, candidate_version_id: run.model_version_id,
      artifact_digest: run.candidate_artifact_digest, runtime_fingerprint: run.runtime_fingerprint,
      required: [{ contract_id: run.contract_id, contract_version: run.contract_version, contract_digest: run.contract_digest,
        run_id: run.id, plan_digest: run.plan_digest }],
      ...(run.trigger === "ci" && { ci_trigger_id: run.trigger_event_id }),
    });
    return openRelease(current, signed.report.id);
  }, "click");
  listen("release", (current) => openRelease(current, id("decision-id")));
  listen("bundle", async ({ api, release }) => {
    const identifier = release.signed.report.id;
    const blob = await api.download(`/v1/release-decisions/${identifier}/bundle`);
    if (state?.api === api) download(blob, `mechanistic-release-${identifier}.json`);
    return "Signed bundle ready.";
  }, "click");

  function disconnect() {
    state = undefined;
    for (const form of element("workspace").querySelectorAll("form")) form.reset();
    for (const name of ["finding", "contract", "run", "decision"]) summary(name);
    element("arms").replaceChildren();
    status("");
    render();
  }

  return {
    connect(api, session) {
      const old = state;
      if (old && old.session.tenant_id !== session.tenant_id) disconnect();
      const current = state = { ...(state ?? {}), api, session, pending: false };
      render();
      if (location.hash === "#reference" && !current.finding && value("finding") && value("revision")) {
        loadFinding(current).catch((error) => { if (current === state) status(error.message); });
      }
    },
    disconnect,
  };
}
