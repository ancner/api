import { z } from 'zod';
import { publicError, uncertainWrite } from '@/features/auth/feedback';
import { dataError } from '@/features/data/contracts';
import { ApiError } from '@/lib/http';

export { permitsClaim } from './permissions';

export const identifier = z.uuidv4();
const instant = z.iso.datetime({ offset: true });
export const publicationSchema = z.strictObject({
  record_id: identifier,
  type_id: identifier,
  status: z.enum(['published', 'withdrawn']),
  revision: z.number().int().min(1).max(2147483647),
  created_at: instant,
  updated_at: instant,
});
const claimFields = {
  id: identifier,
  request_id: identifier,
  type_id: identifier,
  created_at: instant,
};
export const claimSchema = z.discriminatedUnion('outcome', [
  z.strictObject({
    ...claimFields,
    outcome: z.literal('allocated'),
    record_id: identifier,
  }),
  z.strictObject({
    ...claimFields,
    outcome: z.literal('no_candidate'),
    record_id: z.null(),
  }),
]);
export type Claim = z.infer<typeof claimSchema>;
function page<T extends z.ZodType>(item: T) {
  return z
    .strictObject({
      items: z.array(item).max(100),
      total: z.number().int().nonnegative(),
      page: z.number().int().positive(),
      page_size: z.number().int().min(1).max(100),
    })
    .refine((v) => v.items.length <= v.page_size && v.items.length <= v.total);
}
export const claimPageSchema = page(claimSchema);
export const publicationPageSchema = page(publicationSchema);
export const claimFilters = z.strictObject({
  type_id: identifier.optional(),
  request_id: identifier.optional(),
});
export const publicationFilters = z.strictObject({
  type_id: identifier.optional(),
  status: z.enum(['published', 'withdrawn']).optional(),
});
export function claimError(error: unknown) {
  if (error instanceof ApiError) {
    const messages: Record<string, string> = {
      DATA_PUBLICATION_CONFLICT:
        '发布版本已变化，请先读取当前状态，再确认操作。',
      DATA_PUBLICATION_DUPLICATE:
        '该业务内容已有固定代表记录，不能重复发布或更换代表。',
      DATA_ALREADY_ALLOCATED: '该数据已永久分配，不能撤回或重新分配。',
      DATA_CLAIM_REQUEST_CONFLICT:
        '领取编号已用于其他类型，请核对原请求，不要自动重新领取。',
      PAYLOAD_TOO_LARGE: '发布或领取请求超过允许大小，请检查输入。',
    };
    if (messages[error.code]) return messages[error.code];
  }
  return dataError(error) ?? publicError(error);
}
export function unknownWrite(error: unknown) {
  return (
    uncertainWrite(error) ||
    (error instanceof ApiError && error.code === 'REQUEST_CANCELLED')
  );
}
