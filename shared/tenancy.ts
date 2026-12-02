/**
 * @file tenancy.ts
 * @description Tenant-scoping and idempotency key validation primitives for shared TypeScript contracts.
 * @module shared/tenancy
 */

import { z } from "zod";

export const MAX_IDEMPOTENCY_KEY_LENGTH = 128;

export const TenantContextSchema = z
  .object({
    tenant_id: z.string().uuid(),
    actor_id: z.string().uuid(),
  })
  .strict();

export type TenantContext = z.infer<typeof TenantContextSchema>;

/**
 * Verify that the resource belongs to the authenticated context's tenant.
 */
export function assertTenantScope(
  ctx: TenantContext,
  resourceTenantId: string
): void {
  if (ctx.tenant_id !== resourceTenantId) {
    throw new Error("Cross-tenant resource access denied");
  }
}

/**
 * Validate that an idempotency key is non-empty and within 128 characters.
 */
export function validateIdempotencyKey(key: string): string {
  if (typeof key !== "string" || key.trim().length === 0) {
    throw new Error("Idempotency key must be a non-empty string");
  }
  if (key.length > MAX_IDEMPOTENCY_KEY_LENGTH) {
    throw new Error(
      `Idempotency key must not exceed ${MAX_IDEMPOTENCY_KEY_LENGTH} characters`
    );
  }
  return key;
}
