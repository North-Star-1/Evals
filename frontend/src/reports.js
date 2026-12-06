/** Projections of server-verified explorer and release-report data. */
export function failureExplorerView({ evidence, trace, stateComparison = null }) {
  if (!evidence) throw new Error("Evidence is required");
  if (trace && trace.trial_id !== evidence.trial_id) throw new Error("Trace trial identity mismatch");
  const faults = trace?.fault_events ?? [];
  return {
    traceAvailable: trace != null,
    timeline: [...(trace?.tool_trace ?? [])]
      .sort((a, b) => a.sequence_no - b.sequence_no)
      .map((event) => ({ ...structuredClone(event),
        faults: structuredClone(faults.filter((fault) => fault.call_id === event.call_id)) })),
    criticalFailures: structuredClone(trace?.verification?.critical_failures ?? []),
    noncriticalFailures: structuredClone(trace?.verification?.noncritical_failures ?? []),
    permissionViolations: structuredClone(trace?.verification?.permission_violations ?? []),
    schemaViolations: structuredClone(trace?.verification?.schema_violations ?? []),
    stateComparison: structuredClone(stateComparison),
    artifactRef: evidence.trace_ref, artifactDigest: evidence.artifact_digest,
    initialStateHash: evidence.initial_state_hash, finalStateHash: evidence.final_state_hash,
    verificationPassed: evidence.verification_passed,
  };
}

export function reproduceCommand(trialId) {
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(trialId)) {
    throw new Error("Expected a trial UUID");
  }
  return "evals replay " + trialId + " --mode recorded_tool_replay";
}

export function releaseReportView({ decision, strata = null, limitations = null, approvals = null, waivers = null }) {
  if (!["PASS", "BLOCK", "INSUFFICIENT EVIDENCE"].includes(decision?.status)) {
    throw new Error("Unknown release decision");
  }
  return structuredClone({
    status: decision.status, reason: decision.reason,
    manifestDigest: decision.manifest_digest, policyHash: decision.policy_hash,
    coverage: decision.coverage, countsAndBounds: decision.counts_and_bounds,
    signer: decision.signer, expiresAt: decision.expires_at,
    strata, limitations, approvals, waivers,
  });
}
