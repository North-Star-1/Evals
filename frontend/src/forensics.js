/** Display only capabilities and evidence returned by the trusted server. */
export function forensicsWorkspaceView({ capabilities, capture, intervention }) {
  const activationsAvailable = capabilities?.mode === "white_box"
    && capabilities.allowed_signals.includes("activations");
  return structuredClone({
    mode: capabilities?.mode ?? null,
    activationsAvailable,
    interventionEnabled: activationsAvailable && capabilities.can_intervene === true,
    modelRevision: capture?.model_revision ?? intervention?.model_revision ?? null,
    summaries: capture?.summaries ?? null,
    meanEffect: intervention?.mean_effect ?? null,
    counterexampleSeeds: intervention?.counterexample_seeds ?? null,
    limitations: intervention?.limitations ?? null,
  });
}
