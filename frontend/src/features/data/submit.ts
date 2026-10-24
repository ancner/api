import type { ApplicationContext } from '@/app/context';
import { ApiError } from '@/lib/http';
import { uncertainWrite } from '@/features/auth/feedback';
import { secureUuid } from '@/lib/uuid';
import {
  rawEnvelope,
  recordPageSchema,
  recordSchema,
  type DataRecord,
} from './contracts';

export type SubmitOutcome =
  | { status: 'ok'; record: DataRecord }
  | {
      status: 'duplicate' | 'inactive' | 'invalid' | 'error' | 'unknown';
      message: string;
    };

type Session = ApplicationContext['session'];

export const outcomeText: Record<
  Exclude<SubmitOutcome['status'], 'ok'>,
  string
> = {
  duplicate: '重复数据，已拒绝',
  inactive: '该数据模型未启用或已暂停',
  invalid: '内容不符合数据模型要求',
  error: '提交失败',
  unknown: '结果未确认，请稍后核对',
};

/** Look a submission up by its own id (used after an interrupted request). */
async function findBySubmission(
  session: Session,
  ownerId: string,
  typeId: string,
  submissionId: string,
): Promise<DataRecord | undefined> {
  const page = await session.request({
    method: 'GET',
    path: '/data-records',
    params: {
      submission_id: submissionId,
      owner_id: ownerId,
      page: 1,
      page_size: 20,
    },
    schema: recordPageSchema,
  });
  return page.items.find(
    (item) => item.submission_id === submissionId && item.type_id === typeId,
  );
}

/**
 * Submit one record. Never throws: the caller gets a classified outcome. An interrupted
 * request is re-checked by submission id (when readable) instead of being blindly resent.
 */
export async function submitRecord(
  session: Session,
  ownerId: string,
  typeId: string,
  payload: Record<string, unknown>,
  canRead: boolean,
  submissionId: string = secureUuid(),
): Promise<SubmitOutcome> {
  try {
    const body = rawEnvelope(
      { type_id: typeId, submission_id: submissionId },
      'payload',
      JSON.stringify(payload),
    );
    const record = await session.request({
      method: 'POST',
      path: '/data-records',
      body,
      schema: recordSchema.refine(
        (v) =>
          v.owner_id === ownerId &&
          v.type_id === typeId &&
          v.submission_id === submissionId,
      ),
    });
    return { status: 'ok', record };
  } catch (error) {
    if (error instanceof ApiError) {
      if (error.code === 'DATA_DUPLICATE')
        return { status: 'duplicate', message: outcomeText.duplicate };
      if (
        error.code === 'DATA_TYPE_NOT_ACTIVE' ||
        error.code === 'DATA_POLICY_CHANGED'
      )
        return { status: 'inactive', message: outcomeText.inactive };
      if (
        error.code === 'VALIDATION_FAILED' ||
        error.code === 'PAYLOAD_TOO_LARGE'
      )
        return { status: 'invalid', message: outcomeText.invalid };
    }
    const interrupted =
      uncertainWrite(error) ||
      (error instanceof ApiError &&
        (error.code === 'REQUEST_CANCELLED' ||
          error.code === 'DATA_SUBMISSION_CONFLICT'));
    if (interrupted && canRead) {
      try {
        const found = await findBySubmission(
          session,
          ownerId,
          typeId,
          submissionId,
        );
        if (found) return { status: 'ok', record: found };
      } catch {
        // fall through to "unknown"
      }
    }
    if (interrupted) return { status: 'unknown', message: outcomeText.unknown };
    return { status: 'error', message: outcomeText.error };
  }
}
