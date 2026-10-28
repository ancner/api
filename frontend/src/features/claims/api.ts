import type { ApplicationContext } from '@/app/context';
import { z } from 'zod';
import { recordStatuses } from '@/features/data/contracts';
import { secureUuid } from '@/lib/uuid';
import {
  claimError,
  claimPageSchema,
  claimSchema,
  unknownWrite,
  type Claim,
} from './contracts';

type Session = ApplicationContext['session'];

export type ClaimResult =
  | { status: 'allocated'; claim: Claim & { outcome: 'allocated' } }
  | { status: 'empty'; claim: Claim }
  | { status: 'error'; message: string };

/**
 * One claim with its own request id. If the connection drops, the outcome is looked up by
 * that request id rather than re-sent, so a record can never be allocated twice.
 */
export async function claimOnce(
  session: Session,
  typeId: string,
  canRead: boolean,
  order?: 'fifo' | 'lifo' | 'random',
): Promise<ClaimResult> {
  const requestId = secureUuid();
  const settle = (claim: Claim): ClaimResult =>
    claim.outcome === 'allocated'
      ? { status: 'allocated', claim }
      : { status: 'empty', claim };
  try {
    return settle(
      await session.request({
        method: 'POST',
        path: '/data-claims',
        body: {
          type_id: typeId,
          request_id: requestId,
          ...(order ? { order } : {}),
        },
        schema: claimSchema.refine(
          (v) => v.type_id === typeId && v.request_id === requestId,
        ),
      }),
    );
  } catch (error) {
    if (unknownWrite(error) && canRead) {
      try {
        const page = await session.request({
          method: 'GET',
          path: '/data-claims',
          params: { request_id: requestId, page: 1, page_size: 20 },
          schema: claimPageSchema,
        });
        const found = page.items.find((row) => row.request_id === requestId);
        if (found) return settle(found);
      } catch {
        // report below
      }
    }
    return {
      status: 'error',
      message: unknownWrite(error)
        ? '连接中断，本次领取结果未确认，请到“领取记录”核对，不要重复领取。'
        : (claimError(error) ?? '领取未完成，请稍后再试。'),
    };
  }
}

const reported = z.object({
  record_id: z.string().uuid(),
  type_id: z.string().uuid(),
  previous: z.enum(recordStatuses),
  status: z.enum(recordStatuses),
});

/** The claimant tells the platform how it went: done, or give the record back. */
export async function reportResult(
  session: Session,
  claimId: string,
  result: 'succeeded' | 'released',
) {
  return session.request({
    method: 'POST',
    path: `/data-claims/${claimId}/result`,
    body: { result },
    schema: reported,
  });
}
