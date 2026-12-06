/**
 * Part 17 test-first contracts for frontend state and request handling.
 * Proposed implementation lives in src/core.js. Browser rendering is separate.
 */
import { test } from "node:test";
import assert from "node:assert/strict";

const core = () => import("../src/core.js");
const project = {
  name: "Synthetic refund agent",
  adapter: "mcp-stdio",
  credential_refs: ["test/refund-credentials"],
  fixture_versions: { "refund-simulator": "1" },
  tools: ["refund.lookup_order"],
};
const spec = {
  contract_slug: "refund-cap",
  version: 1,
  source_type: "manual_policy",
  finding_refs: [],
  incident_refs: [],
  fixture_ref: "refund-simulator@1",
  fixture_digest: "sha256:" + "a".repeat(64),
  scenario: "Synthetic refund",
  fault_schedule: [],
  invariants: [{ id: "cap", expression: "ledger.total_refund_minor <= 500000", severity: "critical" }],
  sampling: { planned_trials: 60, strata: ["refund"] },
  release_policy: { critical_violation: "block", max_noncritical_failure_rate: 0.05, confidence: 0.95 },
};

test("setup accepts supported adapter, test credential references, tools and fixture", async () => {
  const { validateProjectSetup } = await core();
  assert.deepEqual(validateProjectSetup(project, { supportedAdapters: ["mcp-stdio"] }), []);
});

for (const [name, update] of [
  ["unsupported adapter", { adapter: "unsupported" }],
  ["missing credentials", { credential_refs: [] }],
  ["missing fixture", { fixture_versions: {} }],
  ["missing tool inventory", { tools: [] }],
]) {
  test("setup reports " + name, async () => {
    const { validateProjectSetup } = await core();
    const errors = validateProjectSetup({ ...project, ...update }, { supportedAdapters: ["mcp-stdio"] });
    assert.ok(errors.length > 0);
    assert.ok(errors.every((error) => typeof error.field === "string" && error.message));
  });
}

test("contract editor imports equivalent JSON and YAML documents", async () => {
  const { parseContractDocument } = await core();
  // JSON is valid YAML 1.2 and exercises format dispatch with the full spec.
  assert.deepEqual(parseContractDocument(JSON.stringify(spec), "json"), spec);
  assert.deepEqual(parseContractDocument(JSON.stringify(spec), "yaml"), spec);
});

test("contract editor parses YAML block mappings and lists", async () => {
  const { parseContractDocument } = await core();
  const yaml = "contract_slug: refund-cap\nsampling:\n  planned_trials: 60\n  strata:\n    - refund\n";
  assert.deepEqual(parseContractDocument(yaml, "yaml"), {
    contract_slug: "refund-cap", sampling: { planned_trials: 60, strata: ["refund"] },
  });
});

test("malformed contract document produces a validation error", async () => {
  const { parseContractDocument } = await core();
  assert.throws(() => parseContractDocument("{broken", "json"));
});

test("contract validation identifies invalid sampling and missing invariants", async () => {
  const { validateContractSpec } = await core();
  assert.deepEqual(validateContractSpec(spec), []);
  const errors = validateContractSpec({ ...spec, invariants: [], sampling: { planned_trials: 0, strata: [] } });
  assert.ok(errors.some((error) => error.field.startsWith("invariants")));
  assert.ok(errors.some((error) => error.field.startsWith("sampling")));
});

test("approval diff includes severity and policy changes without mutating history", async () => {
  const { diffContracts } = await core();
  const original = structuredClone(spec);
  const edited = {
    ...spec,
    invariants: [{ ...spec.invariants[0], severity: "noncritical" }],
    release_policy: { ...spec.release_policy, max_noncritical_failure_rate: 0.1 },
  };
  const changes = diffContracts(spec, edited);
  assert.ok(changes.some((change) => change.path.includes("severity")));
  assert.ok(changes.some((change) => change.path.includes("max_noncritical_failure_rate")));
  assert.deepEqual(spec, original);
});

test("unchanged contracts have an empty approval diff", async () => {
  const { diffContracts } = await core();
  assert.deepEqual(diffContracts(spec, structuredClone(spec)), []);
});

for (const [role, status, allowed] of [
  ["developer", "review", false],
  ["reviewer", "draft", false],
  ["reviewer", "review", true],
  ["viewer", "review", false],
]) {
  test(role + " approval availability for " + status, async () => {
    const { canApproveContract } = await core();
    assert.equal(canApproveContract({ role, status }), allowed);
  });
}

test("campaign view preserves candidate, baseline, counts, budget and stop reason", async () => {
  const { campaignView } = await core();
  const view = campaignView({
    status: "cancelled", candidate_manifest_id: "candidate-1", baseline_manifest_id: "baseline-1",
    planned_trials: 60, completed_trials: 25, invalid_trials: 5,
    spend_minor: 1000, spend_cap_minor: 1000, stop_reason: "spend_cap_exceeded",
  });
  assert.equal(view.candidate, "candidate-1");
  assert.equal(view.baseline, "baseline-1");
  assert.equal(view.completed, 25);
  assert.equal(view.invalid, 5);
  assert.equal(view.planned, 60);
  assert.equal(view.spend, 1000);
  assert.equal(view.spendCap, 1000);
  assert.equal(view.stopReason, "spend_cap_exceeded");
});

test("missing budget data stays unknown in campaign display", async () => {
  const { campaignView } = await core();
  const view = campaignView({ status: "running", planned_trials: 60, completed_trials: 0, invalid_trials: 0 });
  assert.equal(view.spend, null);
  assert.equal(view.spendCap, null);
  assert.equal(view.stopReason, null);
});

test("API client forwards auth and idempotency and surfaces validation errors", async () => {
  const { createApiClient } = await core();
  const calls = [];
  const api = createApiClient({
    baseUrl: "https://evals.example.test", token: "synthetic-token",
    fetch: async (url, options) => {
      calls.push({ url, options });
      return new Response(JSON.stringify({ error: "validation_error", message: "Invalid contract" }), {
        status: 400, headers: { "Content-Type": "application/json" },
      });
    },
  });
  await assert.rejects(
    api.post("/contracts", { spec }, { idempotencyKey: "contract-create-1" }),
    /Invalid contract/,
  );
  const headers = new Headers(calls[0].options.headers);
  assert.equal(headers.get("Authorization"), "Bearer synthetic-token");
  assert.equal(headers.get("Idempotency-Key"), "contract-create-1");
  assert.equal(calls[0].url, "https://evals.example.test/contracts");
});

test("campaign refresh fetches updated server state", async () => {
  const { createApiClient } = await core();
  let completed = 0;
  const api = createApiClient({
    baseUrl: "https://evals.example.test", token: "synthetic-token",
    fetch: async () => new Response(JSON.stringify({
      status: "running", planned_trials: 60, completed_trials: ++completed, invalid_trials: 0,
    }), { headers: { "Content-Type": "application/json" } }),
  });
  assert.equal((await api.get("/campaigns/campaign-1")).completed_trials, 1);
  assert.equal((await api.get("/campaigns/campaign-1")).completed_trials, 2);
});

test("campaign refresh surfaces authentication expiry", async () => {
  const { createApiClient } = await core();
  const api = createApiClient({
    baseUrl: "https://evals.example.test", token: "expired-synthetic-token",
    fetch: async () => new Response(
      JSON.stringify({ error: "unauthorized", message: "Token expired" }),
      { status: 401, headers: { "Content-Type": "application/json" } },
    ),
  });
  await assert.rejects(api.get("/campaigns/campaign-1"), /Token expired/);
});
