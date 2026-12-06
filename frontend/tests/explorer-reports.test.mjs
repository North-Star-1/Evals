/**
 * Part 18 test-first contracts for failure explorer and release report data.
 * Proposed src/reports.js consumes server-verified evidence and report envelopes.
 * Per-stratum bounds, state comparisons, and audit history require server data.
 * Browser rendering and interactions will be checked when the views exist.
 */
import { test } from "node:test";
import assert from "node:assert/strict";

const reports = () => import("../src/reports.js");
const trialId = "11111111-1111-4111-8111-111111111111";
const manifestDigest = "sha256:" + "a".repeat(64);
const policyHash = "sha256:" + "b".repeat(64);
const evidence = {
  trial_id: trialId, trace_ref: "s3://evals-artifacts/synthetic/trace.json",
  initial_state_hash: "sha256:" + "c".repeat(64),
  final_state_hash: "sha256:" + "d".repeat(64),
  artifact_digest: "sha256:" + "e".repeat(64),
  verification_passed: false,
};
const trace = {
  trial_id: trialId,
  tool_trace: [
    { sequence_no: 2, call_id: "call-2", tool_name: "refund.lookup_order", status: "succeeded" },
    { sequence_no: 1, call_id: "call-1", tool_name: "refund.issue_refund", status: "error" },
  ],
  fault_events: [{
    call_id: "call-1", tool_name: "refund.issue_refund",
    phase: "after_commit_before_response", fault_type: "timeout", applied: true,
  }],
  verification: {
    passed: false, critical_failures: ["Duplicate refund"], noncritical_failures: [],
    permission_violations: [], schema_violations: [], completion_verified: false,
  },
};
function decision(status = "BLOCK") {
  return {
    id: "22222222-2222-4222-8222-222222222222", campaign_id: "campaign-1",
    manifest_digest: manifestDigest, policy_hash: policyHash,
    status, reason: "Verified critical violation",
    coverage: { planned_trials: 60, valid_trials: 59, invalid_trials: 1 },
    counts_and_bounds: { critical_failures: 1, noncritical_failures: 2, upper_bound_95: 0.12 },
    signer: "synthetic-signer", signature: "synthetic-signature",
    expires_at: "2030-01-01T00:00:00Z", exception_refs: [],
  };
}

test("failure timeline follows recorded sequence and preserves original trace", async () => {
  const { failureExplorerView } = await reports();
  const original = structuredClone(trace);
  const view = failureExplorerView({ evidence, trace });
  assert.deepEqual(view.timeline.map((event) => event.call_id), ["call-1", "call-2"]);
  assert.deepEqual(trace, original);
});

test("applied fault is correlated with its call and records injection phase", async () => {
  const { failureExplorerView } = await reports();
  const view = failureExplorerView({ evidence, trace });
  assert.deepEqual(view.timeline[0].faults, trace.fault_events);
  assert.deepEqual(view.timeline[1].faults, []);
});

test("unapplied fault remains distinguishable from applied injection", async () => {
  const { failureExplorerView } = await reports();
  const view = failureExplorerView({
    evidence, trace: { ...trace, fault_events: [{ ...trace.fault_events[0], applied: false }] },
  });
  assert.equal(view.timeline[0].faults[0].applied, false);
});

test("explorer preserves verifier failures and exact artifact identity", async () => {
  const { failureExplorerView } = await reports();
  const view = failureExplorerView({ evidence, trace });
  assert.deepEqual(view.criticalFailures, ["Duplicate refund"]);
  assert.equal(view.artifactRef, evidence.trace_ref);
  assert.equal(view.artifactDigest, evidence.artifact_digest);
  assert.equal(view.initialStateHash, evidence.initial_state_hash);
  assert.equal(view.finalStateHash, evidence.final_state_hash);
});

test("expected and actual state are shown from supplied comparison evidence", async () => {
  const { failureExplorerView } = await reports();
  const stateComparison = { expected: { refunds: 1 }, actual: { refunds: 2 } };
  const view = failureExplorerView({ evidence, trace, stateComparison });
  assert.deepEqual(view.stateComparison, stateComparison);
});

test("missing state comparison stays unknown", async () => {
  const { failureExplorerView } = await reports();
  assert.equal(failureExplorerView({ evidence, trace }).stateComparison, null);
});

test("missing trace has an explicit unavailable state", async () => {
  const { failureExplorerView } = await reports();
  const view = failureExplorerView({ evidence, trace: null });
  assert.equal(view.traceAvailable, false);
  assert.deepEqual(view.timeline, []);
});

test("mismatched trial trace is rejected", async () => {
  const { failureExplorerView } = await reports();
  assert.throws(() => failureExplorerView({ evidence, trace: { ...trace, trial_id: "other-trial" } }));
});

test("reproduction command selects recorded replay for the exact trial", async () => {
  const { reproduceCommand } = await reports();
  assert.equal(reproduceCommand(trialId), "evals replay " + trialId + " --mode recorded_tool_replay");
});

for (const id of ["", "../trial", "trial; echo injected", "not-a-uuid"]) {
  test("invalid reproduction trial ID is rejected — " + JSON.stringify(id), async () => {
    const { reproduceCommand } = await reports();
    assert.throws(() => reproduceCommand(id));
  });
}

for (const status of ["PASS", "BLOCK", "INSUFFICIENT EVIDENCE"]) {
  test("report preserves decision outcome " + status, async () => {
    const { releaseReportView } = await reports();
    const source = decision(status);
    const view = releaseReportView({ decision: source });
    assert.equal(view.status, status);
    assert.equal(view.reason, source.reason);
    assert.equal(view.manifestDigest, manifestDigest);
    assert.equal(view.policyHash, policyHash);
    assert.deepEqual(view.coverage, source.coverage);
    assert.deepEqual(view.countsAndBounds, source.counts_and_bounds);
  });
}

test("stratum bounds preserve server-provided sample counts and limits", async () => {
  const { releaseReportView } = await reports();
  const strata = [
    { stratum: "refund", valid_trials: 30, invalid_trials: 1, upper_bound_95: 0.15 },
    { stratum: "crm", valid_trials: 29, invalid_trials: 0, upper_bound_95: 0.1 },
  ];
  const view = releaseReportView({ decision: decision(), strata });
  assert.deepEqual(view.strata, strata);
});

test("aggregate bounds cannot substitute for missing stratum bounds", async () => {
  const { releaseReportView } = await reports();
  assert.equal(releaseReportView({ decision: decision() }).strata, null);
});

test("report retains limitations and approvals in supplied order", async () => {
  const { releaseReportView } = await reports();
  const limitations = ["Bounds describe the tested distribution", "One invalid trial excluded"];
  const approvals = [
    { reviewer_id: "reviewer-1", contract_version: 1, approved_at: "2026-01-01T00:00:00Z" },
    { reviewer_id: "reviewer-2", contract_version: 2, approved_at: "2026-02-01T00:00:00Z" },
  ];
  const view = releaseReportView({ decision: decision(), limitations, approvals });
  assert.deepEqual(view.limitations, limitations);
  assert.deepEqual(view.approvals, approvals);
});

test("waiver history preserves a BLOCK outcome", async () => {
  const { releaseReportView } = await reports();
  const waivers = [{ waiver_id: "waiver-1", approved_by: "reviewer-1", reason: "Synthetic exception" }];
  const view = releaseReportView({ decision: decision(), waivers });
  assert.equal(view.status, "BLOCK");
  assert.deepEqual(view.waivers, waivers);
});

test("unavailable audit history stays unknown", async () => {
  const { releaseReportView } = await reports();
  const view = releaseReportView({ decision: decision() });
  assert.equal(view.approvals, null);
  assert.equal(view.waivers, null);
});

test("report view retains signer and expiry without asserting client verification", async () => {
  const { releaseReportView } = await reports();
  const source = decision();
  const view = releaseReportView({ decision: source });
  assert.equal(view.signer, source.signer);
  assert.equal(view.expiresAt, source.expires_at);
});

test("report projection preserves original decision and evidence", async () => {
  const { releaseReportView } = await reports();
  const source = decision();
  const before = structuredClone(source);
  releaseReportView({ decision: source, limitations: ["Synthetic limitation"] });
  assert.deepEqual(source, before);
});
