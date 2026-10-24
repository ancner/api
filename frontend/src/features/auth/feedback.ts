import { ApiError } from '@/lib/http';
import { isCoordinationFailure } from './cookie-coordination';

export function publicError(error: unknown): string {
  if (!(error instanceof ApiError)) return '操作未完成，请稍后再试。';
  const messages: Record<string, string> = {
    AUTH_SHARED_LOGOUT_INCOMPLETE:
      '仅当前页面已退出，共享登录存储未能清除；其他标签可能仍登录，请重试退出。',
    AUTH_STORAGE_UNAVAILABLE:
      '浏览器登录存储不可用，请检查浏览器设置后重新登录。',
    AUTH_RECOVERY_UNKNOWN: '登录恢复结果未知，请使用账号密码重新登录。',
    AUTH_LOGOUT_UNKNOWN:
      '本机已退出，服务端会话撤销结果未知，请重新登录后核对会话。',
    AUTH_INVALID: '账号、密码或登录状态无效，请重新登录。',
    AUTH_FORBIDDEN: '当前账号没有执行此操作的权限。',
    AUTH_REAUTH_REQUIRED: '请先验证当前密码，再继续操作。',
    AUTH_CSRF_INVALID: '登录状态已变化，请重新登录。',
    AUTH_PASSWORD_CHANGE_REQUIRED: '请先修改密码。',
    VALIDATION_FAILED: '输入未通过校验，请检查字段是否符合要求。',
    RESOURCE_NOT_FOUND: '目标不存在或不在当前可见范围内。',
    IDENTITY_CONFLICT: '账号已存在或状态发生冲突，请先刷新资料核对。',
    LAST_ADMIN_REQUIRED: '必须保留至少一位可用超级管理员。',
    DEVICE_PRINCIPAL_MANAGED:
      '这是设备专属主体，请通过设备管理修改名称或启停，不能变更其角色。',
    RATE_LIMITED: '操作过于频繁，请稍后再试。',
    AUTH_OPERATION_PENDING: '上一项操作尚未结束，请稍候。',
    AUTH_COORDINATION_PENDING: '其他页面的登录操作尚未结束，请稍后再试。',
    AUTH_COORDINATION_UNAVAILABLE:
      '当前浏览器无法安全完成登录，请使用受支持的浏览器。',
    NETWORK_UNAVAILABLE: '连接中断，操作结果尚未确认。请重新登录核对。',
    AUTH_UNAVAILABLE: '服务暂时不可用，请稍后再试。',
    SERVICE_BUSY: '服务繁忙，请稍后再试。',
    INVALID_RESPONSE: '未能确认服务返回的结果，请重新登录核对。',
    REQUEST_CANCELLED: '操作已取消。',
    REAUTH_CANCELLED: '已取消密码验证，操作未执行。',
  };
  return messages[error.code] ?? '操作未完成，请稍后再试。';
}

export function uncertainWrite(error: unknown): boolean {
  if (isCoordinationFailure(error)) return false;
  return (
    error instanceof ApiError &&
    ((error.status === 0 && error.code !== 'REQUEST_CANCELLED') ||
      error.status >= 500 ||
      error.code === 'INVALID_RESPONSE')
  );
}
