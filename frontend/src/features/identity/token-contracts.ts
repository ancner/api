import { z } from 'zod';

const instant = z.iso.datetime({ offset: true });
export const tokenSchema = z.object({
  id: z.string().uuid(),
  user_id: z.string().uuid(),
  name: z.string().min(1).max(100),
  created_at: instant,
  expires_at: instant,
  created_by: z.string().uuid(),
  revoked_at: instant.nullable(),
  scopes: z.array(z.string().min(1).max(100)).min(1).max(100),
});
export const tokenPageSchema = z.object({
  items: z.array(tokenSchema).max(100),
  total: z.number().int().nonnegative(),
  page: z.number().int().positive(),
  page_size: z.number().int().min(1).max(100),
});
export const issuedTokenSchema = tokenSchema
  .extend({
    token: z.string().regex(/^apt1\.[0-9a-f-]{36}\.[A-Za-z0-9_-]{43}$/),
  })
  .refine((value) => value.token.split('.')[1] === value.id);

// ADR-016's current machine-allowed catalog has only profile.read.
// New data permissions require an approved backend contract first.
export const tokenForm = z.object({
  name: z
    .string()
    .refine(
      (value) => value.trim().length > 0 && Array.from(value).length <= 100,
      '请输入 Token 名称，最多100个字符',
    ),
  expires_in_days: z
    .number()
    .int()
    .min(1, '有效期至少1天')
    .max(90, '有效期最多90天'),
  scopes: z
    .array(z.literal('profile.read'))
    .min(1, '请明确选择最小访问权限')
    .max(1),
});
export const auditPageSchema = z.object({
  items: z
    .array(
      z.object({
        id: z.string().uuid(),
        actor_id: z.string().uuid().nullable(),
        actor_type: z.string().min(1).max(32),
        action: z.string().min(1).max(100),
        target_id: z.string().uuid().nullable(),
        outcome: z.string().min(1).max(32),
        occurred_at: instant,
        request_id: z.string().max(64).nullable(),
      }),
    )
    .max(100),
  total: z.number().int().nonnegative(),
  page: z.number().int().positive(),
  page_size: z.number().int().min(1).max(100),
});
