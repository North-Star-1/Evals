/**
 * @file explorer.js
 * @description Pure projections for the Interactive Model Explorer UI.
 * @module frontend/src
 */

export const EVIDENCE_LEVELS = Object.freeze({
  L0_OBSERVED: 'L0 — Observed',
  L1_REPRODUCED: 'L1 — Reproduced',
  L2_OBSERVATIONAL: 'L2 — Observational',
  L3_INTERVENTION: 'L3 — Intervention-tested',
  L4_REVIEWED: 'L4 — Independently verified',
  L5_PROTECTED: 'L5 — Regression protected',
});

export function evidenceLabel(assessment) {
  if (assessment?.epistemic_status?.intervention_support === 'output_restoration_only') {
    return 'Output-state restoration only (not mechanism localization)';
  }
  return Object.values(EVIDENCE_LEVELS).find((label) => label.split(' ')[0] === assessment?.level)
    ?? 'Retained evidence unavailable';
}

export function epistemicAxesView(assessment) {
  const status = assessment?.epistemic_status;
  if (!status || typeof status !== 'object') {
    return {
      available: false,
      interventionSupport: 'unknown',
      statisticalReplication: 'unknown',
      independentReproduction: 'unknown',
      reviewerApproval: 'unknown',
      misleadingLabelBlocked: false,
    };
  }
  return {
    available: true,
    interventionSupport: status.intervention_support ?? 'none',
    statisticalReplication: status.statistical_replication ?? 'not_applicable',
    independentReproduction: status.independent_reproduction ?? 'pending',
    reviewerApproval: status.reviewer_approval ?? 'pending',
    misleadingLabelBlocked: status.intervention_support === 'output_restoration_only',
  };
}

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
export function buildTokenInspectorView(tokens = [], selection = null, assessment = null) {
  const normalized = Array.isArray(tokens)
    ? tokens.map((tok, index) => ({
        index,
        id: tok.id ?? null,
        text: tok.omission_reason ? '[REDACTED]' : String(tok.text ?? ''),
        omissionReason: tok.omission_reason || null,
      }))
    : [];
  return {
    evidenceLevel: evidenceLabel(assessment),
    count: normalized.length,
    tokens: normalized,
    recipient: selection?.recipient ? { ...selection.recipient } : null,
    donor: selection?.donor ? { ...selection.donor } : null,
  };
}

/**
 * Build Layer & Neuron Inspector view (L2 observational only).
 */
export function buildLayerInspectorView(captureSummaries = [], selectedLayer = null, neuronValues = [], assessment = null) {
  const entries = Array.isArray(captureSummaries) ? captureSummaries
    : Object.entries(captureSummaries ?? {}).map(([layer, entry]) => ({ ...entry, layer }));
  const numeric = (value) => Number.isFinite(value) ? value : null;
  const layers = entries.map((entry) => ({
    layer: entry.layer ?? entry.name ?? null,
    component: entry.component ?? null,
    position: entry.position ?? null,
    count: numeric(entry.count ?? entry.element_count),
    mean: numeric(entry.mean),
    min: numeric(entry.min),
    max: numeric(entry.max),
    norm: numeric(entry.l2_norm),
    units: entry.units ?? 'activation',
    artifactUrl: entry.artifact_url ?? null,
  }));

  const neurons = Array.isArray(neuronValues)
    ? neuronValues
        .map((val, idx) => ({ index: idx, value: Number(val), absValue: Math.abs(Number(val)) }))
        .sort((a, b) => b.absValue - a.absValue)
    : [];

  return {
    evidenceLevel: evidenceLabel(assessment),
    claimLimit: 'Observational activation summaries do not establish causal necessity.',
    selectedLayer,
    layers,
    topNeurons: neurons.slice(0, 16),
  };
}

/**
 * Build Attention Explorer summary per head (L2 observational).
 */
export function buildAttentionExplorerView(attentionHeads = [], tokens = [], assessment = null) {
  if (!Array.isArray(attentionHeads) || attentionHeads.length === 0) {
    return {
      evidenceLevel: evidenceLabel(),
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
    evidenceLevel: evidenceLabel(assessment),
    available: true,
    heads,
  };
}

/**
 * Build the heatmap and display the server's assessment of its retained evidence.
 */
export function buildCausalHeatmapView(sweepResult, component = 'residual') {
  if (!sweepResult || !sweepResult.heatmap || !sweepResult.heatmap[component]) {
    return {
      evidenceLevel: evidenceLabel(),
      available: false,
      reason: `No causal sweep heatmap available for component '${component}'.`,
    };
  }
  const matrix = sweepResult.heatmap[component].map((row) => row.map((v) => Number(v)));
  const flat = matrix.flat();
  const maxAbsDelta = flat.length > 0 ? Math.max(...flat.map((v) => Math.abs(v))) : 0;
  return {
    evidenceLevel: evidenceLabel(sweepResult.evidence_assessment),
    epistemicAxes: epistemicAxesView(sweepResult.evidence_assessment),
    evidenceReasons: sweepResult.evidence_assessment?.reasons ?? [],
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
export function buildPredictionEvolutionView(layerPredictions = [], assessment = null) {
  if (!Array.isArray(layerPredictions) || layerPredictions.length === 0) {
    return {
      evidenceLevel: evidenceLabel(),
      available: false,
      reason: 'Layer-wise prediction trajectory is unavailable.',
      steps: [],
    };
  }
  return {
    evidenceLevel: evidenceLabel(assessment),
    available: true,
    steps: layerPredictions.map((step) => ({
      layer: step.layer,
      topToken: step.top_token ?? step.topToken ?? '',
      probability: Number(step.probability ?? 0),
      entropy: Number(step.entropy ?? 0),
    })),
  };
}
