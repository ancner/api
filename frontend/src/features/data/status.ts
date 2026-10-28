import { z } from 'zod';
import type { ApplicationContext } from '@/app/context';
import { recordStatuses, type RecordStatus } from './contracts';

type Session = ApplicationContext['session'];

const changed = z.object({
  record_id: z.string().uuid(),
  type_id: z.string().uuid(),
  previous: z.enum(recordStatuses),
  status: z.enum(recordStatuses),
});

/** Administrator override of a record's status (any state to any other). */
export async function setRecordStatus(
  session: Session,
  recordId: string,
  status: RecordStatus,
) {
  return session.request({
    method: 'PUT',
    path: `/data-records/${recordId}/status`,
    body: { status },
    schema: changed.refine(
      (v) => v.record_id === recordId && v.status === status,
    ),
  });
}
