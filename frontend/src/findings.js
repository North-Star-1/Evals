import { evidenceLabel } from "./explorer.js";

const $ = (id) => document.getElementById(id);
const findingUrl = (id) => `/findings/${id}`;
const revisionUrl = (finding) => `${findingUrl(finding.id)}/revisions/${finding.revision}`;
const terminal = (run) => run && run.status !== "queued" && run.status !== "running";

function node(tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  return element;
}

function button(text, onClick) {
  const control = node("button", text);
  control.type = "button";
  control.className = "secondary";
  control.addEventListener("click", onClick);
  return control;
}

function retainedPairs(run) {
  if (!terminal(run)) return [];
  if (run.diagnostic) return run.diagnostic.cells.filter((cell) => cell.availability === "available" && cell.status === "completed")
    .map((cell) => [{ cell_id: cell.cell_id, artifact_digest: cell.artifact_digest, input_id: cell.input_id,
      repetition: cell.repetition, seed: cell.seed, label: `${cell.component} · Layer ${cell.layer} · Token ${cell.token_index}` }]);
  const manifests = new Map((run.artifacts ?? []).map((artifact) => [artifact.id, artifact]));
  const groups = new Map();
  for (const arm of run.observations) {
    const artifact = manifests.get(arm.artifact_id);
    if (artifact?.availability !== "available") continue;
    const key = JSON.stringify([arm.input_id, arm.repetition, arm.seed]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push({
      input_id: arm.input_id, repetition: arm.repetition, seed: arm.seed,
      condition: arm.condition, artifact_digest: artifact.digest,
    });
  }
  const changed = run.operation === "intervention" ? "intervention" : "changed";
  return [...groups.values()].filter((arms) =>
    arms.some((arm) => arm.condition === "baseline") && arms.some((arm) => arm.condition === changed));
}

export function selectRevision(history, number) {
  if (number == null) return history.at(-1);
  const exact = history.find((item) => item.revision === number);
  if (!exact) throw new Error("The requested finding revision is unavailable.");
  return exact;
}

export function mountFindings(notice, showRun, openContract) {
  let api, role, tenant, investigation, run, records = [], revisions = [], selected, editing, pairs = [];
  let generation = 0, projects = null;
  const canWrite = () => role === "developer" || role === "admin";
  const canReview = () => role === "reviewer" || role === "admin";
  const status = (text) => { $("finding-status").textContent = text; };

  function updateDraftButton() {
    pairs = retainedPairs(run);
    $("new-finding").disabled = !canWrite() || !pairs.length;
  }

  function reset() {
    ++generation;
    investigation = run = selected = editing = null;
    records = revisions = pairs = [];
    $("finding-workspace").hidden = true;
    $("finding-record").hidden = true;
    $("finding-form").hidden = true;
    $("finding-review").reset();
    $("finding-evidence").replaceChildren();
    $("finding-contract-status").textContent = "";
    status("");
  }

  async function refresh(preferredId, revisionNumber) {
    const client = api;
    const scope = investigation;
    if (!client || !scope) return;
    const items = await client.get(`/investigations/${scope.id}/findings`);
    if (client !== api || scope.id !== investigation?.id) return;
    records = items;
    $("finding-list").replaceChildren(new Option(records.length ? "Select a finding" : "No findings recorded", ""));
    for (const item of records) $("finding-list").add(new Option(item.hypothesis, item.id));
    if (preferredId && records.some((item) => item.id === preferredId)) {
      $("finding-list").value = preferredId;
      await openFinding(preferredId, revisionNumber);
    }
  }

  async function openFinding(id, revisionNumber) {
    const request = ++generation;
    const client = api;
    const history = await client.get(findingUrl(id));
    if (client !== api || generation !== request) return;
    revisions = history.revisions;
    $("finding-revision").replaceChildren(...revisions.map((item) => new Option(`Revision ${item.revision}`, item.revision)));
    $("finding-revision").disabled = !revisions.length;
    selected = selectRevision(revisions, revisionNumber);
    if (selected) {
      $("finding-revision").value = selected.revision;
      await renderRevision();
    }
  }

  async function renderRevision() {
    const request = ++generation;
    const client = api;
    const finding = selected;
    const linked = Boolean(finding.investigation_id);
    $("finding-form").hidden = true;
    $("finding-record").hidden = false;
    $("revise-finding").hidden = !linked || !(canWrite() || canReview());
    $("finding-review").hidden = !linked || !canReview();
    $("finding-review").reset();
    $("finding-regression").hidden = !linked || !canWrite() || finding.validation_status !== "validated";
    $("finding-regression").open = false;
    $("finding-contract-status").textContent = "";
    const share = new URL(location.href);
    share.search = new URLSearchParams({ finding: finding.id, revision: String(finding.revision) });
    share.hash = "investigations";
    $("share-finding").href = share.href;
    $("open-reference-finding").href = share.pathname + share.search + "#reference";
    $("open-reference-finding").hidden = finding.claim_kind !== "mechanism_hypothesis";
    const panel = $("finding-evidence");
    panel.replaceChildren(node("h3", finding.hypothesis),
      node("p", `Revision ${finding.revision} · Author ${finding.author_id} · Target ${finding.target_version}`),
      node("p", finding.claim_kind === "mechanism_hypothesis" ? "Mechanism hypothesis" : "Observation"),
      node("p", `Interpretation: ${finding.interpretation ?? finding.validation_status} · ${finding.severity} severity`),
      node("p", finding.confidence_rationale ?? "No confidence rationale was recorded."));
    for (const limitation of finding.limitations) panel.append(node("p", limitation));
    for (const review of finding.reviews ?? []) {
      panel.append(node("p", `${review.disposition} · Reviewer ${review.reviewer_id} · ${new Date(review.created_at).toLocaleString()} · ${review.rationale}`));
    }
    const evidence = await client.get(finding.evidence_url);
    if (client !== api || generation !== request) return;
    for (const artifact of evidence.legacy_evidence ?? []) {
      const article = node("article", "");
      article.className = "comparison-pair";
      article.append(node("h4", artifact.ref), node("p", artifact.availability),
        node("p", artifact.missing_reason));
      panel.append(article);
    }
    for (const claim of evidence.claims) {
      const article = node("article", "");
      article.className = "comparison-pair";
      article.append(node("h4", claim.statement), node("p", `Plan revision ${claim.plan_version} · Run ${claim.run_id}`));
      article.append(node("p", evidenceLabel(claim.evidence_assessment)));
      if (claim.evidence_assessment?.verification_level) {
        article.append(node("p", evidenceLabel({ level: claim.evidence_assessment.verification_level })));
      }
      for (const reason of claim.evidence_assessment?.reasons ?? []) article.append(node("p", reason));
      const scope = claim.intervention;
      if (scope) {
        const control = scope.control_passed == null ? "unavailable" : scope.control_passed ? "passed" : "failed";
        const alignment = scope.token_alignment;
        const donor = alignment.donor_token_index == null ? "" : ` · Donor token ${alignment.donor_token_index}`;
        article.append(
          node("p", `Scope · ${scope.model_id} at ${scope.revision} · ${scope.input_set_version} · ${scope.input_id} · Seed ${scope.seed}`),
          node("p", `${scope.kind} · Layer ${scope.layer} · Recipient token ${alignment.recipient_token_index}${donor} · ${scope.device ?? "Unknown device"} · Target ${JSON.stringify(scope.target_token)}`),
          node("p", `Intervention − baseline: ${scope.effect ?? "unavailable"} · Sham − baseline: ${scope.sham_effect ?? "unavailable"} · Control ${control} (tolerance ${scope.absolute_tolerance})`),
        );
      }
      const columns = node("div", "");
      columns.className = "comparison-columns";
      for (const arm of claim.measurements) {
        const cell = node("div", "");
        const diagnostic = arm.diagnostic_cell;
        cell.append(node("h4", diagnostic ? `${diagnostic.component} · Layer ${diagnostic.layer} · Token ${diagnostic.token_index}` : arm.condition ?? "Diagnostic evidence"),
          node("p", `${diagnostic ? diagnostic.input_id : `Score ${arm.score ?? "unavailable"}`} · ${arm.availability}`), node("p", arm.artifact_digest));
        if (diagnostic?.scores) cell.append(node("pre", JSON.stringify(diagnostic.scores, null, 2)));
        if (arm.output) cell.append(node("pre", arm.output.text ?? JSON.stringify(arm.output, null, 2)));
        if (arm.missing_reason) cell.append(node("p", arm.missing_reason));
        columns.append(cell);
      }
      article.append(columns);
      const actions = node("div", "");
      actions.className = "actions";
      if (claim.run_url) {
        actions.append(button("Open cited run", () => showRun(finding.investigation_id, claim.run_id).catch(fail)));
      }
      if (claim.discovery?.run_url) actions.append(button("Open discovery cell source", () => showRun(finding.investigation_id, claim.discovery.run_id).catch(fail)));
      if (claim.run_url && (canWrite() || canReview())) {
        actions.append(button("Rerun cited plan", (event) => perform(event.currentTarget, async () => {
          const run = await client.post(revisionUrl(finding) + "/reruns", { run_id: claim.run_id });
          await showRun(run.investigation_id, run.run_id);
        })));
      }
      article.append(actions);
      panel.append(article);
    }
  }

  function fail(error) { notice(error.message, true); }

  async function perform(control, action) {
    if (control) control.disabled = true;
    try { await action(); }
    catch (error) { fail(error); }
    finally { if (control) control.disabled = false; }
  }

  function startDraft(from) {
    editing = from;
    $("finding-form").reset();
    $("finding-kind").value = from?.claim_kind ?? "observation";
    $("finding-kind").disabled = from ? from.access_mode !== "white_box"
      : run.operation !== "intervention" && run.plan.mode !== "validation";
    $("finding-form-title").textContent = from ? "Append finding revision" : "Draft finding";
    $("finding-pair-field").hidden = Boolean(from);
    $("finding-claim-field").hidden = Boolean(from);
    $("finding-claim").required = !from;
    $("finding-pair").replaceChildren(...pairs.map((arms, index) =>
      new Option(arms[0].label ?? `${arms[0].input_id} · Repetition ${arms[0].repetition} · Seed ${arms[0].seed}`, index)));
    if (from) {
      $("finding-hypothesis").value = from.hypothesis;
      $("finding-interpretation").value = from.interpretation;
      $("finding-severity").value = from.severity;
      $("finding-confidence").value = from.confidence_rationale;
      $("finding-limitations").value = from.limitations.join("\n");
    }
    $("finding-form").hidden = false;
    $("finding-hypothesis").focus();
  }

  $("new-finding").addEventListener("click", () => startDraft(null));
  $("revise-finding").addEventListener("click", () => startDraft(selected));
  $("cancel-finding").addEventListener("click", () => { $("finding-form").hidden = true; });
  $("finding-list").addEventListener("change", () => {
    const id = $("finding-list").value;
    if (id) openFinding(id).catch(fail);
    else {
      ++generation;
      selected = null;
      $("finding-record").hidden = true;
      $("finding-form").hidden = true;
      $("finding-revision").replaceChildren();
      $("finding-revision").disabled = true;
    }
  });
  $("finding-revision").addEventListener("change", () => {
    selected = revisions.find((item) => item.revision === Number($("finding-revision").value));
    if (selected) renderRevision().catch(fail);
  });
  $("finding-form").addEventListener("submit", (event) => {
    event.preventDefault();
    perform(event.submitter, async () => {
      const id = editing?.id ?? crypto.randomUUID();
      const revision = editing ? revisions.at(-1).revision + 1 : 1;
      const project = editing?.project_id ?? investigation.project_id;
      const measurements = pairs[Number($("finding-pair").value)];
      const claims = editing?.claims ?? [{
        id: crypto.randomUUID(), statement: $("finding-claim").value,
        run_id: run.run_id, plan_version: run.plan_version,
        ...(run.diagnostic ? { diagnostic_cells: measurements.map(({ cell_id, artifact_digest }) => ({ cell_id, artifact_digest })) }
          : { observations: measurements }),
      }];
      await api.post("/findings", {
        id, revision, tenant_id: tenant, investigation_id: investigation.id,
        ...(project ? { project_id: project } : {}),
        scope: editing?.scope ?? "investigation", claim_kind: $("finding-kind").value,
        access_mode: editing?.access_mode ?? run.target.access_mode,
        target_version: (editing?.target_version ?? run.target.requested_revision) || "unknown",
        created_at: new Date().toISOString(), validation_status: "draft", evidence_refs: [], claims,
        hypothesis: $("finding-hypothesis").value, interpretation: $("finding-interpretation").value,
        severity: $("finding-severity").value, confidence_rationale: $("finding-confidence").value,
        limitations: $("finding-limitations").value.split("\n").map((line) => line.trim()).filter(Boolean),
      });
      await refresh(id, revision);
      status("Finding revision saved.");
    });
  });
  $("finding-review").addEventListener("submit", (event) => {
    event.preventDefault();
    perform(event.submitter, async () => {
      const finding = selected;
      await api.post(revisionUrl(finding) + "/reviews", {
        disposition: $("finding-disposition").value, rationale: $("finding-review-rationale").value,
      });
      await openFinding(finding.id, finding.revision);
      status("Review recorded.");
    });
  });
  $("finding-regression").addEventListener("toggle", async (event) => {
    if (!event.target.open || !selected) return;
    try {
      const finding = selected;
      const client = api;
      const availableProjects = projects ?? await client.get("/projects");
      if (client !== api || finding !== selected) return;
      projects = availableProjects;
      const select = $("finding-contract-project");
      select.replaceChildren(new Option("Select a project", ""));
      for (const project of projects) {
        if (!finding.project_id || project.id === finding.project_id) select.add(new Option(project.name, project.id));
      }
      select.value = finding.project_id ?? "";
    } catch (error) { fail(error); }
  });
  $("finding-contract-form").addEventListener("submit", (event) => {
    event.preventDefault();
    perform(event.submitter, async () => {
      const draft = await api.post(findingUrl(selected.id) + "/contracts", {
        project_id: $("finding-contract-project").value, finding_revision: selected.revision,
        format: "json", spec: JSON.parse($("finding-contract-spec").value),
      });
      const link = node("a", "Open Risk Contracts");
      link.href = "#contracts";
      link.addEventListener("click", (event) => {
        event.preventDefault();
        openContract(draft).catch(fail);
      });
      $("finding-contract-status").replaceChildren(`Draft ${draft.contract_slug} created. `, link);
    });
  });

  return {
    reset,
    connect(client, accessRole, tenantId) { api = client; role = accessRole; tenant = tenantId; projects = null; },
    disconnect() {
      api = role = tenant = projects = null;
      reset();
    },
    async loadShared() {
      const link = new URLSearchParams(location.search);
      const id = link.get("finding");
      if (!id) return;
      const client = api;
      const history = await client.get(findingUrl(id));
      if (client !== api) return;
      const revision = link.has("revision") ? Number(link.get("revision")) : null;
      const finding = selectRevision(history.revisions, revision);
      if (!finding) return;
      if (finding.investigation_id && finding.claims.length) {
        try {
          await showRun(finding.investigation_id, finding.claims[0].run_id);
          if (client === api) await refresh(id, finding.revision);
          return;
        } catch (error) {
          if (error.status !== 404) throw error;
        }
      }
      if (client !== api) return;
      reset();
      if (finding.investigation_id) {
        investigation = { id: finding.investigation_id, project_id: finding.project_id };
      }
      $("finding-workspace").hidden = false;
      $("finding-list").replaceChildren(new Option(finding.hypothesis, finding.id));
      $("finding-list").value = finding.id;
      updateDraftButton();
      await openFinding(id, finding.revision);
    },
    async setContext(scope, currentRun) {
      const changed = investigation?.id !== scope.id;
      if (changed) reset();
      investigation = scope;
      run = currentRun;
      $("finding-workspace").hidden = false;
      updateDraftButton();
      if (changed) await refresh();
    },
  };
}
