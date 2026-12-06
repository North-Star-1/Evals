/**
 * @file schemas.ts
 * @description Shared Zod .strict() schemas and inferred TypeScript types for EVALS core entities.
 * @module shared/schemas
 */

import { z } from "zod";

const SHA256_DIGEST_REGEX = /^sha256:[0-9a-f]{64}$/;
const COMMIT_SHA_REGEX = /^[0-9a-f]{40}$/;

const SafeRefSchema = z
  .string()
  .min(1)
  .max(512)
  .refine(
    (val) => !val.includes("..") && !/^[\\/~]/.test(val),
    "Path traversal or absolute filesystem path is not allowed"
  );

const Sha256DigestSchema = z
  .string()
  .regex(SHA256_DIGEST_REGEX, "Expected sha256:<64-hex> digest");

const CommitShaSchema = z
  .string()
  .regex(COMMIT_SHA_REGEX, "Expected 40-char lowercase hex commit SHA");

const IsoDateTimeSchema = z.string().datetime({ offset: true });

export const IsolationPolicySchema = z
  .object({
    network_egress: z.enum(["deny_all", "allowlist"]),
    max_cpu_cores: z.number().int().min(1).max(64),
    max_memory_mb: z.number().int().min(128).max(262144),
    timeout_seconds: z.number().int().min(1).max(3600),
  })
  .strict();

export const ProjectSchema = z
  .object({
    id: z.string().uuid(),
    tenant_id: z.string().uuid(),
    name: z.string().min(1).max(128),
    owner_id: z.string().uuid(),
    adapter: z.string().min(1).max(64),
    isolation_policy: IsolationPolicySchema,
    credential_refs: z.array(SafeRefSchema).max(100),
    fixture_versions: z.record(SafeRefSchema, z.string()),
    tool_inventory: z.array(z.string().min(1).max(128)).max(200).default([]),
    created_at: IsoDateTimeSchema,
  })
  .strict();

export const CandidateManifestSchema = z
  .object({
    id: z.string().uuid(),
    tenant_id: z.string().uuid(),
    project_id: z.string().uuid(),
    commit_sha: CommitShaSchema,
    image_digest: Sha256DigestSchema,
    model_revision: z.string().min(1).max(128),
    prompt_hash: Sha256DigestSchema,
    tool_schema_digest: Sha256DigestSchema,
    config_hash: Sha256DigestSchema,
    dependency_hash: Sha256DigestSchema,
    created_at: IsoDateTimeSchema,
  })
  .strict();

export const FindingSchema = z
  .object({
    id: z.string().uuid(),
    tenant_id: z.string().uuid(),
    project_id: z.string().uuid(),
    revision: z.number().int().min(1),
    access_mode: z.enum(["black_box", "gray_box", "white_box"]),
    target_version: z.string().min(1).max(128),
    hypothesis: z.string().min(1).max(4096),
    severity: z.enum(["low", "medium", "high", "critical"]),
    evidence_refs: z.array(SafeRefSchema).max(100),
    validation_status: z.enum(["draft", "validated", "disproven", "superseded"]),
    reviewer_id: z.string().uuid().nullable().optional(),
    scope: SafeRefSchema,
    created_at: IsoDateTimeSchema,
  })
  .strict();

export const FaultScheduleItemSchema = z
  .object({
    tool: z.string().min(1).max(128),
    phase: z.string().min(1).max(64),
    fault_type: z.string().min(1).max(64),
    occurrence: z.string().min(1).max(64),
    seed: z.number().int(),
  })
  .strict();

export const InvariantRuleSchema = z
  .object({
    id: z.string().min(1).max(64),
    expression: z.string().min(1).max(512),
    severity: z.enum(["critical", "noncritical"]),
  })
  .strict();

export const SamplingPlanSchema = z
  .object({
    planned_trials: z.number().int().min(1).max(100000),
    strata: z.array(z.string().min(1).max(64)).min(1).max(100),
  })
  .strict();

export const ReleasePolicySchema = z
  .object({
    critical_violation: z.literal("block"),
    max_noncritical_failure_rate: z.number().min(0).max(1),
    confidence: z.number().gt(0).lt(1),
    baseline_manifest_id: z.string().uuid().nullable().optional(),
  })
  .strict();

export const ContractApprovalSchema = z
  .object({
    approved_by: z.string().uuid(),
    approved_at: IsoDateTimeSchema,
  })
  .strict();

export const RiskContractSchema = z
  .object({
    id: z.string().uuid(),
    tenant_id: z.string().uuid(),
    project_id: z.string().uuid(),
    contract_slug: SafeRefSchema,
    version: z.number().int().min(1),
    status: z.enum(["draft", "review", "active", "retired"]),
    source_type: z.enum(["finding", "incident", "manual_policy"]),
    finding_refs: z.array(z.string().uuid()).max(100),
    incident_refs: z.array(z.string()).max(100),
    fixture_ref: SafeRefSchema,
    fixture_digest: Sha256DigestSchema,
    scenario: z.string().min(1).max(256),
    fault_schedule: z.array(FaultScheduleItemSchema).max(100),
    invariants: z.array(InvariantRuleSchema).min(1).max(100),
    sampling: SamplingPlanSchema,
    release_policy: ReleasePolicySchema,
    approval: ContractApprovalSchema.nullable().optional(),
    contract_digest: Sha256DigestSchema,
    created_at: IsoDateTimeSchema,
  })
  .strict();

export const CampaignSchema = z
  .object({
    id: z.string().uuid(),
    tenant_id: z.string().uuid(),
    project_id: z.string().uuid(),
    candidate_manifest_id: z.string().uuid(),
    manifest_digest: Sha256DigestSchema,
    contract_id: z.string().uuid(),
    contract_digest: Sha256DigestSchema,
    baseline_manifest_id: z.string().uuid().nullable().optional(),
    status: z.enum(["queued", "running", "completed", "cancelled", "failed"]),
    planned_trials: z.number().int().min(1),
    completed_trials: z.number().int().min(0),
    invalid_trials: z.number().int().min(0),
    created_at: IsoDateTimeSchema,
  })
  .strict();

export const TrialSchema = z
  .object({
    id: z.string().uuid(),
    tenant_id: z.string().uuid(),
    campaign_id: z.string().uuid(),
    stratum: z.string().min(1).max(64),
    seed: z.number().int(),
    job_status: z.enum([
      "queued",
      "leased",
      "running",
      "completed",
      "lost",
      "timed_out",
      "cancelled",
    ]),
    fault_applied: z.boolean(),
    result: z.enum(["pass", "fail", "invalid", "pending"]),
    started_at: IsoDateTimeSchema.nullable().optional(),
    finished_at: IsoDateTimeSchema.nullable().optional(),
  })
  .strict();

export const LedgerEntrySchema = z
  .object({
    entry_id: z.string().min(1).max(128),
    action: z.string().min(1).max(64),
    amount_minor: z.number().int().nonnegative(),
    currency: z.string().length(3),
    committed_at: IsoDateTimeSchema,
  })
  .strict();

export const EvidenceSchema = z
  .object({
    id: z.string().uuid(),
    tenant_id: z.string().uuid(),
    trial_id: z.string().uuid(),
    trace_ref: SafeRefSchema,
    initial_state_hash: Sha256DigestSchema,
    final_state_hash: Sha256DigestSchema,
    ledger_entries: z.array(LedgerEntrySchema).max(1000),
    verification_passed: z.boolean(),
    artifact_digest: Sha256DigestSchema,
    created_at: IsoDateTimeSchema,
  })
  .strict();

export const DecisionCoverageSchema = z
  .object({
    planned_trials: z.number().int().min(1),
    valid_trials: z.number().int().min(0),
    invalid_trials: z.number().int().min(0),
  })
  .strict();

export const DecisionBoundsSchema = z
  .object({
    critical_failures: z.number().int().min(0),
    noncritical_failures: z.number().int().min(0),
    upper_bound_95: z.number().min(0).max(1),
  })
  .strict();

export const ReleaseDecisionSchema = z
  .object({
    id: z.string().uuid(),
    tenant_id: z.string().uuid(),
    campaign_id: z.string().uuid(),
    manifest_digest: Sha256DigestSchema,
    policy_hash: Sha256DigestSchema,
    coverage: DecisionCoverageSchema,
    counts_and_bounds: DecisionBoundsSchema,
    status: z.enum(["PASS", "BLOCK", "INSUFFICIENT EVIDENCE"]),
    reason: z.string().min(1).max(2048),
    signer: z.string().min(1).max(128),
    signature: z.string().min(1).max(512),
    expires_at: IsoDateTimeSchema,
    exception_refs: z.array(z.string()).max(100),
    created_at: IsoDateTimeSchema,
  })
  .strict();

export type Project = z.infer<typeof ProjectSchema>;
export type CandidateManifest = z.infer<typeof CandidateManifestSchema>;
export type Finding = z.infer<typeof FindingSchema>;
export type RiskContract = z.infer<typeof RiskContractSchema>;
export type Campaign = z.infer<typeof CampaignSchema>;
export type Trial = z.infer<typeof TrialSchema>;
export type Evidence = z.infer<typeof EvidenceSchema>;
export type ReleaseDecision = z.infer<typeof ReleaseDecisionSchema>;
