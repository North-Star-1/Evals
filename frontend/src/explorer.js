/**
 * @file explorer.js
 * @description Pure projections for the Interactive Model Explorer UI (v0.4), separating L2 observational views from L3 intervention-tested causal claims.
 * @module frontend/src
 */

export const EVIDENCE_LEVELS = Object.freeze({
  L2_OBSERVATIONAL: 'L2 — Observational',
  L3_INTERVENTION: 'L3 — Intervention-tested',
});

/**
 * Build a read-only architecture summary from a ModelRegistry registration payload.
 */
export function buildModelArchitectureView(registration) {
  if (!registration || !registration.model_id) {
    return { available: false, reason: 'No model registration selected.' };
  }
  return {
    available: true,
    modelId: registration.model_id,
    family: registration.family || 'unknown',
    accessMode: registration.access_mode || 'black_box',
    backend: registration.backend || 'pytorch',
    blockPath: registration.architecture?.block_path || 'unavailable',
    dtype: registration.dtype || 'unknown',
    estimatedVramMb: Number(registration.estimated_vram_mb ?? 0),
    recommendedDevice: registration.recommended_device || 'cpu',
    tokenizerCompatible: registration.tokenizer_compatible !== false,
    warnings: Array.isArray(registration.warnings) ? [...registration.warnings] : [],
  };
}

/**
 * Build Token Inspector view with redaction-safe omission handling.
 */
export function buildTokenInspectorView(tokens = [], selection = null) {
  const normalized = Array.isArray(tokens)
    ? tokens.map((tok, index) => ({
        index,
        id: tok.id ?? null,
        text: tok.omission_reason ? '[REDACTED]' : String(tok.text ?? ''),
        omissionReason: tok.omission_reason || null,
      }))
    : [];
  return {
    evidenceLevel: EVIDENCE_LEVELS.L2_OBSERVATIONAL,
    count: normalized.length,
    tokens: normalized,
    recipient: selection?.recipient ? { ...selection.recipient } : null,
    donor: selection?.donor ? { ...selection.donor } : null,
  };
}

/**
 * Build Layer & Neuron Inspector view (L2 observational only).
 */
export function buildLayerInspectorView(captureSummaries = [], selectedLayer = null, neuronValues = []) {
  const layers = Array.isArray(captureSummaries)
    ? captureSummaries.map((entry) => ({
        layer: entry.layer ?? entry.name ?? 'unknown',
        count: Number(entry.count ?? 0),
        mean: Number(entry.mean ?? 0),
        min: Number(entry.min ?? 0),
        max: Number(entry.max ?? 0),
      }))
    : [];

  const neurons = Array.isArray(neuronValues)
    ? neuronValues
        .map((val, idx) => ({ index: idx, value: Number(val), absValue: Math.abs(Number(val)) }))
        .sort((a, b) => b.absValue - a.absValue)
    : [];

  return {
    evidenceLevel: EVIDENCE_LEVELS.L2_OBSERVATIONAL,
    claimLimit: 'Observational activation summaries do not establish causal necessity.',
    selectedLayer,
    layers,
    topNeurons: neurons.slice(0, 16),
  };
}

/**
 * Build Attention Explorer summary per head (L2 observational).
 */
export function buildAttentionExplorerView(attentionHeads = [], tokens = []) {
  if (!Array.isArray(attentionHeads) || attentionHeads.length === 0) {
    return {
      evidenceLevel: EVIDENCE_LEVELS.L2_OBSERVATIONAL,
      available: false,
      reason: 'Attention weights were not captured.',
      heads: [],
    };
  }
  const heads = attentionHeads.map((head, headIdx) => {
    const matrix = Array.isArray(head.weights) ? head.weights : [];
    const lastRow = matrix.length > 0 ? matrix[matrix.length - 1] : [];
    let maxIdx = -1;
    let maxWeight = -1;
    lastRow.forEach((w, i) => {
      if (Number(w) > maxWeight) {
        maxWeight = Number(w);
        maxIdx = i;
      }
    });
    return {
      head: head.head ?? headIdx,
      topAttendedIndex: maxIdx,
      topAttendedToken: maxIdx >= 0 && tokens[maxIdx] ? tokens[maxIdx].text ?? String(maxIdx) : null,
      topWeight: maxWeight >= 0 ? maxWeight : null,
    };
  });
  return {
    evidenceLevel: EVIDENCE_LEVELS.L2_OBSERVATIONAL,
    available: true,
    heads,
  };
}

/**
 * Build Causal Heatmap view from a run_causal_sweep result (L3 intervention-tested).
 */
export function buildCausalHeatmapView(sweepResult, component = 'residual') {
  if (!sweepResult || !sweepResult.heatmap || !sweepResult.heatmap[component]) {
    return {
      evidenceLevel: EVIDENCE_LEVELS.L3_INTERVENTION,
      available: false,
      reason: `No causal sweep heatmap available for component '${component}'.`,
    };
  }
  const matrix = sweepResult.heatmap[component].map((row) => row.map((v) => Number(v)));
  const flat = matrix.flat();
  const maxAbsDelta = flat.length > 0 ? Math.max(...flat.map((v) => Math.abs(v))) : 0;
  return {
    evidenceLevel: EVIDENCE_LEVELS.L3_INTERVENTION,
    available: true,
    modelId: sweepResult.model_id,
    family: sweepResult.family,
    kind: sweepResult.kind,
    component,
    layers: [...(sweepResult.layers || [])],
    tokenIndices: [...(sweepResult.token_indices || [])],
    matrix,
    maxAbsDelta,
    baselineScore: Number(sweepResult.baseline_score ?? 0),
    shamScore: Number(sweepResult.sham_score ?? 0),
    topEffects: Array.isArray(sweepResult.ranked_effects)
      ? sweepResult.ranked_effects.slice(0, 10).map((e) => ({ ...e }))
      : [],
    statistics: sweepResult.statistics ? { ...sweepResult.statistics } : null,
  };
}

/**
 * Build Prediction Evolution view across transformer layers (logit lens / residual stream).
 */
export function buildPredictionEvolutionView(layerPredictions = []) {
  if (!Array.isArray(layerPredictions) || layerPredictions.length === 0) {
    return {
      evidenceLevel: EVIDENCE_LEVELS.L2_OBSERVATIONAL,
      available: false,
      reason: 'Layer-wise prediction trajectory is unavailable.',
      steps: [],
    };
  }
  return {
    evidenceLevel: EVIDENCE_LEVELS.L2_OBSERVATIONAL,
    available: true,
    steps: layerPredictions.map((step) => ({
      layer: step.layer,
      topToken: step.top_token ?? step.topToken ?? '',
      probability: Number(step.probability ?? 0),
      entropy: Number(step.entropy ?? 0),
    })),
  };
}
