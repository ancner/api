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
  revealable: z.boolean().default(false),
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

// ADR-022/023 scopes are explicit grants, never upgrades of existing tokens.
export const tokenScopes = {
  'profile.read': '读取自身资料',
  'device.heartbeat': '上报此设备心跳（仅观测）',
  'task.read': '核对此设备的任务',
  'task.payload.read': '读取此设备任务原文（敏感内容）',
  'task.pull': '拉取指定给此设备的任务',
  'task.execute': '确认任务开始与回报结果',
  'data.type.read': '读取安全数据类型目录',
  'data.submit': '提交自身数据',
  'data.read': '查询自身数据元信息',
  'data.payload.read': '读取自身数据原文（敏感内容）',
  'data.claim': '领取数据（从“未使用”中取）',
  'data.claim.read': '查询自身领取记录与核对结果',
  'data.claim.payload.read': '读取自身领取原文（敏感内容）',
} as const;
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
    .array(
      z.enum([
        'profile.read',
        'device.heartbeat',
        'task.read',
        'task.payload.read',
        'task.pull',
        'task.execute',
        'data.type.read',
        'data.submit',
        'data.read',
        'data.payload.read',
        'data.claim',
        'data.claim.read',
        'data.claim.payload.read',
      ]),
    )
    .min(1, '请明确选择最小访问权限')
    .max(13)
    .refine((values) => new Set(values).size === values.length, '权限不得重复'),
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
