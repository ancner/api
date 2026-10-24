import type { ApplicationContext } from '@/app/context';
import { ApiError } from '@/lib/http';
import { secureUuid } from '@/lib/uuid';
import {
  claimError,
  claimPageSchema,
  claimSchema,
  publicationSchema,
  unknownWrite,
  type Claim,
} from './contracts';

type Session = ApplicationContext['session'];
export type Publication = ReturnType<typeof publicationSchema.parse>;

/** Current publication of a record; null when it has never been published. */
export async function fetchPublication(
  session: Session,
  recordId: string,
  signal?: AbortSignal,
): Promise<Publication | null> {
  try {
    return await session.request({
      method: 'GET',
      path: `/data-publications/${recordId}`,
      signal,
      schema: publicationSchema.refine((v) => v.record_id === recordId),
    });
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  }
}

export async function setPublication(
  session: Session,
  recordId: string,
  status: 'published' | 'withdrawn',
  expectedRevision: number,
): Promise<Publication> {
  return session.request({
    method: 'PUT',
    path: `/data-publications/${recordId}`,
    body: { expected_revision: expectedRevision, status },
    schema: publicationSchema.refine(
      (v) =>
        v.record_id === recordId &&
        v.status === status &&
        v.revision === expectedRevision + 1,
    ),
  });
}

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
        body: { type_id: typeId, request_id: requestId },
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
