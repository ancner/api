import { z } from 'zod';
import { ApiError } from '@/lib/http';

export { allows } from './permissions';
const uuid = z.string().uuid();
const instant = z.iso.datetime({ offset: true });
const scalar = z.union([
  z.string(),
  z.number().finite(),
  z.boolean(),
  z.null(),
]);
export const recordSchema = z.object({
  id: uuid,
  type_id: uuid,
  owner_id: uuid,
  submission_id: z.uuidv4(),
  created_at: instant,
  projection: z
    .record(z.string().regex(/^[a-z][a-z0-9_]{0,63}$/), scalar)
    .refine((v) => Object.keys(v).length <= 8),
});
export type DataRecord = z.infer<typeof recordSchema>;
export const definitionSchema = z.object({
  mode: z.enum(['content', 'fields']),
  scope: z.enum(['owner', 'type']),
  canonical_version: z.literal('jcs-1'),
  pointers: z.array(z.string()).max(8),
  fields: z
    .array(
      z.object({
        pointer: z.string(),
        kinds: z
          .array(
            z.enum(['null', 'boolean', 'number', 'string', 'array', 'object']),
          )
          .min(1)
          .max(6),
        required: z.boolean(),
        min_length: z.number().int().nonnegative(),
        max_length: z.number().int().nonnegative(),
      }),
    )
    .max(32),
  projections: z
    .array(
      z.object({
        code: z.string(),
        pointer: z.string(),
        low_sensitivity: z.literal(true),
      }),
    )
    .max(8),
});
export const typeSchema = z
  .object({
    id: uuid,
    code: z.string().regex(/^[a-z][a-z0-9_-]{2,63}$/),
    name: z
      .string()
      .refine((v) => Array.from(v).length >= 1 && Array.from(v).length <= 100),
    status: z.enum(['draft', 'active', 'paused']),
    revision: z.number().int().positive(),
    definition: definitionSchema,
    created_at: instant,
    updated_at: instant,
    frozen_at: instant.nullable(),
  })
  .refine((v) => (v.status === 'draft') === (v.frozen_at === null));
export type DataType = z.infer<typeof typeSchema>;
function page<T extends z.ZodType>(item: T) {
  return z.object({
    items: z.array(item).max(100),
    total: z.number().int().nonnegative(),
    page: z.number().int().positive(),
    page_size: z.number().int().min(1).max(100),
  });
}
export const recordPageSchema = page(recordSchema);
export const typePageSchema = page(typeSchema);
export const recordFiltersSchema = z
  .object({
    type_id: uuid.optional(),
    owner_id: uuid.optional(),
    submission_id: z.uuidv4().optional(),
    created_from: instant.optional(),
    created_to: instant.optional(),
  })
  .refine(
    (v) =>
      !v.created_from ||
      !v.created_to ||
      Date.parse(v.created_from) < Date.parse(v.created_to),
  );
export function jsonObject(text: string): boolean {
  if (text.length > 65536) return false;
  try {
    const value: unknown = JSON.parse(text);
    return value !== null && typeof value === 'object' && !Array.isArray(value);
  } catch {
    return false;
  }
}
// Preserve raw JSON: parsing/re-encoding would erase duplicate keys or numeric spelling.
export function rawEnvelope(
  metadata: Record<string, string | number>,
  field: 'payload' | 'definition',
  text: string,
) {
  if (text.length > 65536) throw new ApiError(413, 'PAYLOAD_TOO_LARGE');
  const body =
    JSON.stringify(metadata).slice(0, -1) +
    ',' +
    JSON.stringify(field) +
    ':' +
    text +
    '}';
  if (new TextEncoder().encode(body).length > 65536)
    throw new ApiError(413, 'PAYLOAD_TOO_LARGE');
  if (!jsonObject(text)) throw new ApiError(422, 'VALIDATION_FAILED');
  return body;
}
export function validText(value: string) {
  if (value.includes('\u0000')) return false;
  for (let i = 0; i < value.length; i++) {
    const unit = value.charCodeAt(i);
    if (unit >= 0xd800 && unit <= 0xdbff) {
      const next = value.charCodeAt(++i);
      if (!(next >= 0xdc00 && next <= 0xdfff)) return false;
    } else if (unit >= 0xdc00 && unit <= 0xdfff) return false;
  }
  return true;
}
export const payloadSchema = z.unknown().refine((value) => {
  if (value === null || typeof value !== 'object' || Array.isArray(value))
    return false;
  const stack: [unknown, number][] = [[value, 1]];
  let nodes = 0;
  while (stack.length) {
    const [node, depth] = stack.pop()!;
    if (++nodes > 10000 || depth > 20) return false;
    if (node !== null && typeof node === 'object') {
      if (
        !Array.isArray(node) &&
        Object.getPrototypeOf(node) !== Object.prototype &&
        Object.getPrototypeOf(node) !== null
      )
        return false;
      if (Object.keys(node).some((key) => !validText(key))) return false;
      for (const entry of Object.values(node)) stack.push([entry, depth + 1]);
    } else if (
      !['string', 'number', 'boolean'].includes(typeof node) &&
      node !== null
    )
      return false;
    if (typeof node === 'string' && !validText(node)) return false;
    if (
      typeof node === 'number' &&
      (!Number.isFinite(node) ||
        (Number.isInteger(node) && !Number.isSafeInteger(node)))
    )
      return false;
  }
  return true;
});
export function dataError(error: unknown) {
  if (!(error instanceof ApiError)) return '操作未完成，请稍后核对。';
  const messages: Record<string, string> = {
    DATA_DUPLICATE: '重复数据已拒绝，未覆盖或领取已有记录。',
    DATA_SUBMISSION_CONFLICT: '提交编号已被使用，请核对该编号对应的记录。',
    DATA_TYPE_NOT_ACTIVE: '该类型未激活或已暂停，无法接收新数据。',
    DATA_POLICY_CHANGED: '类型版本已变化，请刷新核对，不要直接重复写入。',
    DATA_UNAVAILABLE: '数据服务暂时不可用，请稍后核对。',
    PAYLOAD_TOO_LARGE: '完整请求超过64 KiB，请减少输入内容。',
    NETWORK_UNAVAILABLE: '连接中断，请核对操作结果或稍后重新查询。',
    INVALID_RESPONSE: '未能确认返回结果，请核对操作，不要直接重复写入。',
    RESOURCE_NOT_FOUND: '数据功能暂不可用，或目标记录不在可见范围内。',
  };
  return messages[error.code];
}
