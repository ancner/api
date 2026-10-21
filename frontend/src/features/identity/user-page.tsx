import { permitsDevice } from '@/features/devices/contracts';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext, useParams } from 'react-router';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { publicError } from '@/features/auth/feedback';
import { roleLabels, type Profile } from '@/features/auth/profile';
import { hasScope, userSchema, visibleTarget } from './contracts';
import { UserActions } from './user-actions';

export function UserPage() {
  const profile = useOutletContext<Profile>();
  const { id } = useParams();
  const { session, busy } = useApplication();
  const valid = z.string().uuid().safeParse(id).success;
  const allowed = hasScope(profile, 'user.read');
  const target = useQuery({
    queryKey: ['identity', 'user', id],
    enabled: allowed && valid,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: `/users/${id}`,
        schema: userSchema.refine((value) => value.id === id),
        signal,
      }),
  });
  if (!allowed)
    return (
      <p role="alert" className="notice mt-8">
        当前账号没有用户查看权限。
      </p>
    );
  if (!valid)
    return (
      <p role="alert" className="notice mt-8">
        用户编号无效。
      </p>
    );
  return (
    <main className="mt-8 space-y-6" aria-busy={target.isFetching}>
      <Link to="/users" className="text-sm underline">
        返回用户列表
      </Link>
      {target.isPending || target.isFetching ? (
        <p role="status">正在读取用户…</p>
      ) : target.isError ? (
        <section className="panel">
          <p role="alert" className="mb-4">
            {publicError(target.error)}
          </p>
          <Button
            variant="outline"
            disabled={target.isFetching || busy}
            onClick={() => {
              void target.refetch();
            }}
          >
            重新读取用户
          </Button>
        </section>
      ) : !visibleTarget(profile, target.data) ? (
        <p role="alert" className="notice">
          该用户不在可见范围内。
        </p>
      ) : (
        <>
          <section className="panel">
            <p className="eyebrow">用户详情</p>
            <h1 className="break-all text-3xl font-semibold">
              {target.data.display_name}
            </h1>
            <dl className="mt-6 grid gap-6 text-sm sm:grid-cols-2">
              {[
                ['账号', target.data.username],
                ['角色', roleLabels[target.data.role_code]],
                [
                  '主体类型',
                  target.data.principal_type === 'human'
                    ? '团队成员'
                    : 'API用户',
                ],
                ['状态', target.data.status === 'active' ? '正常' : '已禁用'],
                [
                  '密码状态',
                  target.data.principal_type === 'machine'
                    ? '不使用登录密码'
                    : target.data.must_change_password
                      ? '临时密码，待修改'
                      : '已设置',
                ],
                ['创建时间（UTC）', target.data.created_at],
              ].map(([label, value]) => (
                <div key={label}>
                  <dt className="text-xs text-muted-foreground">{label}</dt>
                  <dd className="mt-2 break-all">{value}</dd>
                </div>
              ))}
            </dl>
          </section>
          {target.data.device_managed && (
            <p className="notice">
              设备专属主体；名称与启停须通过设备管理修改，不允许通用角色或身份类型变更。
            </p>
          )}
          {target.data.device_managed && permitsDevice(profile) && (
            <Link className="nav-item" to={`/devices/${target.data.id}`}>
              查看设备资料
            </Link>
          )}
          {visibleTarget(profile, target.data, 'session.read') && (
            <Link
              to={`/users/${target.data.id}/sessions`}
              className="inline-block text-sm underline"
            >
              查看用户会话
            </Link>
          )}
          {visibleTarget(profile, target.data, 'token.read') && (
            <Link
              to={`/users/${target.data.id}/tokens`}
              className="inline-block text-sm underline"
            >
              查看用户 Token
            </Link>
          )}
        </>
      )}
      {/* Keep in-flight writes and their recovery state alive across metadata reads. */}
      {target.data &&
        visibleTarget(profile, target.data) &&
        (visibleTarget(profile, target.data, 'user.status.update') ||
          visibleTarget(profile, target.data, 'user.role.update') ||
          (target.data.id !== profile.id &&
            target.data.principal_type === 'human' &&
            visibleTarget(profile, target.data, 'user.password.reset'))) && (
          <UserActions
            key={target.data.id}
            profile={profile}
            target={target.data}
            reading={target.isFetching}
            readFailed={target.isError}
            readAt={target.dataUpdatedAt}
          />
        )}
    </main>
  );
}
