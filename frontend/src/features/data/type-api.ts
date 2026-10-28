import { z } from 'zod';
import type { ApplicationContext } from '@/app/context';
import { typeSchema, type DataType } from './contracts';

const batchSchema = z.object({
  items: z
    .array(
      z.object({
        id: z.string(),
        ok: z.boolean(),
        error: z.string().optional(),
        records: z.number().int().nonnegative().optional(),
        deleted_records: z.number().int().nonnegative().optional(),
      }),
    )
    .max(50),
});
type Session = ApplicationContext['session'];
export type BatchItem = z.infer<typeof batchSchema>['items'][number];
export type BatchAction = 'activate' | 'pause' | 'delete';

/** Change only the display name; the frozen definition and stored data are untouched. */
export function renameType(session: Session, type: DataType, name: string) {
  return session.request({
    method: 'PUT',
    path: `/data-types/${type.id}/name`,
    body: { expected_revision: type.revision, name },
    schema: typeSchema.refine((v) => v.id === type.id && v.name === name),
  });
}

/** One action on several models; each id succeeds or fails on its own. */
export async function batchTypes(
  session: Session,
  action: BatchAction,
  ids: string[],
  deleteData = false,
) {
  const result = await session.request({
    method: 'POST',
    path: '/data-types/batch',
    body: { action, ids, delete_data: deleteData },
    schema: batchSchema,
  });
  return result.items;
}

export function summarizeBatch(items: BatchItem[]) {
  return {
    done: items.filter((i) => i.ok).length,
    skipped: items.filter((i) => !i.ok && i.error === 'DATA_POLICY_CHANGED')
      .length,
    notEmpty: items.filter((i) => i.error === 'DATA_TYPE_NOT_EMPTY'),
    failed: items.filter(
      (i) =>
        !i.ok &&
        i.error !== 'DATA_POLICY_CHANGED' &&
        i.error !== 'DATA_TYPE_NOT_EMPTY',
    ).length,
  };
}
