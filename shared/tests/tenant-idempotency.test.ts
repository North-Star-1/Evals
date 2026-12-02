/**
 * @file tenant-idempotency.test.ts
 * @description Tenant-scoping and idempotency key tests for shared TypeScript contracts.
 * @module shared/tests
 */

import { describe, expect, it } from "bun:test";
import {
  assertTenantScope,
  TenantContextSchema,
  validateIdempotencyKey,
} from "../tenancy";

const TENANT_A = "11111111-1111-4111-8111-111111111111";
const TENANT_B = "22222222-2222-4222-8222-222222222222";
const ACTOR_ID = "33333333-3333-4333-8333-333333333333";

describe("Tenant scoping & idempotency primitives", () => {
  it("validates strict TenantContext", () => {
    const parsed = TenantContextSchema.parse({
      tenant_id: TENANT_A,
      actor_id: ACTOR_ID,
    });
    expect(parsed.tenant_id).toBe(TENANT_A);

    expect(
      TenantContextSchema.safeParse({
        tenant_id: TENANT_A,
        actor_id: ACTOR_ID,
        extra: "forbidden",
      }).success
    ).toBe(false);
  });

  it("enforces tenant isolation", () => {
    const ctx = { tenant_id: TENANT_A, actor_id: ACTOR_ID };
    expect(() => assertTenantScope(ctx, TENANT_A)).not.toThrow();
    expect(() => assertTenantScope(ctx, TENANT_B)).toThrow();
  });

  it("validates idempotency key bounds", () => {
    expect(validateIdempotencyKey("idem-001")).toBe("idem-001");
    expect(() => validateIdempotencyKey("")).toThrow();
    expect(() => validateIdempotencyKey("a".repeat(129))).toThrow();
  });
});
