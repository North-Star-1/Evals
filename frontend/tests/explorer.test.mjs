import { describe, expect, test } from 'bun:test';
import {
  EVIDENCE_LEVELS,
  buildAttentionExplorerView,
  buildCausalHeatmapView,
  buildLayerInspectorView,
  buildModelArchitectureView,
  buildPredictionEvolutionView,
  buildTokenInspectorView,
  epistemicAxesView,
  evidenceLabel,
} from '../src/explorer.js';
import { renderExplorerWorkspace } from '../src/explorer_dom.js';

describe('Interactive Model Explorer projections', () => {
  test('normalizes the legacy capture dictionary and preserves unavailable and signed values', () => {
    expect(buildLayerInspectorView({ 'layer.3': { element_count: 768, mean: 0, min: -2 } }).layers).toEqual([
      { layer: 'layer.3', component: null, position: null, count: 768, mean: 0, min: -2,
        max: null, norm: null, units: 'activation', artifactUrl: null },
    ]);
  });

  test('uses a server assessment for layers and leaves an unverified heatmap unclassified', () => {
    const layerView = buildLayerInspectorView(
      [{ layer: 'layer.0', count: 16, mean: 0.1, min: -1.0, max: 1.2 }],
      0,
      [0.2, -2.5, 0.9],
      { level: 'L2' },
    );
    expect(layerView.evidenceLevel).toBe(EVIDENCE_LEVELS.L2_OBSERVATIONAL);
    expect(layerView.topNeurons[0].index).toBe(1);
    expect(layerView.claimLimit).toContain('do not establish causal necessity');

    const causalView = buildCausalHeatmapView({
      model_id: 'Qwen/Qwen2.5-0.5B',
      family: 'qwen2',
      kind: 'patch',
      layers: [0, 1],
      token_indices: [0, 1],
      baseline_score: 0.2,
      sham_score: 0.2,
      heatmap: {
        residual: [
          [0.01, 0.35],
          [0.05, 0.12],
        ],
      },
      ranked_effects: [{ component: 'residual', layer: 0, token_index: 1, delta: 0.35 }],
      statistics: { n: 4, mean_diff: 0.13, cohens_d: 1.2 },
    });
    expect(causalView.available).toBe(true);
    expect(causalView.evidenceLevel).toBe('Retained evidence unavailable');
    expect(causalView.maxAbsDelta).toBeCloseTo(0.35, 6);
    expect(causalView.topEffects[0].layer).toBe(0);
  });

  test('renders model architecture, redacted tokens, attention heads, and prediction evolution', () => {
    const arch = buildModelArchitectureView({
      model_id: 'meta-llama/Llama-3.2-1B',
      family: 'llama',
      access_mode: 'white_box',
      backend: 'pytorch',
      architecture: { block_path: 'model.layers' },
      dtype: 'bfloat16',
      estimated_vram_mb: 2560,
      recommended_device: 'cuda',
      tokenizer_compatible: true,
    });
    expect(arch.available).toBe(true);
    expect(arch.blockPath).toBe('model.layers');
    expect(arch.recommendedDevice).toBe('cuda');

    const tokens = buildTokenInspectorView([
      { id: 10, text: 'Hello' },
      { id: 11, text: 'secret', omission_reason: 'Redacted' },
    ]);
    expect(tokens.tokens[0].text).toBe('Hello');
    expect(tokens.tokens[1].text).toBe('[REDACTED]');

    const attn = buildAttentionExplorerView(
      [{ head: 0, weights: [[1.0, 0.0], [0.2, 0.8]] }],
      tokens.tokens,
    );
    expect(attn.available).toBe(true);
    expect(attn.heads[0].topAttendedIndex).toBe(1);

    const pred = buildPredictionEvolutionView([
      { layer: 0, top_token: 'the', probability: 0.12, entropy: 4.5 },
      { layer: 11, top_token: 'Paris', probability: 0.88, entropy: 0.6 },
    ]);
    expect(pred.available).toBe(true);
    expect(pred.steps[1].topToken).toBe('Paris');
  });

  test('renders the assessments attached to the capture and sweep', () => {
    const elements = new Map();
    const makeEl = (tag) => {
      const node = {
        tagName: tag.toUpperCase(),
        className: '',
        textContent: '',
        hidden: true,
        children: [],
        append(...items) { this.children.push(...items); },
        replaceChildren(...items) { this.children = [...items]; },
      };
      return node;
    };
    const ids = [
      'forensics-explorer-panel',
      'explorer-arch',
      'explorer-tokens-view',
      'explorer-layers-view',
      'explorer-attention-view',
      'explorer-heatmap-view',
      'explorer-prediction-evolution',
    ];
    for (const id of ids) elements.set(id, makeEl('div'));
    const mockDoc = {
      getElementById: (id) => elements.get(id) ?? null,
      createElement: (tag) => makeEl(tag),
    };

    renderExplorerWorkspace(mockDoc, {
      registration: { model_id: 'openai-community/gpt2', family: 'gpt2', access_mode: 'white_box' },
      tokens: [{ id: 1, text: 'Paris' }],
      evidenceAssessment: { level: 'L2' },
      captureSummaries: [{ layer: 'layer.0', count: 4, mean: 0.1, min: -0.2, max: 0.4 }],
      attentionHeads: [{ head: 0, weights: [[1.0]] }],
      layerPredictions: [{ layer: 0, top_token: 'Paris', probability: 0.9, entropy: 0.2 }],
      sweepResult: {
        model_id: 'openai-community/gpt2',
        family: 'gpt2',
        kind: 'ablate',
        evidence_assessment: { level: null, reasons: ['No retained measurement could be verified.'] },
        layers: [0],
        token_indices: [0],
        baseline_score: 0.3,
        sham_score: 0.3,
        heatmap: { residual: [[0.42]] },
        ranked_effects: [{ component: 'residual', layer: 0, token_index: 0, delta: 0.42 }],
      },
      component: 'residual',
    });

    expect(elements.get('forensics-explorer-panel').hidden).toBe(false);
    expect(elements.get('explorer-arch').children[0].textContent).toContain('openai-community/gpt2');
    expect(elements.get('explorer-tokens-view').children[0].textContent).toBe(EVIDENCE_LEVELS.L2_OBSERVATIONAL);
    expect(elements.get('explorer-heatmap-view').children[0].textContent).toBe('Retained evidence unavailable');
    expect(elements.get('explorer-heatmap-view').children.some((n) => n.tagName === 'TABLE')).toBe(true);
    expect(elements.get('explorer-prediction-evolution').children[1].textContent).toContain('Paris');
  });

  test('blocks misleading L3 label on output_restoration_only and separates epistemic axes', () => {
    const assessment = {
      level: 'L2',
      epistemic_status: {
        intervention_support: 'output_restoration_only',
        statistical_replication: 'replicated',
        independent_reproduction: 'pending',
        reviewer_approval: 'pending',
      },
    };
    expect(evidenceLabel(assessment)).toBe('Output-state restoration only (not mechanism localization)');
    const axes = epistemicAxesView(assessment);
    expect(axes.available).toBe(true);
    expect(axes.misleadingLabelBlocked).toBe(true);
    expect(axes.interventionSupport).toBe('output_restoration_only');
    expect(axes.statisticalReplication).toBe('replicated');
    expect(axes.independentReproduction).toBe('pending');
    expect(axes.reviewerApproval).toBe('pending');
  });
});
