/**
 * @file explorer_dom.js
 * @description Safe DOM renderer wiring explorer.js projections into live Model Forensics panels.
 * @module frontend/src
 */

import {
  EVIDENCE_LEVELS,
  buildAttentionExplorerView,
  buildCausalHeatmapView,
  buildLayerInspectorView,
  buildModelArchitectureView,
  buildPredictionEvolutionView,
  buildTokenInspectorView,
} from "./explorer.js";

function clearAndAppend(el, nodes) {
  if (!el) return;
  el.replaceChildren(...nodes);
}

function makeBadge(doc, text, isIntervention = false) {
  const span = doc.createElement("span");
  span.className = isIntervention ? "chip intervention" : "chip";
  span.textContent = text;
  return span;
}

function makeHint(doc, text) {
  const p = doc.createElement("p");
  p.className = "hint";
  p.textContent = text;
  return p;
}

/**
 * Render Model Architecture summary into target container.
 */
export function renderModelArchitecture(doc, el, registration) {
  if (!el) return;
  const view = buildModelArchitectureView(registration);
  if (!view.available) {
    clearAndAppend(el, [makeHint(doc, view.reason)]);
    return;
  }
  const pre = doc.createElement("pre");
  pre.textContent = JSON.stringify(
    {
      model_id: view.modelId,
      family: view.family,
      access_mode: view.accessMode,
      backend: view.backend,
      block_path: view.blockPath,
      dtype: view.dtype,
      estimated_vram_mb: view.estimatedVramMb,
      recommended_device: view.recommendedDevice,
      tokenizer_compatible: view.tokenizerCompatible,
      warnings: view.warnings,
    },
    null,
    2,
  );
  clearAndAppend(el, [pre]);
}

/**
 * Render Token Inspector view (L2 observational) into target container.
 */
export function renderTokenInspector(doc, el, tokens = [], selection = null, assessment = null) {
  if (!el) return;
  const view = buildTokenInspectorView(tokens, selection, assessment);
  const nodes = [makeBadge(doc, view.evidenceLevel)];
  if (view.count === 0) {
    nodes.push(makeHint(doc, "No tokens captured yet."));
    clearAndAppend(el, nodes);
    return;
  }
  const list = doc.createElement("div");
  list.className = "token-strip";
  for (const tok of view.tokens) {
    const chip = doc.createElement("span");
    chip.className = tok.omissionReason ? "chip redacted" : "chip";
    chip.textContent = `${tok.index}: ${tok.text}`;
    list.append(chip);
  }
  nodes.push(list);
  clearAndAppend(el, nodes);
}

/**
 * Render Layer & Neuron Inspector (L2 observational) into target container.
 */
export function renderLayerInspector(doc, el, captureSummaries = [], selectedLayer = null, neuronValues = [], assessment = null) {
  if (!el) return;
  const view = buildLayerInspectorView(captureSummaries, selectedLayer, neuronValues, assessment);
  const nodes = [makeBadge(doc, view.evidenceLevel), makeHint(doc, view.claimLimit)];
  if (view.layers.length === 0) {
    nodes.push(makeHint(doc, "Run activation capture to inspect layer summaries."));
    clearAndAppend(el, nodes);
    return;
  }
  const pre = doc.createElement("pre");
  pre.textContent = JSON.stringify(
    {
      selected_layer: view.selectedLayer,
      layers: view.layers,
      top_neurons: view.topNeurons,
    },
    null,
    2,
  );
  nodes.push(pre);
  clearAndAppend(el, nodes);
}

/**
 * Render Attention Explorer (L2 observational) into target container.
 */
export function renderAttentionExplorer(doc, el, attentionHeads = [], tokens = [], assessment = null) {
  if (!el) return;
  const view = buildAttentionExplorerView(attentionHeads, tokens, assessment);
  const nodes = [makeBadge(doc, view.evidenceLevel)];
  if (!view.available) {
    nodes.push(makeHint(doc, view.reason));
    clearAndAppend(el, nodes);
    return;
  }
  const pre = doc.createElement("pre");
  pre.textContent = JSON.stringify(view.heads, null, 2);
  nodes.push(pre);
  clearAndAppend(el, nodes);
}

/**
 * Render the heatmap alongside the retained evidence status.
 */
export function renderCausalHeatmap(doc, el, sweepResult, component = "residual") {
  if (!el) return;
  const view = buildCausalHeatmapView(sweepResult, component);
  const nodes = [makeBadge(doc, view.evidenceLevel, sweepResult?.evidence_assessment?.level === "L3")];
  if (!view.available) {
    nodes.push(makeHint(doc, view.reason));
    clearAndAppend(el, nodes);
    return;
  }
  nodes.push(...view.evidenceReasons.map((reason) => makeHint(doc, reason)));
  const summary = doc.createElement("p");
  summary.className = "hint";
  summary.textContent = `Component: ${view.component} · Baseline: ${view.baselineScore.toFixed(4)} · Sham: ${view.shamScore.toFixed(4)} · Max |delta|: ${view.maxAbsDelta.toFixed(4)}`;
  nodes.push(summary);

  const table = doc.createElement("table");
  table.className = "heatmap-table";
  const thead = doc.createElement("thead");
  const headRow = doc.createElement("tr");
  const corner = doc.createElement("th");
  corner.textContent = "Layer \\ Tok";
  headRow.append(corner);
  for (const pos of view.tokenIndices) {
    const th = doc.createElement("th");
    th.textContent = String(pos);
    headRow.append(th);
  }
  thead.append(headRow);
  table.append(thead);

  const tbody = doc.createElement("tbody");
  view.matrix.forEach((rowVals, rowIdx) => {
    const tr = doc.createElement("tr");
    const th = doc.createElement("th");
    th.textContent = `L${view.layers[rowIdx] ?? rowIdx}`;
    tr.append(th);
    rowVals.forEach((val) => {
      const td = doc.createElement("td");
      td.textContent = Number(val).toFixed(3);
      tr.append(td);
    });
    tbody.append(tr);
  });
  table.append(tbody);
  nodes.push(table);

  if (view.topEffects.length > 0) {
    const pre = doc.createElement("pre");
    pre.textContent = JSON.stringify(view.topEffects, null, 2);
    nodes.push(pre);
  }
  clearAndAppend(el, nodes);
}

/**
 * Render Prediction Evolution (Logit Lens, L2 observational) into target container.
 */
export function renderPredictionEvolution(doc, el, layerPredictions = [], assessment = null) {
  if (!el) return;
  const view = buildPredictionEvolutionView(layerPredictions, assessment);
  const nodes = [makeBadge(doc, view.evidenceLevel)];
  if (!view.available) {
    nodes.push(makeHint(doc, view.reason));
    clearAndAppend(el, nodes);
    return;
  }
  const pre = doc.createElement("pre");
  pre.textContent = JSON.stringify(view.steps, null, 2);
  nodes.push(pre);
  clearAndAppend(el, nodes);
}

/**
 * Render all Interactive Model Explorer panels from current workspace state.
 */
export function renderExplorerWorkspace(doc, state = {}) {
  const panel = doc.getElementById("forensics-explorer-panel");
  if (panel) panel.hidden = false;
  renderModelArchitecture(doc, doc.getElementById("explorer-arch"), state.registration ?? null);
  renderTokenInspector(doc, doc.getElementById("explorer-tokens-view"), state.tokens ?? [], state.selection ?? null, state.evidenceAssessment);
  renderLayerInspector(
    doc,
    doc.getElementById("explorer-layers-view"),
    state.captureSummaries ?? [],
    state.selectedLayer ?? null,
    state.neuronValues ?? [],
    state.evidenceAssessment,
  );
  renderAttentionExplorer(doc, doc.getElementById("explorer-attention-view"), state.attentionHeads ?? [], state.tokens ?? [], state.evidenceAssessment);
  renderCausalHeatmap(doc, doc.getElementById("explorer-heatmap-view"), state.sweepResult ?? null, state.component ?? "residual");
  renderPredictionEvolution(doc, doc.getElementById("explorer-prediction-evolution"), state.layerPredictions ?? [], state.evidenceAssessment);
}
