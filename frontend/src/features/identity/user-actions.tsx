import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { roleLabels, type Profile } from '@/features/auth/profile';
import { publicError, uncertainWrite } from '@/features/auth/feedback';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { ApiError } from '@/lib/http';
import {
  assignableRoles,
  changedUserSchema,
  rolesSchema,
  visibleTarget,
  type UserMetadata,
} from './contracts';

type Action = 'status' | 'role' | 'reset';
export function UserActions({
  profile,
  target,
  reading,
  readFailed,
  readAt,
}: {
  profile: Profile;
  target: UserMetadata;
  reading: boolean;
  readFailed: boolean;
  readAt: number;
}) {
  const { session, queries, setNotice, busy } = useApplication();
  const operation = useSecretOperation();
  const [selection, setSelection] = useState<{
    action: Action;
    snapshot: UserMetadata;
    readAt: number;
  }>();
  const [checking, setChecking] = useState(false);
  const [readMessage, setReadMessage] = useState<string>();
  const [role, setRole] = useState(target.role_code);
  const [uncertain, setUncertain] = useState(false);
  const [delivery, setDelivery] = useState<{
    password: string;
    expires: string;
  }>();
  const [shown, setShown] = useState(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const canRole = visibleTarget(profile, target, 'user.role.update');
  const roles = useQuery({
    queryKey: ['identity', 'roles'],
    enabled: canRole,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/roles',
        schema: rolesSchema,
        signal,
      }),
  });
  const options = assignableRoles(
    profile,
    roles.isSuccess ? roles.data.items : [],
    'user.role.update',
  ).filter((value) => value.code !== target.role_code);
  const statusValue = target.status === 'active' ? 'disabled' : 'active';
  const action =
    !reading &&
    !readFailed &&
    selection?.snapshot === target &&
    selection?.readAt === readAt
      ? selection?.action
      : undefined;
  function setAction(action?: Action) {
    setSelection(action ? { action, snapshot: target, readAt } : undefined);
  }
  async function readAgain() {
    if (checking) return;
    setDelivery(undefined);
    setShown(false);
    setAction(undefined);
    setChecking(true);
    setReadMessage(undefined);
    try {
      await queries.invalidateQueries(
        { queryKey: ['identity'] },
        { throwOnError: true },
      );
      if (alive.current) setUncertain(false);
    } catch (error: unknown) {
      if (alive.current) setReadMessage(publicError(error));
    } finally {
      if (alive.current) setChecking(false);
    }
  }
  async function confirm() {
    if (
      !action ||
      uncertain ||
      delivery ||
      reading ||
      readFailed ||
      checking ||
      readMessage ||
      (action === 'role' && !options.some((item) => item.code === role))
    )
      return;
    const needsPassword =
      action === 'reset' ||
      (action === 'role' &&
        target.principal_type === 'machine' &&
        role !== 'api_user');
    const path = action === 'reset' ? 'password-reset' : action;
    const body =
      action === 'status'
        ? { status: statusValue }
        : action === 'role'
          ? { role_code: role }
          : {};
    await operation.run(async () => {
      try {
        const result = await session.request({
          method: action === 'reset' ? 'POST' : 'PUT',
          cookieMutation: target.id === profile.id,
          path: `/users/${target.id}/${path}`,
          body,
          schema: changedUserSchema.refine(
            (value) =>
              value.id === target.id &&
              (action !== 'status' || value.status === statusValue) &&
              (action !== 'role' || value.role_code === role) &&
              (needsPassword
                ? Boolean(value.temporary_password && value.password_expires_at)
                : !value.temporary_password),
          ),
        });
        if (target.id === profile.id) {
          setNotice('当前账号资料已变更，请重新登录核对权限。');
          session.clear();
          return;
        }
        if (!alive.current) return;
        setAction(undefined);
        if (result.temporary_password && result.password_expires_at)
          setDelivery({
            password: result.temporary_password,
            expires: result.password_expires_at,
          });
        else {
          setNotice('用户资料已更新。');
          await readAgain();
        }
      } catch (error: unknown) {
        if (!alive.current) throw error;
        if (
          uncertainWrite(error) ||
          (error instanceof ApiError && error.code === 'REQUEST_CANCELLED')
        ) {
          if (target.id === profile.id) {
            setNotice('账号修改结果尚未确认，请重新登录核对，不要重复提交。');
            session.clear();
          } else if (alive.current) setUncertain(true);
        }
        throw error;
      }
    });
  }
  if (delivery && !reading && !readFailed && !checking && !readMessage)
    return (
      <section className="panel max-w-xl space-y-5" aria-label="密码交付">
        <h2 className="text-xl font-semibold">临时密码已生成</h2>
        <p className="notice">
          仅交付一次。请安全交给本人，关闭或离开后不能再次查看；首次登录必须改密。
        </p>
        <Field
          id="reset-password"
          label="新临时密码"
          readOnly
          type={shown ? 'text' : 'password'}
          value={delivery.password}
          autoComplete="off"
        />
        <Button
          variant="outline"
          aria-pressed={shown}
          onClick={() => setShown(!shown)}
        >
          {shown ? '隐藏密码' : '显示密码'}
        </Button>
        <p className="break-all text-xs text-muted-foreground">
          有效期至 {delivery.expires}
        </p>
        <Button
          onClick={() => {
            void readAgain();
          }}
        >
          完成并清除新密码
        </Button>
      </section>
    );
  if (uncertain || reading || readFailed || checking || readMessage)
    return (
      <section className="panel space-y-4" aria-busy={reading || checking}>
        <h2 className="text-xl font-semibold">
          {uncertain ? '修改结果尚未确认' : '用户资料核对'}
        </h2>
        {uncertain && (
          <p role="alert" className="notice">
            不要重复提交。先刷新用户资料与会话核对；如果密码已重置但交付丢失，只能经过受控复核再次重置，无法获取原密码。
          </p>
        )}
        {(reading || checking) && (
          <p role="status">正在读取用户资料与可用操作…</p>
        )}
        {readMessage && <p role="alert">{readMessage}</p>}
        <Button
          disabled={busy || reading || checking}
          onClick={() => {
            void readAgain();
          }}
        >
          刷新资料核对
        </Button>
      </section>
    );
  return (
    <section className="panel space-y-5">
      <h2 className="font-semibold">账号操作</h2>
      {operation.message && (
        <p role="alert" className="notice">
          {operation.message}
        </p>
      )}
      {action ? (
        <div className="space-y-4" role="group" aria-label="确认账号操作">
          <p className="font-medium">
            {action === 'status'
              ? statusValue === 'disabled'
                ? '确认禁用用户'
                : '确认启用用户'
              : action === 'reset'
                ? '确认重置密码'
                : '确认调整角色'}
          </p>
          {action === 'role' && (
            <>
              <label htmlFor="changed-role" className="block text-sm">
                新角色
              </label>
              <select
                id="changed-role"
                disabled={operation.pending}
                value={role}
                onChange={(event) => {
                  const match = options.find(
                    (item) => item.code === event.target.value,
                  );
                  if (match) setRole(match.code);
                }}
                className="h-10 w-full rounded-md border border-border bg-background px-3"
              >
                {options.map((item) => (
                  <option key={item.code} value={item.code}>
                    {roleLabels[item.code]}
                  </option>
                ))}
              </select>
              <p className="notice">
                转换团队成员与API用户会撤销原登录会话和API凭据；转为团队成员将交付新临时密码。
              </p>
            </>
          )}
          {action === 'status' && (
            <p className="notice">
              禁用会撤销该用户的全部登录会话与API凭据。启用不会恢复已撤销凭据。
            </p>
          )}
          {action === 'reset' && (
            <p className="notice">
              重置后撤销全部登录会话、强制改密，不恢复旧密码；已有API
              Token保持原有生命周期。
            </p>
          )}
          <p className="text-sm text-muted-foreground">
            敏感或特权操作须先在
            <Link className="underline" to="/account">
              个人资料
            </Link>
            复核当前密码。服务端会核对权限、验证期限及最后管理员保护。
          </p>
          <div className="flex gap-3">
            <Button
              disabled={
                operation.pending || (action === 'role' && options.length === 0)
              }
              onClick={() => {
                void confirm();
              }}
            >
              {operation.pending ? '正在处理…' : '确认执行'}
            </Button>
            <Button
              variant="outline"
              disabled={operation.pending}
              onClick={() => setAction(undefined)}
            >
              取消操作
            </Button>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-3">
          {visibleTarget(profile, target, 'user.status.update') && (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => setAction('status')}
            >
              {target.status === 'active' ? '禁用用户' : '启用用户'}
            </Button>
          )}
          {canRole && options.length > 0 && (
            <Button
              variant="outline"
              disabled={busy}
              onClick={() => {
                setRole(options[0]?.code ?? target.role_code);
                setAction('role');
              }}
            >
              调整角色
            </Button>
          )}
          {visibleTarget(profile, target, 'user.password.reset') &&
            target.id !== profile.id &&
            target.principal_type === 'human' && (
              <Button
                variant="outline"
                disabled={busy}
                onClick={() => setAction('reset')}
              >
                重置密码
              </Button>
            )}
          {canRole && roles.isError && (
            <p role="alert">角色选项暂不可用，请重新读取用户资料。</p>
          )}
        </div>
      )}
    </section>
  );
}
