/**
 * @file schemas.test.ts
 * @description Zod .strict() schema validation tests for Part 1 core entities.
 * @module shared/tests
 */

import { describe, expect, it } from "bun:test";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import {
  CampaignSchema,
  CandidateManifestSchema,
  EvidenceSchema,
  FindingSchema,
  ProjectSchema,
  ReleaseDecisionSchema,
  RiskContractSchema,
  TrialSchema,
} from "../schemas";

const dataDir = resolve(import.meta.dir, "../../data/tests");
const validVectors = JSON.parse(
  readFileSync(resolve(dataDir, "part1-valid-vectors.json"), "utf-8")
);
const invalidVectors = JSON.parse(
  readFileSync(resolve(dataDir, "part1-invalid-vectors.json"), "utf-8")
);

const schemaCases = [
  ["project", ProjectSchema],
  ["candidate_manifest", CandidateManifestSchema],
  ["finding", FindingSchema],
  ["risk_contract", RiskContractSchema],
  ["campaign", CampaignSchema],
  ["trial", TrialSchema],
  ["evidence", EvidenceSchema],
  ["release_decision", ReleaseDecisionSchema],
] as const;

describe("Part 1 Zod .strict() schemas", () => {
  for (const [key, schema] of schemaCases) {
    it(`parses valid ${key} vector`, () => {
      const parsed = schema.parse(validVectors[key]);
      expect(parsed.tenant_id).toBe(validVectors.tenant_id);
    });

    it(`rejects unknown extra fields on ${key} (.strict())`, () => {
      const payload = {
        ...validVectors[key],
        ...invalidVectors.extra_field_injection,
      };
      const result = schema.safeParse(payload);
      expect(result.success).toBe(false);
    });
  }

  it("rejects invalid commit_sha and sha256 digest on CandidateManifest", () => {
    expect(
      CandidateManifestSchema.safeParse({
        ...validVectors.candidate_manifest,
        commit_sha: invalidVectors.invalid_commit_sha,
      }).success
    ).toBe(false);

    expect(
      CandidateManifestSchema.safeParse({
        ...validVectors.candidate_manifest,
        image_digest: invalidVectors.invalid_sha256_digest,
      }).success
    ).toBe(false);
  });

  it("rejects invalid access_mode and zero revision on Finding", () => {
    expect(
      FindingSchema.safeParse({
        ...validVectors.finding,
        access_mode: invalidVectors.invalid_access_mode,
      }).success
    ).toBe(false);

    expect(
      FindingSchema.safeParse({
        ...validVectors.finding,
        revision: 0,
      }).success
    ).toBe(false);
  });

  it("rejects invalid lifecycle status on RiskContract", () => {
    expect(
      RiskContractSchema.safeParse({
        ...validVectors.risk_contract,
        status: invalidVectors.invalid_contract_status,
      }).success
    ).toBe(false);
  });

  it("rejects negative or float minor amounts on Evidence ledger", () => {
    const base = validVectors.evidence;
    const entry = base.ledger_entries[0];

    expect(
      EvidenceSchema.safeParse({
        ...base,
        ledger_entries: [
          { ...entry, amount_minor: invalidVectors.negative_minor_amount },
        ],
      }).success
    ).toBe(false);

    expect(
      EvidenceSchema.safeParse({
        ...base,
        ledger_entries: [
          { ...entry, amount_minor: invalidVectors.float_minor_amount },
        ],
      }).success
    ).toBe(false);
  });

  it("rejects invalid ReleaseDecision status", () => {
    expect(
      ReleaseDecisionSchema.safeParse({
        ...validVectors.release_decision,
        status: invalidVectors.invalid_decision_status,
      }).success
    ).toBe(false);
  });
});
