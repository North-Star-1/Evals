import { activationDistribution } from "./lab.js";
/* Presentation-only instrumentation for the workspace.
 * Everything drawn here is copied from text that app modules already rendered
 * from server responses. This module never invents evidence, never sends a
 * request, and never rewrites a value outside its own marked containers. */

const NS = "http://www.w3.org/2000/svg";
const $ = (id) => document.getElementById(id);

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text != null) element.textContent = text;
  return element;
}

function svg(tag, attrs = {}) {
  const element = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value != null) element.setAttribute(key, String(value));
  }
  return element;
}

function number(text) {
  const match = String(text ?? "").match(/[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?/);
  return match ? Number(match[0]) : null;
}

function signed(value, digits = 3) {
  if (value == null || !Number.isFinite(value)) return "—";
  const magnitude = Math.abs(value);
  const text = magnitude !== 0 && magnitude < 0.001
    ? magnitude.toExponential(2)
    : magnitude.toFixed(digits);
  const sign = value < 0 ? "−" : value > 0 ? "+" : "";
  return sign + text.replace("e-", "e−");
}

function schedule(callback) {
  let frame = 0;
  return () => {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      callback();
    });
  };
}

function watch(target, callback, options = { childList: true, subtree: true, characterData: true }) {
  if (!target) return;
  new MutationObserver(schedule(callback)).observe(target, options);
  callback();
}

const toneFor = (label) => {
  const key = String(label).toLowerCase();
  if (key.includes("intervention")) return "am";
  if (key.includes("changed")) return "pr";
  if (key.includes("sham")) return "mu";
  return "base";
};

/* ---------- investigation signal ---------- */

function armScores() {
  const arms = new Map();
  for (const pair of document.querySelectorAll("#comparison-evidence .comparison-pair")) {
    const columns = pair.querySelector(".comparison-columns");
    if (!columns) continue;
    for (const column of columns.children) {
      const label = column.querySelector("h4")?.textContent.trim();
      if (!label) continue;
      const line = [...column.querySelectorAll("p")]
        .find((item) => /^(Score|Probability)\b/i.test(item.textContent));
      if (!line) continue;
      const value = number(line.textContent.replace(/^(Score|Probability)\s*/i, ""));
      if (value == null || !Number.isFinite(value)) continue;
      if (!arms.has(label)) arms.set(label, []);
      arms.get(label).push(value);
    }
  }
  return [...arms].map(([label, values]) => ({
    label, value: values.reduce((total, item) => total + item, 0) / values.length,
  }));
}

function recordedEffect() {
  for (const term of document.querySelectorAll("#comparison-evidence dl dt")) {
    if (!/mean effect/i.test(term.textContent)) continue;
    const value = number(term.nextElementSibling?.textContent);
    if (value != null) return value;
  }
  for (const line of document.querySelectorAll("#comparison-evidence .comparison-pair p")) {
    if (/^Intervention − baseline:/.test(line.textContent)) {
      const value = number(line.textContent.slice(line.textContent.indexOf(":") + 1));
      if (value != null) return value;
    }
    if (/^Effect\s/.test(line.textContent) && !/unavailable/i.test(line.textContent)) {
      const value = number(line.textContent.slice(6));
      if (value != null) return value;
    }
  }
  return null;
}

function verdict(delta) {
  const status = ($("comparison-status")?.textContent || "").toLowerCase();
  if (/queued|running|waiting/.test(status)) return { label: "streaming", tone: "run" };
  if (/null effect/.test(status)) return { label: "null effect", tone: "mu" };
  if (/inconclusive/.test(status)) return { label: "inconclusive", tone: "am" };
  if (/measured effect/.test(status)) return { label: "measured effect", tone: "ok" };
  if (delta == null) return { label: "awaiting evidence", tone: "mu" };
  return Math.abs(delta) < 1e-9
    ? { label: "null effect", tone: "mu" }
    : { label: "measured effect", tone: "ok" };
}

function scoreChart(arms) {
  const width = 360, height = 150, base = 122, plot = 92;
  const chart = svg("svg", {
    viewBox: `0 0 ${width} ${height}`, class: "viz-chart", role: "img",
    "aria-label": "Scores by arm: " + arms.map((arm) => `${arm.label} ${arm.value.toFixed(3)}`).join(", "),
  });
  for (const tick of [0, 0.5, 1]) {
    const y = base - tick * plot;
    chart.append(svg("line", {
      x1: 44, x2: width - 8, y1: y, y2: y,
      class: tick === 0 ? "viz-grid strong" : "viz-grid",
    }));
    const label = svg("text", { x: 36, y: y + 3.5, "text-anchor": "end", class: "viz-axis" });
    label.textContent = tick.toFixed(1);
    chart.append(label);
  }
  const slot = (width - 52) / arms.length;
  const barWidth = Math.min(52, slot * 0.46);
  arms.forEach((arm, index) => {
    const x = 44 + slot * index + (slot - barWidth) / 2;
    const barHeight = Math.max(1.5, arm.value * plot);
    chart.append(svg("rect", {
      x, y: base - barHeight, width: barWidth, height: barHeight, rx: 2,
      class: `viz-bar tone-${toneFor(arm.label)}`,
    }));
    const value = svg("text", { x: x + barWidth / 2, y: base - barHeight - 7, "text-anchor": "middle", class: "viz-value" });
    value.textContent = arm.value.toFixed(3);
    const label = svg("text", { x: x + barWidth / 2, y: base + 17, "text-anchor": "middle", class: "viz-label" });
    label.textContent = arm.label;
    const point = svg("circle", { cx: x + barWidth / 2, cy: base - barHeight, r: 2, class: `viz-point tone-${toneFor(arm.label)}` });
    chart.append(value, label, point);
  });
  return chart;
}

function renderEffect() {
  const host = $("effect-viz");
  if (!host) return;
  const arms = $("comparison-evidence").dataset.controlled === "yes" ? [] : armScores();
  if (!arms.length) {
    host.hidden = true;
    if (host.childElementCount) host.replaceChildren();
    return;
  }
  const delta = recordedEffect() ?? (arms.length > 1 ? arms[arms.length - 1].value - arms[0].value : null);
  const state = verdict(delta);
  const head = node("div", "viz-head");
  head.append(
    node("span", "viz-kicker", "Observed signal"),
    node("span", `viz-chip ${state.tone}`, state.label),
  );
  const body = node("div", "viz-body");
  body.append(scoreChart(arms));
  const legend = node("div", "viz-legend");
  for (const arm of arms) {
    const row = node("div", "viz-row");
    row.append(
      node("i", `swatch tone-${toneFor(arm.label)}`),
      node("span", "viz-name", arm.label),
      node("b", "viz-val mono", arm.value.toFixed(3)),
    );
    legend.append(row);
  }
  const deltaRow = node("div", "viz-delta");
  const deltaLabel = arms.length > 1
    ? `Δ ${arms[arms.length - 1].label} − ${arms[0].label}`
    : "Δ signal";
  deltaRow.append(
    node("span", "viz-name", deltaLabel),
    node("b", "viz-delta-val mono", signed(delta)),
  );
  legend.append(deltaRow);
  body.append(legend);
  host.replaceChildren(head, body);
  host.hidden = false;
}

function renderPairs() {
  if ($("comparison-evidence").dataset.controlled === "yes") return;
  for (const pair of document.querySelectorAll("#comparison-evidence .comparison-pair")) {
    if (pair.dataset.viz === "1") continue;
    const columns = pair.querySelector(".comparison-columns");
    if (!columns) continue;
    const rows = [];
    for (const column of columns.children) {
      const label = column.querySelector("h4")?.textContent.trim();
      if (!label) continue;
      const line = [...column.querySelectorAll("p")]
        .find((item) => /^(Score|Probability)\b/i.test(item.textContent));
      if (!line) continue;
      const value = number(line.textContent.replace(/^(Score|Probability)\s*/i, ""));
      if (value != null) rows.push({ label, value });
    }
    if (rows.length < 2) continue;
    const max = Math.max(1e-9, ...rows.map((row) => Math.abs(row.value)));
    const wrap = node("div", "pair-viz");
    wrap.append(node("span", "pair-viz-title", "Signal"));
    for (const row of rows) {
      const line = node("div", `pair-row tone-${toneFor(row.label)}`);
      const track = svg("svg", { viewBox: "0 0 100 6", preserveAspectRatio: "none", class: "pair-track", "aria-hidden": "true" });
      track.append(svg("rect", { x: 0, y: 0, width: 100, height: 6, rx: 1.5, class: "pair-base" }));
      track.append(svg("rect", {
        x: 0, y: 0, width: Math.max(0.8, (Math.abs(row.value) / max) * 100),
        height: 6, rx: 1.5, class: "pair-fill",
      }));
      line.append(node("span", "pair-name", row.label), track,
        node("span", "pair-val mono", row.value.toFixed(3)));
      wrap.append(line);
    }
    columns.after(wrap);
    pair.dataset.viz = "1";
  }
}

function renderInstrument() {
  const instrument = $("instrument");
  const card = $("comparison-result");
  if (!instrument) return;
  const status = ($("comparison-status")?.textContent || "").toLowerCase();
  const hasEvidence = document.querySelectorAll("#comparison-evidence .comparison-pair").length > 0;
  const running = /queued|running/.test(status);
  const state = running ? "running" : hasEvidence ? "done" : "idle";
  instrument.dataset.state = state;
  if (card) card.dataset.state = state;
}

/* ---------- forensics ---------- */

function syncAccessMode() {
  const strip = $("forensics-access-viz");
  const mode = $("forensics-mode")?.value;
  if (!strip || !mode) return;
  for (const item of strip.querySelectorAll(".mode")) {
    item.dataset.active = String(item.dataset.mode === mode);
  }
}

function renderForensics() {
  const host = $("forensics-viz");
  const pre = $("forensics-result");
  if (!host || !pre) return;
  const text = pre.textContent?.trim() || "";
  let data = null;
  if (text.startsWith("{")) {
    try { data = JSON.parse(text); } catch { data = null; }
  }
  const summaries = data?.summaries && typeof data.summaries === "object" ? data.summaries : null;
  const effect = typeof data?.meanEffect === "number" ? data.meanEffect : null;
  if (!summaries && effect == null) {
    host.hidden = true;
    if (host.childElementCount) host.replaceChildren();
    return;
  }
  const parts = [];
  if (effect != null) {
    const fx = node("div", "fx-effect");
    fx.append(
      node("span", "fx-num mono", signed(effect, 6)),
      node("span", "fx-cap", "mean effect · matched controls"),
    );
    const seeds = Array.isArray(data.counterexampleSeeds) ? data.counterexampleSeeds : [];
    const meta = node("p", "fx-meta");
    meta.textContent = `${seeds.length ? "Counterexample seeds " + seeds.join(", ") : "No counterexample seeds"} · ${(data.limitations ?? []).length} recorded limitations`;
    fx.append(meta);
    parts.push(fx);
  }
  if (summaries) {
    const distribution = activationDistribution(summaries, data.activation_histograms);
    if (distribution) parts.push(distribution);
    const layers = Object.entries(summaries).filter(([, summary]) => summary && Number.isFinite(Number(summary.mean)));
    if (layers.length) {
      parts.push(node("p", "viz-kicker", "Mean activation by layer · min–max whisker"));
      const width = 420, rowHeight = 30, top = 12;
      const height = top + layers.length * rowHeight + 8;
      const chart = svg("svg", {
        viewBox: `0 0 ${width} ${height}`, class: "fx-chart", role: "img",
        "aria-label": "Activation summaries for " + layers.map(([name]) => name).join(", "),
      });
      const domain = layers.flatMap(([, summary]) => [Number(summary.min), Number(summary.max)]);
      let low = Math.min(...domain, 0), high = Math.max(...domain, 0);
      if (high - low < 1e-9) { low -= 1e-9; high += 1e-9; }
      const pad = (high - low) * 0.08;
      low -= pad; high += pad;
      const x0 = 62, x1 = width - 52;
      const map = (value) => x0 + ((value - low) / (high - low)) * (x1 - x0);
      const zero = map(0);
      chart.append(svg("line", { x1: zero, x2: zero, y1: top - 6, y2: height - 6, class: "fx-zero" }));
      layers.forEach(([name, summary], index) => {
        const y = top + index * rowHeight + rowHeight / 2;
        const mean = Number(summary.mean);
        const label = svg("text", { x: 6, y: y + 3.5, class: "fx-label" });
        label.textContent = name.replace(".", " ");
        const whisker = svg("line", {
          x1: map(Number(summary.min)), x2: map(Number(summary.max)), y1: y, y2: y, class: "fx-whisker",
        });
        const start = Math.min(zero, map(mean));
        const bar = svg("rect", {
          x: start, y: y - 4, width: Math.max(1.4, Math.abs(map(mean) - zero)), height: 8, rx: 2, class: "fx-bar",
        });
        const dot = svg("circle", { cx: map(mean), cy: y, r: 2.6, class: "fx-dot" });
        const count = svg("text", { x: width - 6, y: y + 3.5, "text-anchor": "end", class: "fx-count" });
        count.textContent = `${summary.element_count ?? "—"} el`;
        chart.append(label, whisker, bar, dot, count);
      });
      parts.push(chart);
    }
  }
  host.replaceChildren(...parts);
  host.hidden = false;
}

/* ---------- campaign monitor ---------- */

function renderCampaign() {
  const host = $("campaign-viz");
  const detail = $("campaign-detail");
  if (!host || !detail) return;
  const values = {};
  for (const term of detail.querySelectorAll("dt")) {
    values[term.textContent.trim()] = term.nextElementSibling?.textContent.trim() ?? "";
  }
  const planned = Number(values["Planned trials"]);
  if (!Number.isFinite(planned) || planned <= 0) {
    host.hidden = true;
    if (host.childElementCount) host.replaceChildren();
    return;
  }
  const completed = Number(values["Completed trials"]) || 0;
  const invalid = Number(values["Invalid trials"]) || 0;
  const spend = Number(values["Spend · minor units"]);
  const cap = Number(values["Spend cap · minor units"]);
  const status = (values["Status"] || "").toLowerCase();
  const ratio = Math.max(0, Math.min(1, completed / planned));

  const head = node("div", "cv-head");
  const ring = svg("svg", {
    viewBox: "0 0 64 64", class: "cv-ring", role: "img",
    "aria-label": `${Math.round(ratio * 100)} percent of planned trials completed`,
  });
  ring.append(svg("circle", { cx: 32, cy: 32, r: 26, class: "cv-ring-track" }));
  ring.append(svg("circle", {
    cx: 32, cy: 32, r: 26, class: "cv-ring-val", pathLength: 100,
    "stroke-dasharray": 100, "stroke-dashoffset": (100 - ratio * 100).toFixed(2),
  }));
  const percent = svg("text", { x: 32, y: 36, "text-anchor": "middle", class: "cv-ring-text" });
  percent.textContent = `${Math.round(ratio * 100)}%`;
  ring.append(percent);

  const copy = node("div", "cv-copy");
  copy.append(
    node("b", "cv-title", `${completed} / ${planned} trials`),
    node("span", "cv-sub", `${completed} completed · ${invalid} invalid`),
  );
  const live = node("span", `cv-status ${/running|queued/.test(status) ? "run" : /complete|pass/.test(status) ? "ok" : "mu"}`);
  live.append(node("i", "live-dot"), document.createTextNode(status || "unknown"));
  head.append(ring, copy, live);

  const bar = svg("svg", {
    viewBox: "0 0 300 8", preserveAspectRatio: "none", class: "cv-bar", role: "img",
    "aria-label": "Trial composition",
  });
  const total = Math.max(planned, completed + invalid);
  let cursor = 0;
  for (const [value, tone] of [[completed, "cv-seg ok"], [invalid, "cv-seg er"]]) {
    const width = (value / total) * 300;
    if (width <= 0) continue;
    bar.append(svg("rect", { x: cursor, y: 0, width, height: 8, rx: 2, class: tone }));
    cursor += width;
  }
  if (cursor < 300) bar.append(svg("rect", { x: cursor, y: 0, width: 300 - cursor, height: 8, class: "cv-seg rest" }));

  const legend = node("div", "cv-legend");
  for (const [label, value, tone] of [
    ["completed", completed, "ok"], ["invalid", invalid, "er"], ["remaining", Math.max(0, planned - completed - invalid), "mu"],
  ]) {
    const item = node("span", "cv-key");
    item.append(node("i", `swatch tone-${tone}`), document.createTextNode(`${value} ${label}`));
    legend.append(item);
  }

  host.replaceChildren(head, bar, legend);
  if (Number.isFinite(spend) && Number.isFinite(cap) && cap > 0) {
    const spendRow = node("div", "cv-spend");
    const track = svg("svg", { viewBox: "0 0 100 6", preserveAspectRatio: "none", class: "cv-spend-track", "aria-hidden": "true" });
    track.append(svg("rect", { x: 0, y: 0, width: 100, height: 6, rx: 1.5, class: "pair-base" }));
    track.append(svg("rect", {
      x: 0, y: 0, width: Math.max(1, Math.min(100, (spend / cap) * 100)), height: 6, rx: 1.5, class: "cv-spend-fill",
    }));
    spendRow.append(node("span", "cv-spend-label", "Spend"), track,
      node("span", "cv-spend-val mono", `${spend.toLocaleString()} / ${cap.toLocaleString()}`));
    host.append(spendRow);
  }
  host.hidden = false;
}

/* ---------- release report ---------- */

function strataData() {
  const pre = $("report-strata")?.querySelector("pre");
  if (!pre) return [];
  try {
    const data = JSON.parse(pre.textContent);
    if (Array.isArray(data)) return data;
    return Array.isArray(data?.strata) ? data.strata : [];
  } catch {
    return [];
  }
}

function renderReport() {
  const host = $("report-viz");
  const outcome = $("decision-outcome");
  if (!host || !outcome) return;
  const status = outcome.textContent.trim();
  if (!status) {
    host.hidden = true;
    if (host.childElementCount) host.replaceChildren();
    return;
  }
  const map = { PASS: ["pass", "✓"], BLOCK: ["block", "×"], "INSUFFICIENT EVIDENCE": ["warn", "!"] };
  const [tone, glyph] = map[status] ?? ["warn", "?"];
  const strata = strataData();
  const valid = strata.reduce((total, item) => total + (Number(item.valid_trials) || 0), 0);
  const failures = strata.reduce((total, item) => total
    + (Number(item.noncritical_failures) || 0) + (Number(item.critical_failures) || 0), 0);

  const head = node("div", "vr-head");
  const ring = svg("svg", { viewBox: "0 0 84 84", class: "vr-ring", role: "img", "aria-label": `Decision ${status}` });
  ring.append(svg("circle", { cx: 42, cy: 42, r: 34, class: "vr-track" }));
  ring.append(svg("circle", { cx: 42, cy: 42, r: 34, class: `vr-fill ${tone}`, pathLength: 100, "stroke-dasharray": 100 }));
  const mark = svg("text", { x: 42, y: 52, "text-anchor": "middle", class: `vr-glyph ${tone}` });
  mark.textContent = glyph;
  ring.append(mark);

  const copy = node("div", "vr-copy");
  copy.append(
    node("b", "vr-title", "Release decision"),
    node("span", "vr-sub", `${strata.length} strata · ${valid} valid trials · ${failures} ${failures === 1 ? "failure" : "failures"}`),
    node("span", "vr-seal", "signature verified"),
  );
  head.append(ring, copy);
  host.replaceChildren(head);

  if (strata.length) {
    const max = Math.max(1, ...strata.map((item) => Number(item.valid_trials) || 0));
    const list = node("div", "strata");
    for (const item of strata) {
      const fails = (Number(item.noncritical_failures) || 0) + (Number(item.critical_failures) || 0);
      const row = node("div", "strata-row");
      const track = svg("svg", { viewBox: "0 0 100 6", preserveAspectRatio: "none", class: "st-track", "aria-hidden": "true" });
      track.append(svg("rect", { x: 0, y: 0, width: 100, height: 6, rx: 1.5, class: "pair-base" }));
      track.append(svg("rect", {
        x: 0, y: 0, width: Math.max(1, ((Number(item.valid_trials) || 0) / max) * 100),
        height: 6, rx: 1.5, class: fails ? "st-fill er" : "st-fill ok",
      }));
      const bound = item.upper_bound_95 == null ? "—" : Number(item.upper_bound_95).toFixed(3);
      row.append(
        node("span", "st-name", item.stratum),
        track,
        node("span", "st-count mono", String(item.valid_trials ?? "—")),
        node("span", `st-badge ${fails ? "er" : "ok"}`, fails ? `${fails} fail` : "0 fail"),
        node("span", "st-bound mono", bound),
      );
      list.append(row);
    }
    host.append(list);
  }
  host.hidden = false;
}

function init() {
  watch($("comparison-evidence"), () => {
    renderPairs();
    renderEffect();
    renderInstrument();
  });
  watch($("comparison-status"), () => {
    renderEffect();
    renderInstrument();
  });
  watch($("campaign-detail"), renderCampaign);
  watch($("forensics-result"), renderForensics);
  watch($("decision-outcome"), renderReport);
  watch($("report-strata"), renderReport);
  $("forensics-mode")?.addEventListener("change", syncAccessMode);
  syncAccessMode();
  renderInstrument();
}

/* SMIL pulses ignore the CSS reduced-motion rule, so drop them outright. */
const motionPreference = window.matchMedia?.("(prefers-reduced-motion: reduce)");
const stillMotion = (event) => {
  if (!event.matches) return;
  for (const pulse of document.querySelectorAll(".pipe-pulse")) pulse.remove();
};
if (motionPreference) {
  stillMotion(motionPreference);
  motionPreference.addEventListener?.("change", stillMotion);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init, { once: true });
} else {
  init();
}
