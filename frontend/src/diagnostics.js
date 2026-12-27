const $ = (id) => document.getElementById(id);
const versionPath = (spec) => `/benchmarks/${spec.id}/versions/${spec.version}`;
const fraction = (count, total) => total ? `${count}/${total}` : "Unavailable (0/0)";

export function pilotSummary(report) {
  return [
    `${report.investigations.length} investigations · ${report.inconclusive} closed as inconclusive`,
    `Complete traces ${fraction(report.complete_traces, report.attempted_runs)}`,
    `Reproduced findings ${fraction(report.reproduced, report.reviewed)} · ${report.unavailable} unavailable`,
  ];
}

function renderReport(report) {
  const panel = $("pilot-results");
  panel.replaceChildren();
  function add(parent, tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }
  for (const line of pilotSummary(report)) add(panel, "p", line);
  for (const item of report.investigations) {
    const article = add(panel, "article", "");
    article.className = "comparison-pair";
    add(article, "h3", item.question);
    add(article, "p", item.investigation_id);
    const time = item.first_comparison_seconds;
    add(article, "p", `First comparison ${time == null ? "not viewed" : time.toFixed(1) + " s"} · Complete traces ${fraction(item.complete_traces, item.attempted_runs)}`);
    const cost = item.cost;
    add(article, "p", `Known cost ${cost.known_subtotal ?? "unavailable"} · Coverage ${fraction(cost.covered, cost.components)} · Missing ${cost.missing_model} model and ${cost.missing_worker} worker charges`);
    if (item.inconclusive) add(article, "p", "Inconclusive · " + item.inconclusive.limitation);
    for (const finding of item.findings) {
      const link = add(article, "a", `Finding ${finding.id} · v${finding.revision} · ${finding.outcome}`);
      link.href = "?" + new URLSearchParams({ finding: finding.id, revision: finding.revision }) + "#investigations";
      article.append(document.createElement("br"));
    }
  }
}

export async function fixtureDigest(cases) {
  // Match the registry's sorted, ASCII-escaped Python JSON representation.
  const canonical = JSON.stringify(cases, (_, value) =>
    value && typeof value === "object" && !Array.isArray(value)
      ? Object.fromEntries(Object.keys(value).sort().map((key) => [key, value[key]])) : value
  ).replace(/[\x7f-\uffff]/g, (ch) => "\\u" + ch.charCodeAt(0).toString(16).padStart(4, "0"));
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical));
  return "sha256:" + Array.from(new Uint8Array(bytes), (n) => n.toString(16).padStart(2, "0")).join("");
}

export function mountDiagnostics({ showError, openRun, refreshTargets, currentRun }) {
  let api, actor, record, writable, observer, catalog = [];
  const selected = () => catalog.find((item) => versionPath(item) === $("benchmark-version").value);
  function controls() {
    const spec = selected();
    $("benchmark-run").disabled = !spec || !record || !writable || Boolean(spec.unavailable_reason)
      || !spec.supported_models.includes(record.target.model_id);
    $("benchmark-spec").disabled = !spec;
    $("benchmark-scope").textContent = spec
      ? [spec.access_mode, spec.supported_models.join(", "), spec.required_signals.join(", "),
        spec.unavailable_reason, ...spec.limitations].filter(Boolean).join(" · ")
      : "No registered versions. Register a paired exact-match fixture to begin.";
    $("pilot-close").hidden = !record?.pilot_cohort || record.creator_id !== actor || Boolean(record.closure);
  }
  function action(id, callback) {
    const node = $(id);
    node.addEventListener(node.tagName === "FORM" ? "submit" : "click", async (event) => {
      event.preventDefault();
      const client = api;
      const button = event.submitter ?? node;
      if (!client || button.disabled) return;
      button.disabled = true;
      try { await callback(client); }
      catch (error) { if (api === client) showError(error); }
      finally { button.disabled = false; controls(); }
    });
  }
  function detail(data) {
    $("benchmark-detail").textContent = JSON.stringify(data, null, 2);
  }
  async function refresh(client, prefer = $("benchmark-version").value) {
    const [items, methods] = await Promise.all([client.get("/benchmarks"), client.get("/benchmarks/methods")]);
    if (client !== api) return;
    $("method-catalog").replaceChildren(...methods.map((method) => {
      const row = document.createElement("li");
      const versions = method.supported_versions.map((v) => "v" + v).join(", ");
      row.textContent = [method.id, method.name, method.status, versions, method.requirement].filter(Boolean).join(" · ");
      return row;
    }));
    catalog = items;
    const select = $("benchmark-version");
    select.replaceChildren(...items.map((item) =>
      new Option(`${item.id} v${item.version} · ${item.name} · ${item.status}`, versionPath(item))));
    if (items.some((item) => versionPath(item) === prefer)) select.value = prefer;
    controls();
  }
  $("benchmark-version").addEventListener("change", () => {
    $("benchmark-detail").replaceChildren();
    controls();
  });
  action("catalog-refresh", (client) => refresh(client));
  $("diagnostics").addEventListener("toggle", () => {
    if ($("diagnostics").open && api) refresh(api).catch(showError);
  });
  action("reference-checks", async (client) => {
    const { results } = await client.get("/benchmarks/reference-checks");
    if (client !== api) return;
    const heading = document.createElement("p");
    heading.textContent = `${results.filter((item) => item.reference_check === "pass").length}/${results.length} reference checks passed`;
    $("reference-results").replaceChildren(heading, ...results.map((item) => {
      const row = document.createElement("details");
      const title = document.createElement("summary");
      title.textContent = `${item.id} · ${item.name} · Evaluator ${item.reference_check} · Synthetic outcome ${item.model_outcome}`;
      const report = document.createElement("pre");
      report.textContent = JSON.stringify(item, null, 2);
      row.append(title, report);
      return row;
    }));
  });
  action("benchmark-spec", async (client) => {
    const spec = selected();
    const data = await client.get(versionPath(spec));
    if (api === client && spec === selected()) detail(data);
  });
  action("benchmark-template", async (client) => {
    const run = currentRun();
    if (!run || run.operation !== "behavioral" || run.plan_redaction_reason) {
      throw new Error("Open a behavioral comparison with accessible prompts first.");
    }
    const { plan, target } = run;
    const cases = plan.inputs.map((item) => ({
      id: item.id, arms: { baseline: item.baseline_prompt, changed: item.changed_prompt },
      expected_output: item.expected_output,
    }));
    const spec = {
      id: "BE2", version: 1 + Math.max(0, ...catalog.filter((s) => s.id === "BE2").map((s) => s.version)),
      name: record.question.slice(0, 128), fixture_digest: await fixtureDigest(cases), cases,
      supported_models: [target.model_id], access_mode: target.access_mode,
      required_signals: [...new Set(["text", ...(plan.requested_signals ?? [])])],
      adapter_version: plan.adapter_version ?? "", scorer_version: "exact-match-v1",
      arms: ["baseline", "changed"], controls: ["Matched seeds and a common expected answer."],
      limitations: ["Exact match covers the registered prompts and labels only."],
      resource_limit: plan.resource_limit, seeds: plan.seeds, metric: plan.metric,
      acceptance_rule: { minimum_changed_accuracy: 1 }, absolute_tolerance: 0,
    };
    if (api === client && run === currentRun()) $("benchmark-json").value = JSON.stringify(spec, null, 2);
  });
  action("benchmark-digest", async (client) => {
    const spec = JSON.parse($("benchmark-json").value);
    if (!Array.isArray(spec.cases)) throw new Error("Provide an array of benchmark cases.");
    spec.fixture_digest = await fixtureDigest(spec.cases);
    if (client === api) $("benchmark-json").value = JSON.stringify(spec, null, 2);
  });
  action("benchmark-draft", async (client) => {
    const spec = await client.post("/benchmarks", JSON.parse($("benchmark-json").value));
    if (api !== client) return;
    detail(spec);
    await refresh(client, versionPath(spec));
  });
  action("benchmark-run", async (client) => {
    const scope = record;
    const run = await client.post(versionPath(selected()) + "/runs", { investigation_id: scope.id });
    if (client === api && record === scope) await openRun(client, scope.id, run.run_id);
  });
  action("benchmark-promote", async (client) => {
    if (!selected()) throw new Error("Select a registered benchmark first.");
    const spec = await client.post(versionPath(selected()) + "/promote", {
      reference_run_id: $("benchmark-reference-run").value.trim(), reproduction_run_id: $("independent-run").value.trim(),
    });
    if (client !== api) return;
    detail(spec);
    await refresh(client, versionPath(spec));
  });
  action("signal-check", async (client) => {
    const result = await client.post("/forensics/targets/gray-box/signal-checks", {
      signal: "response_metadata", prompt: $("signal-prompt").value, seed: Number($("signal-seed").value),
    });
    if (client !== api) return;
    detail(result);
    await refreshTargets(client);
  });
  action("pilot-report", async (client) => {
    const report = await client.get("/pilot/" + encodeURIComponent($("report-cohort").value));
    if (client === api) renderReport(report);
  });
  action("pilot-close", async (client) => {
    const scope = record;
    scope.closure = await client.post(`/investigations/${scope.id}/pilot`, { limitation: $("pilot-reason").value });
    if (client === api && scope === record) {
      $("pilot-panel").open = true;
      $("report-cohort").value = scope.pilot_cohort;
      $("pilot-report").requestSubmit();
    }
  });
  function context(next) {
    observer?.disconnect();
    record = next;
    $("pilot-close").reset();
    if (record?.pilot_cohort) $("report-cohort").value = record.pilot_cohort;
    controls();
  }
  return {
    context,
    observe(run) {
      observer?.disconnect();
      const scope = record;
      if (!scope?.pilot_cohort || scope.first_view || scope.creator_id !== actor || run.status !== "succeeded" || !run.scored_pairs) return;
      const client = api;
      const watch = new IntersectionObserver((entries) => {
        if (scope !== record || watch !== observer || !entries.some((e) => e.isIntersecting)) return;
        watch.disconnect();
        client.post(`/investigations/${scope.id}/pilot`, { run_id: run.run_id })
          .then((view) => { scope.first_view = view; })
          .catch((error) => { if (client === api) showError(error); });
      });
      observer = watch;
      for (const pair of $("comparison-evidence").querySelectorAll("[data-scored]")) watch.observe(pair);
    },
    connect(client, role, actorId) {
      api = client;
      actor = actorId;
      writable = role === "admin" || role === "developer";
      $("diagnostics").hidden = $("pilot-panel").hidden = false;
      $("benchmark-register").hidden = !writable;
      $("benchmark-review").hidden = role !== "admin" && role !== "reviewer";
      controls();
    },
    disconnect() {
      api = actor = null;
      catalog = [];
      context(null);
      for (const id of ["diagnostics", "pilot-panel"]) {
        $(id).hidden = true;
        $(id).open = false;
        for (const form of $(id).querySelectorAll("form")) form.reset();
      }
      for (const id of ["benchmark-version", "benchmark-detail", "pilot-results", "method-catalog", "reference-results"]) $(id).replaceChildren();
    },
  };
}
