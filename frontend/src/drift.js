const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

function element(tag, label = "") {
  const node = document.createElement(tag);
  node.textContent = label;
  return node;
}

function signedValue(value, state) {
  if (!["measured", "historical"].includes(state) || !Number.isFinite(value)) return state === "expired" ? "Expired" : "Unavailable";
  return value > 0 ? "+" + value : String(value);
}

function heatmap(comparison, decisionId) {
  const table = element("table");
  table.append(element("caption", `Group effects and signed loss · ${comparison.units ?? "Units unavailable"}`));
  const head = table.createTHead().insertRow();
  for (const title of ["Group", "Reference", "Reference repeat", "Candidate", "Loss"]) {
    const cell = element("th", title);
    cell.scope = "col";
    head.append(cell);
  }
  const body = table.createTBody();
  for (const group of comparison.groups) {
    const row = body.insertRow();
    const label = element("th");
    label.scope = "row";
    const link = element("a", group.id);
    link.href = "?" + new URLSearchParams({ decision: decisionId, run: comparison.run_id ?? "", group: group.id }) + "#drift";
    label.append(link);
    row.append(label);
    for (const value of [group.reference, group.reference_repeat, group.candidate, group.loss]) {
      row.insertCell().textContent = signedValue(value, group.state);
    }
    if (group.state === "measured" && Number.isFinite(group.loss)) {
      row.lastElementChild.className = Math.sign(group.loss) === 1 ? "drift-loss" : group.loss < 0 ? "drift-gain" : "";
    }
  }
  return table;
}

function decisionHistory(rows) {
  const section = element("section");
  section.append(element("h2", "Decision history"));
  const list = element("ol");
  for (const row of rows) {
    const item = element("li");
    const link = element("a", `${row.decision} · ${row.published_at} · ${row.candidate_version_id}`);
    link.href = "?" + new URLSearchParams({ decision: row.decision_id }) + "#drift";
    if (row.selected) link.setAttribute("aria-current", "page");
    item.append(link);
    if (row.expired) item.append(element("span", " · Expired"));
    if (row.series_break) item.append(element("span", " · Comparison scope changed"));
    for (const comparison of row.comparisons) {
      if (!comparison.rerun_of) continue;
      const source = rows.find((entry) => entry.comparisons.some((run) => run.run_id === comparison.rerun_of));
      if (source) {
        const original = element("a", "Original decision");
        original.href = "?" + new URLSearchParams({ decision: source.decision_id }) + "#drift";
        item.append(" · ", original);
      }
    }
    list.append(item);
  }
  section.append(list);
  return section;
}

export function mountDriftDashboard() {
  const form = document.getElementById("drift-form");
  const input = document.getElementById("drift-decision");
  const status = document.getElementById("drift-status");
  const results = document.getElementById("drift-results");
  let client;
  let request = 0;

  async function openRaw(id, comparison, group, panel, generation) {
    panel.replaceChildren();
    const message = element("p", "Loading raw measurements…");
    message.setAttribute("role", "status");
    panel.append(message);
    try {
      const query = new URLSearchParams({ run_id: comparison.run_id, group_id: group.id });
      const evidence = await client.get(`/v1/release-decisions/${id}/drift/raw?${query}`);
      if (generation !== request) return;
      panel.replaceChildren(element("h3", "Raw group measurements"));
      for (const branch of evidence.branches) {
        panel.append(element("h4", branch.role.replaceAll("_", " ")));
        const table = element("table");
        for (const cell of branch.cells) {
          const rows = table.createTBody();
          if (branch.cells.length > 1) {
            const title = element("th", `${cell.input_id} · Repeat ${cell.repetition} · Seed ${cell.seed}`);
            title.colSpan = 2;
            rows.insertRow().append(title);
          }
          for (const [arm, value] of Object.entries(cell.scores)) {
            const row = rows.insertRow();
            const heading = element("th", arm.replaceAll("_", " "));
            heading.scope = "row";
            row.append(heading);
            row.insertCell().textContent = String(value);
          }
        }
        panel.append(table);
      }
    } catch {
      if (generation === request) message.textContent = "Raw group evidence is unavailable.";
    }
  }

  async function open(id, selection = new URLSearchParams()) {
    if (!client) return;
    const generation = ++request;
    results.replaceChildren();
    if (!uuid.test(id)) {
      status.textContent = "Enter a valid decision ID.";
      return;
    }
    status.textContent = "Loading drift evidence…";
    try {
      const record = await client.get(`/v1/release-decisions/${id}/drift`);
      if (request !== generation) return;
      status.textContent = record.current ? record.decision : `${record.decision} · Historical decision`;
      if (record.ci) results.append(element("p", `${record.ci.repository} · ${record.ci.head_sha}`));
      if (record.history.length) results.append(decisionHistory(record.history));
      for (const reason of record.current_reasons) results.append(element("p", reason.replaceAll("_", " ")));
      if (record.lineage.length) {
        const timeline = element("ol");
        const versions = new Map(record.lineage.map((version) => [version.id, version.target_id]));
        for (const version of record.lineage) {
          const name = [version.target_id, version.revision, version.id === record.candidate_version_id ? "Selected candidate" : ""]
            .filter(Boolean).join(" · ");
          const parents = version.parents.map((parent) => `${parent.relationship.replaceAll("_", " ")} ${versions.get(parent.version_id) ?? parent.version_id}`);
          timeline.append(element("li", [name, ...parents].join(" · ")));
        }
        results.append(element("h2", "Model lineage"), timeline);
      }
      for (const comparison of record.comparisons) {
        const scope = element("section");
        scope.append(element("h2", `Contract version ${comparison.contract_version} · ${comparison.verdict}`),
          element("p", `${comparison.eligible_groups} of ${comparison.planned_groups} eligible groups`));
        const group = comparison.run_id === selection.get("run")
          ? comparison.groups.find((item) => item.id === selection.get("group")) : undefined;
        if (group) {
          scope.append(element("p", `${group.id} · Loss ${signedValue(group.loss, group.state)}`));
          const raw = element("div");
          raw.className = "drift-raw";
          const button = element("button", "Open raw group measurements");
          button.className = "btn secondary";
          button.type = "button";
          button.addEventListener("click", () => {
            selection.set("raw", "1");
            history.replaceState(null, "", "?" + selection + "#drift");
            openRaw(record.decision_id, comparison, group, raw, generation);
          });
          scope.append(button, raw);
          if (selection.get("raw") === "1") openRaw(record.decision_id, comparison, group, raw, generation);
        }
        for (const reason of comparison.reasons) scope.append(element("p", reason.replaceAll("_", " ")));
        if (comparison.groups.length) {
          const scroll = element("div");
          scroll.className = "reference-table";
          scroll.append(heatmap(comparison, record.decision_id));
          scope.append(scroll);
        }
        results.append(scope);
      }
    } catch (error) {
      if (request === generation) status.textContent = error.message;
    }
  }

  function restore() {
    if (location.hash !== "#drift") return;
    const selection = new URLSearchParams(location.search);
    input.value = selection.get("decision") ?? "";
    if (input.value) open(input.value, selection);
  }
  window.addEventListener("hashchange", restore);
  window.addEventListener("popstate", restore);
  results.addEventListener("click", (event) => {
    const link = event.target.closest("a");
    if (!link || link.hash !== "#drift" || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (link.href !== location.href) history.pushState(null, "", link.href);
    restore();
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!client) {
      status.textContent = "Connect with an access token to continue.";
      return;
    }
    const id = input.value.trim();
    if (uuid.test(id)) history.replaceState(null, "", "?" + new URLSearchParams({ decision: id }) + "#drift");
    open(id);
  });
  return {
    connect(api) { client = api; restore(); },
    disconnect() { client = null; request++; results.replaceChildren(); status.textContent = ""; },
  };
}
