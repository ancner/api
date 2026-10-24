import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Navigate, NavLink, Outlet, useLocation } from 'react-router';
import { useStore } from 'zustand';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import { buildNavigation } from '@/components/layout/nav';
import { permits, profileBoundary, profileSchema, roleLabels } from './profile';
import { publicError } from './feedback';

export function ProtectedArea() {
  const { session, notice, busy, ending, logout } = useApplication();
  const status = useStore(session.store, (state) => state.status);
  const authenticated =
    status === 'authenticated' || status === 'password_change_required';
  const location = useLocation();
  // Remember where the menu was opened so navigating elsewhere closes it.
  const [openAt, setOpenAt] = useState<string>();
  const menuOpen = openAt === location.pathname;
  const setMenuOpen = (open: boolean) =>
    setOpenAt(open ? location.pathname : undefined);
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
  const groups = buildNavigation(authority, Boolean(required));
  const current = groups
    .flatMap((group) => group.items)
    .find(
      (item) =>
        location.pathname === item.to ||
        location.pathname.startsWith(`${item.to}/`),
    );
  const lock = (event: { preventDefault: () => void }) => {
    if (busy || ending) event.preventDefault();
  };
  return (
    <div className="shell">
      <aside className="sidebar" data-open={menuOpen} aria-label="主导航">
        <NavLink to="/dashboard" className="sidebar-brand" onClick={lock}>
          <span className="brand-mark brand-small">A</span>
          <span>
            <span className="block font-semibold leading-tight">数据中心</span>
            <span className="block text-xs text-muted-foreground">
              团队工作空间
            </span>
          </span>
        </NavLink>
        <nav aria-label="账号导航" className="sidebar-nav">
          {groups.map((group) => (
            <div key={group.title}>
              <p className="sidebar-group">{group.title}</p>
              {group.items.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  className="nav-item"
                  aria-disabled={busy || ending}
                  onClick={lock}
                >
                  <Icon name={item.icon} />
                  {item.label}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
        {authority && (
          <div className="sidebar-foot">
            {roleLabels[authority.role]}
            {authority.principal_type === 'human' &&
              permits(authority, 'profile.read') &&
              ' · 已登录'}
          </div>
        )}
      </aside>
      {menuOpen && (
        <button
          type="button"
          aria-label="关闭导航"
          className="shell-scrim"
          onClick={() => setMenuOpen(false)}
        />
      )}
      <div className="shell-main">
        <header className="topbar">
          <div className="flex items-center gap-3">
            <button
              type="button"
              className="topbar-menu"
              aria-label="打开导航"
              onClick={() => setMenuOpen(true)}
            >
              <Icon name="menu" className="size-5" />
            </button>
            <p className="topbar-title">{current?.label ?? '工作台'}</p>
          </div>
          <div className="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              disabled={busy || ending || profile.isFetching}
              onClick={() => {
                void profile.refetch();
              }}
            >
              <Icon name="refresh" />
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
              <Icon name="logout" />
              退出登录
            </Button>
          </div>
        </header>
        <div className="workspace-body">
          {globalThis.location?.protocol === 'http:' && (
            <p role="note" className="notice">
              当前使用 HTTP 明文连接，密码和数据可能被截获；建议通过 HTTPS
              访问。
            </p>
          )}
          {notice && (
            <p role="status" className="notice mt-4">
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
            <Outlet
              key={profileBoundary(profile.data)}
              context={profile.data}
            />
          )}
        </div>
      </div>
    </div>
  );
}
