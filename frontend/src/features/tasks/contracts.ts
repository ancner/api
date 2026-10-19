import { z } from 'zod';
import type { Profile } from '@/features/auth/profile';
import { permitsDevice } from '@/features/devices/contracts';
import { deviceUnknownWrite } from '@/features/devices/contracts';
import { publicError } from '@/features/auth/feedback';
import { ApiError } from '@/lib/http';
import { jsonObject } from '@/features/data/contracts';

const uuid = z.uuidv4();
const instant = z.iso.datetime({ offset: true });
const revision = z.number().int().min(1).max(2147483647);
export const taskStates = [
  'queued',
  'delivered',
  'running',
  'succeeded',
  'failed',
  'cancelled',
  'reconciled',
] as const;
export const stateLabels: Record<(typeof taskStates)[number], string> = {
  queued: '等待交付',
  delivered: '已交付',
  running: '已确认执行实例',
  succeeded: '设备回报成功',
  failed: '设备回报失败或拒绝',
  cancelled: '未交付取消',
  reconciled: '人工结案',
};
export const resolutions = [
  'confirmed_success',
  'confirmed_failure',
  'stopped_unknown',
] as const;
export const resolutionLabels = [
  '已核对成功',
  '已核对失败',
  '执行已停止、结果仍未知',
];
export const reasonLabels: Record<string, string> = {
  clock_anomaly: '服务器时间异常',
  device_disabled: '设备已停用',
  identity_changed: '设备启用周期已变化',
  deadline_exceeded: '交付后的期限已到',
  review_required: '已有回报证据需要人工核对',
};
export const taskSchema = z
  .strictObject({
    id: uuid,
    device_id: uuid,
    created_by: uuid,
    task_type: z
      .string()
      .refine((v) => /^[a-z][a-z0-9_-]{2,63}$/.exec(v)?.[0] === v),
    task_version: revision,
    timeout_seconds: z.number().int().min(30).max(86400),
    created_at: instant,
    updated_at: instant,
    revision,
    status: z.enum(taskStates),
    delivery_id: uuid.nullable(),
    delivered_at: instant.nullable(),
    instance_id: uuid.nullable(),
    started_at: instant.nullable(),
    report_id: uuid.nullable(),
    report_outcome: z.enum(['succeeded', 'failed', 'rejected']).nullable(),
    reported_at: instant.nullable(),
    terminal_at: instant.nullable(),
    reconciled_by: uuid.nullable(),
    resolution: z.enum(resolutions).nullable(),
    has_result: z.boolean(),
    has_reconciliation: z.boolean(),
    deadline_at: instant.nullable(),
    observation: z.enum([
      'queued',
      'in_progress',
      'result_unknown',
      'terminal',
    ]),
    observation_reason: z
      .enum([
        'clock_anomaly',
        'device_disabled',
        'identity_changed',
        'deadline_exceeded',
        'review_required',
      ])
      .nullable(),
    requires_manual_review: z.boolean(),
    checked_at: instant,
  })
  .refine(
    (v) =>
      v.has_result === (v.report_id !== null) &&
      v.has_reconciliation === (v.status === 'reconciled') &&
      v.requires_manual_review === (v.observation === 'result_unknown') &&
      (v.observation === 'result_unknown') === (v.observation_reason !== null),
  );
export type Task = z.infer<typeof taskSchema>;
export const taskPageSchema = z
  .strictObject({
    items: z.array(taskSchema).max(100),
    total: z.number().int().nonnegative(),
    page: z.number().int().positive(),
    page_size: z.number().int().min(1).max(100),
  })
  .refine(
    (v) =>
      v.items.length <= v.page_size &&
      v.items.length <= v.total &&
      new Set(v.items.map((t) => t.id)).size === v.items.length,
  );
export const createTaskForm = z.object({
  task_type: taskSchema.shape.task_type,
  task_version: z.number().int().min(1).max(2147483647),
  timeout_seconds: z.number().int().min(30).max(86400),
  input: z
    .string()
    .refine(jsonObject, '请输入 JSON 对象；服务端仍会核对规范化大小与结构'),
});
export function permitsTask(profile: Profile, action = 'task.read') {
  return (
    permitsDevice(profile) &&
    profile.actions.includes('task.read') &&
    profile.ranges['task.read']?.includes('all') === true &&
    profile.actions.includes(action) &&
    profile.ranges[action]?.includes('all') === true &&
    (!['task.manage', 'task.reconcile'].includes(action) ||
      permitsDevice(profile, 'device.manage'))
  );
}
export const taskUnknownWrite = deviceUnknownWrite;
export function taskEnvelope(
  metadata: Record<string, string | number | boolean>,
  field: 'input' | 'evidence',
  text: string,
) {
  if (!jsonObject(text)) throw new ApiError(422, 'TASK_INVALID_REQUEST');
  // Keep original JSON spelling and duplicate keys for the server's strict parser.
  const body =
    JSON.stringify(metadata).slice(0, -1) +
    ',' +
    JSON.stringify(field) +
    ':' +
    text +
    '}';
  if (new TextEncoder().encode(body).length > 16384)
    throw new ApiError(413, 'REQUEST_TOO_LARGE');
  return body;
}
export function taskError(error: unknown) {
  if (error instanceof ApiError) {
    const messages: Record<string, string> = {
      TASK_ID_CONFLICT: '任务编号已存在，请按原编号只读核对，不要换编号重建。',
      TASK_REVISION_CONFLICT: '任务版本已变化，请读取当前任务后重新确认。',
      TASK_REVISION_EXHAUSTED: '任务版本已达上限，请联系维护人员。',
      TASK_STATE_CONFLICT: '任务状态不允许本次操作，请只读核对当前事实。',
      TASK_INVALID_REQUEST:
        '任务输入未通过校验，请检查类型、版本、期限和 JSON。',
      TASK_NOT_FOUND:
        '暂未找到该任务或没有访问权限；不能据此判定旧请求没有提交。',
      TASK_UNAVAILABLE:
        '任务服务暂不可用，写入结果可能未知，请按原编号只读核对。',
      REQUEST_TOO_LARGE:
        '完整任务请求不能超过16 KiB，规范化载荷不能超过8 KiB。',
    };
    if (messages[error.code]) return messages[error.code];
  }
  return publicError(error);
}
