import { parseDocument } from "yaml";

export function validateProjectSetup(project, { supportedAdapters }) {
  const errors = [];
  const requireValue = (field, valid, message) => { if (!valid) errors.push({ field, message }); };
  requireValue("name", project.name?.trim(), "Enter a project name");
  requireValue("adapter", supportedAdapters.includes(project.adapter), "Select a supported adapter");
  requireValue("credential_refs", project.credential_refs?.length, "Add test credential references");
  requireValue("fixture_versions", Object.keys(project.fixture_versions ?? {}).length, "Add a fixture version");
  requireValue("tools", project.tools?.length, "Add the allowed tool inventory");
  return errors;
}

export function parseContractDocument(text, format) {
  if (format === "json") return JSON.parse(text);
  if (format !== "yaml") throw new Error("Unsupported contract format");
  const document = parseDocument(text);
  if (document.errors.length) throw new Error(document.errors[0].message);
  return document.toJS({ maxAliasCount: 100 });
}

export function validateContractSpec(spec) {
  const errors = [];
  const requireValue = (field, valid, message) => { if (!valid) errors.push({ field, message }); };
  if (!spec || typeof spec !== "object" || Array.isArray(spec)) return [{ field: "spec", message: "Expected a contract object" }];
  for (const field of ["contract_slug", "fixture_ref", "scenario"]) {
    requireValue(field, typeof spec[field] === "string" && spec[field].trim(), "Required text");
  }
  requireValue("fixture_digest", /^sha256:[a-f0-9]{64}$/.test(spec.fixture_digest ?? ""), "Expected a SHA-256 fixture digest");
  requireValue("invariants", Array.isArray(spec.invariants) && spec.invariants.length, "Add at least one invariant");
  requireValue("sampling.planned_trials", Number.isInteger(spec.sampling?.planned_trials) && spec.sampling.planned_trials > 0, "Enter a positive trial count");
  requireValue("sampling.strata", Array.isArray(spec.sampling?.strata) && spec.sampling.strata.length, "Add risk strata");
  requireValue("release_policy", spec.release_policy?.critical_violation === "block", "Critical violations must block");
  return errors;
}

export function diffContracts(before, after, path = "") {
  if (Object.is(before, after)) return [];
  if (before && after && typeof before === "object" && typeof after === "object") {
    return [...new Set([...Object.keys(before), ...Object.keys(after)])].flatMap((key) =>
      diffContracts(before[key], after[key], path ? path + "." + key : key));
  }
  return [{ path, before, after }];
}

export function canApproveContract({ role, status }) {
  return ["reviewer", "admin"].includes(role) && status === "review";
}

export function campaignView(campaign) {
  return {
    status: campaign.status, candidate: campaign.candidate_manifest_id ?? null,
    baseline: campaign.baseline_manifest_id ?? null, planned: campaign.planned_trials,
    completed: campaign.completed_trials, invalid: campaign.invalid_trials,
    spend: campaign.spend_minor ?? null, spendCap: campaign.spend_cap_minor ?? null,
    stopReason: campaign.stop_reason ?? null,
  };
}

export function createApiClient({ baseUrl = "", token, fetch: fetcher = globalThis.fetch }) {
  async function request(method, path, body, { idempotencyKey, download = false } = {}) {
    if (!path.startsWith("/") || path.startsWith("//")) throw new Error("Expected a relative API path");
    const headers = { Authorization: "Bearer " + token };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (method === "POST") headers["Idempotency-Key"] = idempotencyKey ?? crypto.randomUUID();
    const response = await fetcher(baseUrl.replace(/\/$/, "") + path, {
      method, headers, body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store", redirect: "error",
    });
    if (response.ok && download) return response.blob();
    let data;
    try { data = await response.json(); }
    catch { throw new Error("Unexpected response from the EVALS API (" + response.status + "). Check the API address."); }
    if (!response.ok) {
      const error = new Error(data.message ?? (typeof data.detail === "string" ? data.detail : "Request failed (" + response.status + ")"));
      error.details = data.details;
      error.status = response.status;
      throw error;
    }
    return data;
  }
  return {
    get: (path) => request("GET", path),
    post: (path, body, options) => request("POST", path, body, options),
    download: (path) => request("GET", path, undefined, { download: true }),
  };
}
