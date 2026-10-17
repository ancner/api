import { z } from 'zod';
import type { Profile } from '@/features/auth/profile';
import { publicError, uncertainWrite } from '@/features/auth/feedback';
import { ApiError } from '@/lib/http';

export const deviceCode = z
  .string()
  .refine(
    (v) => /^[a-z][a-z0-9_]{2,63}$/.exec(v)?.[0] === v,
    '设备代码须为3–64位小写字母、数字或下划线，以字母开头',
  );
export const deviceName = z.string().refine((v) => {
  const characters = Array.from(v);
  return (
    characters.length >= 1 &&
    characters.length <= 100 &&
    Boolean(v.trim()) &&
    !characters.some(
      (c) =>
        c === '\0' ||
        (c.codePointAt(0)! >= 0xd800 && c.codePointAt(0)! <= 0xdfff),
    )
  );
}, '请输入1–100个有效字符的设备名称，不能全为空白');
export const createDeviceForm = z.object({
  code: deviceCode,
  name: deviceName,
});
export const renameDeviceForm = z.object({ name: deviceName });
export const deviceSchema = z
  .strictObject({
    id: z.uuidv4(),
    subject_id: z.uuidv4(),
    code: deviceCode,
    name: deviceName,
    status: z.enum(['active', 'disabled']),
    revision: z.number().int().min(1).max(2147483647),
    created_by: z.uuidv4(),
    created_at: z.iso.datetime({ offset: true }),
    updated_at: z.iso.datetime({ offset: true }),
  })
  .refine((v) => v.id === v.subject_id);
export type Device = z.infer<typeof deviceSchema>;
export const devicePageSchema = z
  .strictObject({
    items: z.array(deviceSchema).max(100),
    total: z.number().int().nonnegative(),
    page: z.number().int().positive(),
    page_size: z.number().int().min(1).max(100),
  })
  .refine(
    (v) =>
      v.items.length <= v.page_size &&
      v.items.length <= v.total &&
      new Set(v.items.map((d) => d.id)).size === v.items.length,
  );
export function permitsDevice(
  profile: Profile,
  action: 'device.read' | 'device.manage' = 'device.read',
) {
  return (
    profile.principal_type === 'human' &&
    profile.role === 'super_admin' &&
    !profile.must_change_password &&
    profile.actions.includes(action) &&
    profile.ranges[action]?.includes('all') === true
  );
}
export function deviceError(error: unknown) {
  if (error instanceof ApiError) {
    const messages: Record<string, string> = {
      DEVICE_CODE_CONFLICT:
        '设备代码已被使用，请先按原代码核对，不能重绑或复用。',
      DEVICE_REVISION_CONFLICT:
        '设备资料已变化，请重新读取当前资料后再确认修改。',
      DEVICE_REVISION_EXHAUSTED:
        '设备版本已达上限，不能继续修改，请联系维护人员。',
      REQUEST_TOO_LARGE: '设备请求超过允许大小，请检查输入。',
    };
    if (messages[error.code]) return messages[error.code];
  }
  return publicError(error);
}
export function deviceUnknownWrite(error: unknown) {
  return (
    uncertainWrite(error) ||
    (error instanceof ApiError && error.code === 'REQUEST_CANCELLED')
  );
}
