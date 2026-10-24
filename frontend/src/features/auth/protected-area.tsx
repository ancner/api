import { useQuery } from '@tanstack/react-query';
import { Navigate, NavLink, Outlet, useLocation } from 'react-router';
import { useStore } from 'zustand';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { hasScope, permits, profileBoundary, profileSchema } from './profile';
import { publicError } from './feedback';
import { allows } from '@/features/data/permissions';
import { permitsDevice } from '@/features/devices/contracts';
import { permitsClaim } from '@/features/claims/permissions';

export function ProtectedArea() {
  const { session, notice, busy, ending, logout } = useApplication();
  const status = useStore(session.store, (state) => state.status);
  const authenticated =
    status === 'authenticated' || status === 'password_change_required';
  const location = useLocation();
  const profile = useQuery({
    queryKey: ['identity', 'me'],
    enabled: authenticated,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/me',
        schema: profileSchema,
        signal,
      }),
  });
  const authority = profile.isSuccess ? profile.data : undefined;
  if (!authenticated) return <Navigate to="/login" replace />;
  const required =
    status === 'password_change_required' || authority?.must_change_password;
  if (
    required &&
    location.pathname !== '/password' &&
    location.pathname !== '/account'
  ) {
    return <Navigate to="/password" replace />;
  }
  return (
    <div className="min-h-screen bg-muted/40">
      <header className="workspace-header">
        <NavLink
          to="/account"
          className="flex items-center gap-3 font-semibold"
          onClick={(event) => {
            if (busy || ending) event.preventDefault();
          }}
        >
          <span className="brand-mark brand-small">A</span>API
          <span className="hidden text-xs font-normal text-muted-foreground sm:inline">
            团队工作空间
          </span>
        </NavLink>
        <div className="flex gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={busy || ending || profile.isFetching}
            onClick={() => {
              void profile.refetch();
            }}
          >
            更新权限
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={busy || ending}
            onClick={() => {
              void logout();
            }}
          >
            退出登录
          </Button>
        </div>
      </header>
      <div className="workspace-body">
        <nav
          aria-label="账号导航"
          className="flex flex-wrap gap-2 border-b border-border pb-5"
        >
          <NavLink
            to="/account"
            className="nav-item"
            aria-disabled={busy || ending}
            onClick={(event) => {
              if (busy || ending) event.preventDefault();
            }}
          >
            个人资料
          </NavLink>
          {!required &&
            authority?.principal_type === 'human' &&
            hasScope(authority, 'session.read') &&
            authority.ranges['session.read']?.some((scope) =>
              ['self', 'all'].includes(scope),
            ) && (
              <NavLink
                to="/sessions"
                className="nav-item"
                aria-disabled={busy || ending}
                onClick={(event) => {
                  if (busy || ending) event.preventDefault();
                }}
              >
                登录会话
              </NavLink>
            )}
          {!required &&
            authority?.principal_type === 'human' &&
            hasScope(authority, 'user.read') && (
              <NavLink
                to="/users"
                className="nav-item"
                aria-disabled={busy || ending}
                onClick={(event) => {
                  if (busy || ending) event.preventDefault();
                }}
              >
                用户管理
              </NavLink>
            )}
          {authority?.principal_type === 'human' &&
            permits(authority, 'profile.password.change') && (
              <NavLink
                to="/password"
                className="nav-item"
                aria-disabled={busy || ending}
                onClick={(event) => {
                  if (busy || ending) event.preventDefault();
                }}
              >
                修改密码
              </NavLink>
            )}
          {!required &&
            authority?.principal_type === 'human' &&
            permits(authority, 'token.read') && (
              <NavLink
                to="/tokens"
                className="nav-item"
                aria-disabled={busy || ending}
                onClick={(event) => {
                  if (busy || ending) event.preventDefault();
                }}
              >
                API Token
              </NavLink>
            )}
          {!required && authority && permitsDevice(authority) && (
            <NavLink
              to="/devices"
              className="nav-item"
              aria-disabled={busy || ending}
              onClick={(event) => {
                if (busy || ending) event.preventDefault();
              }}
            >
              设备管理
            </NavLink>
          )}
          {!required && authority && allows(authority, 'data.type.read') && (
            <NavLink
              to="/data-types"
              className="nav-item"
              aria-disabled={busy || ending}
              onClick={(event) => {
                if (busy || ending) event.preventDefault();
              }}
            >
              数据类型
            </NavLink>
          )}
          {!required &&
            authority &&
            (allows(authority, 'data.read') ||
              allows(authority, 'data.submit')) && (
              <NavLink
                to="/data"
                className="nav-item"
                aria-disabled={busy || ending}
                onClick={(event) => {
                  if (busy || ending) event.preventDefault();
                }}
              >
                数据中心
              </NavLink>
            )}
          {!required &&
            authority &&
            permitsClaim(authority, 'data.publish.manage') && (
              <NavLink
                to="/publications"
                className="nav-item"
                aria-disabled={busy || ending}
                onClick={(event) => {
                  if (busy || ending) event.preventDefault();
                }}
              >
                发布管理
              </NavLink>
            )}
          {!required &&
            authority &&
            (permitsClaim(authority, 'data.claim') ||
              permitsClaim(authority, 'data.claim.read') ||
              permitsClaim(authority, 'data.claim.payload.read')) && (
              <NavLink
                to="/claims"
                className="nav-item"
                aria-disabled={busy || ending}
                onClick={(event) => {
                  if (busy || ending) event.preventDefault();
                }}
              >
                我的领取
              </NavLink>
            )}
          {!required &&
            authority?.role === 'super_admin' &&
            hasScope(authority, 'audit.read') &&
            authority.ranges['audit.read']?.includes('all') && (
              <NavLink
                to="/audit"
                className="nav-item"
                aria-disabled={busy || ending}
                onClick={(event) => {
                  if (busy || ending) event.preventDefault();
                }}
              >
                安全审计
              </NavLink>
            )}
        </nav>
        {globalThis.location?.protocol === 'http:' && (
          <p role="note" className="notice">
            当前使用 HTTP 明文连接，密码和数据可能被截获；建议通过 HTTPS 访问。
          </p>
        )}
        {notice && (
          <p role="status" className="notice mt-6">
            {notice}
          </p>
        )}
        {profile.isPending ? (
          <p role="status" className="py-12 text-muted-foreground">
            正在读取个人资料…
          </p>
        ) : profile.isError ? (
          <section className="panel mt-8">
            <h1 className="text-xl font-semibold">暂时无法读取资料</h1>
            <p role="alert" className="my-4">
              {publicError(profile.error)}
            </p>
            <Button
              variant="outline"
              disabled={profile.isFetching || busy}
              onClick={() => {
                void profile.refetch();
              }}
            >
              重新读取
            </Button>
          </section>
        ) : profile.data.principal_type !== 'human' ? (
          <section className="panel mt-8">
            <h1 className="text-xl font-semibold">此账号不能使用团队后台</h1>
            <p className="mt-3 text-muted-foreground">
              请退出后使用团队成员账号登录。
            </p>
          </section>
        ) : !permits(profile.data, 'profile.read') ? (
          <p role="alert" className="notice mt-8">
            当前账号没有个人资料访问权限。
          </p>
        ) : (
          <Outlet key={profileBoundary(profile.data)} context={profile.data} />
        )}
      </div>
    </div>
  );
}
