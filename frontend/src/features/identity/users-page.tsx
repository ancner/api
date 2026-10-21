import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext } from 'react-router';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { publicError } from '@/features/auth/feedback';
import { roleLabels, type Profile } from '@/features/auth/profile';
import {
  assignableRoles,
  hasScope,
  rolesSchema,
  userPageSchema,
  visibleTarget,
} from './contracts';
import { CreateUser } from './create-user';

export function UsersPage() {
  const profile = useOutletContext<Profile>();
  const { session, busy, queries } = useApplication();
  const allowed = hasScope(profile, 'user.read');
  const [page, setPage] = useState(1);
  const [creating, setCreating] = useState(false);
  const [notice, setNotice] = useState<string>();
  const users = useQuery({
    queryKey: ['identity', 'users', page],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/users',
        schema: userPageSchema.refine(
          (value) => value.page === page && value.page_size === 20,
        ),
        params: { page, page_size: 20 },
        signal,
      }),
  });
  const roles = useQuery({
    queryKey: ['identity', 'roles'],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/roles',
        schema: rolesSchema,
        signal,
      }),
  });
  if (!allowed)
    return (
      <p role="alert" className="notice mt-8">
        当前账号没有用户查看权限。
      </p>
    );
  const options = assignableRoles(
    profile,
    roles.isSuccess ? roles.data.items : [],
  );
  async function returnToList(message: string) {
    setCreating(false);
    setNotice(message);
    await queries.invalidateQueries({ queryKey: ['identity', 'users'] });
  }
  return (
    <main className="mt-8 space-y-6" aria-busy={users.isFetching}>
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="eyebrow">团队访问</p>
          <h1 className="text-3xl font-semibold">用户管理</h1>
          <p className="mt-3 text-sm text-muted-foreground">
            仅显示当前账号可见范围内的用户。
          </p>
        </div>
        {!creating && options.length > 0 && (
          <Button
            disabled={busy}
            onClick={() => {
              setNotice(undefined);
              setCreating(true);
            }}
          >
            创建用户
          </Button>
        )}
      </div>
      {notice && (
        <p role="status" className="notice">
          {notice}
        </p>
      )}
      {creating ? (
        <CreateUser roles={options} onClose={returnToList} />
      ) : (
        <>
          <section className="panel">
            <h2 className="font-semibold">可见角色</h2>
            {roles.isPending ? (
              <p role="status" className="mt-3 text-sm">
                正在读取角色…
              </p>
            ) : roles.isError ? (
              <div className="mt-3">
                <p role="alert">{publicError(roles.error)}</p>
                <Button
                  variant="outline"
                  disabled={roles.isFetching || busy}
                  onClick={() => {
                    void roles.refetch();
                  }}
                >
                  重新读取角色
                </Button>
              </div>
            ) : (
              <ul className="mt-4 flex flex-wrap gap-3">
                {roles.data.items.map((role) => (
                  <li
                    key={role.code}
                    className="rounded-md bg-muted px-3 py-2 text-sm"
                  >
                    {roleLabels[role.code]} ·{' '}
                    {options.some((item) => item.code === role.code)
                      ? '可授予'
                      : '仅查看'}
                  </li>
                ))}
              </ul>
            )}
          </section>
          <section className="panel">
            <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
              <h2 className="font-semibold">用户列表</h2>
              <Button
                variant="outline"
                size="sm"
                disabled={users.isFetching || busy}
                onClick={() => {
                  void users.refetch();
                }}
              >
                刷新列表
              </Button>
            </div>
            {users.isPending || users.isFetching ? (
              <p role="status">正在读取用户…</p>
            ) : users.isError ? (
              <p role="alert">{publicError(users.error)}</p>
            ) : (
              <>
                {users.data.items.length === 0 ? (
                  <p className="py-8 text-sm text-muted-foreground">
                    当前页没有可见用户。
                  </p>
                ) : (
                  <ul className="divide-y divide-border">
                    {users.data.items
                      .filter((item) => visibleTarget(profile, item))
                      .map((item) => (
                        <li
                          key={item.id}
                          className="flex flex-wrap items-center justify-between gap-3 py-5"
                        >
                          <div className="min-w-0">
                            <Link
                              className="break-all font-medium underline-offset-4 hover:underline"
                              to={`/users/${item.id}`}
                            >
                              {item.display_name}
                            </Link>
                            <p className="mt-1 break-all text-sm text-muted-foreground">
                              {item.username}
                            </p>
                          </div>
                          <div className="flex gap-3 text-xs text-muted-foreground">
                            <span>{roleLabels[item.role_code]}</span>
                            <span>
                              {item.status === 'active' ? '正常' : '已禁用'}
                            </span>
                          </div>
                        </li>
                      ))}
                  </ul>
                )}
                <nav
                  aria-label="用户分页"
                  className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-border pt-5"
                >
                  <p className="text-xs text-muted-foreground">
                    第{users.data.page}页 · 共{users.data.total}位用户
                  </p>
                  <div className="flex gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={page === 1 || users.isFetching || busy}
                      onClick={() => setPage(page - 1)}
                    >
                      上一页
                    </Button>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={
                        users.data.page * users.data.page_size >=
                          users.data.total ||
                        users.isFetching ||
                        busy
                      }
                      onClick={() => setPage(page + 1)}
                    >
                      下一页
                    </Button>
                  </div>
                </nav>
              </>
            )}
          </section>
        </>
      )}
    </main>
  );
}
