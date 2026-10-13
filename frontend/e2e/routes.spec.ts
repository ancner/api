import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';

test('B16-ROUTES direct routes keyboard pagination and explicit read recovery', async ({
  page,
}) => {
  test.setTimeout(180_000);
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const root: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const barrier = () => {
    let release = () => {};
    const promise = new Promise<void>((resolve) => {
      release = resolve;
    });
    return { promise, release };
  };
  const width = async () => {
    for (const value of [390, 1360]) {
      await page.setViewportSize({ width: value, height: 900 });
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
      ).toBe(true);
    }
  };
  // Start a naturally fresh peer window after the preceding authentication-heavy cases.
  phase('routes-window');
  await page.waitForTimeout(61_000);
  phase('routes-login');
  let bootstrapResponses = 0;
  page.on('response', (r) => {
    if (r.url().endsWith('/auth/context') && r.status() === 200)
      bootstrapResponses += 1;
  });
  await page.goto('/login');
  await expect.poll(() => bootstrapResponses).toBe(2);
  await expect
    .poll(() =>
      page.evaluate(
        async () => (await navigator.locks.query()).held?.length ?? 0,
      ),
    )
    .toBe(0);
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  let logins = 0;
  let refreshes = 0;
  let writes = 0;
  let unsafeTarget = false;
  page.on('request', (r) => {
    const url = new URL(r.url());
    const path = url.pathname;
    if (r.headers().authorization) {
      unsafeTarget ||=
        url.origin !== 'https://api.test:8443' || !path.startsWith('/api/v1/');
    }
    if (path.endsWith('/auth/login')) logins += 1;
    if (path.endsWith('/auth/refresh')) refreshes += 1;
    if (path.startsWith('/api/v1/users/') && r.method() !== 'GET') writes += 1;
  });
  await expect(page.getByLabel('账号', { exact: true })).toHaveValue('');
  await expect(page.getByLabel('密码', { exact: true })).toHaveValue('');
  phase('routes-empty-validation');
  await page.getByRole('button', { name: '登录', exact: true }).click();
  await expect(page.getByLabel('账号', { exact: true })).toHaveAttribute(
    'aria-invalid',
    'true',
  );
  phase('routes-empty-focus');
  await expect(page.getByLabel('账号', { exact: true })).toBeFocused();
  expect(logins).toBe(0);
  // Resize after the focus assertion, then explicitly focus through fill for Tab checks.
  await width();
  phase('routes-login');
  await page.getByLabel('账号', { exact: true }).fill(root.username);
  await page.keyboard.press('Tab');
  await expect(page.getByLabel('密码', { exact: true })).toBeFocused();
  await page.getByLabel('密码', { exact: true }).fill(root.password);
  await page.keyboard.press('Tab');
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeFocused();
  const deniedLogin = page.waitForResponse(
    (r) => r.url().endsWith('/auth/login') && r.status() === 401,
  );
  await page
    .getByLabel('密码', { exact: true })
    .fill('invalid-browser-password');
  await page.getByRole('button', { name: '登录', exact: true }).focus();
  await page.keyboard.press('Enter');
  expect((await deniedLogin).headers()['cache-control']).toBe('no-store');
  await expect(page.getByRole('alert')).toHaveText(
    '账号、密码或登录状态无效，请重新登录。',
  );
  await expect(page.getByLabel('密码', { exact: true })).toHaveValue('');
  expect(logins).toBe(1);
  await page.getByLabel('密码', { exact: true }).fill(root.password);
  await page.getByRole('button', { name: '登录', exact: true }).focus();
  const started = barrier();
  const release = barrier();
  await page.route(
    '**/api/v1/auth/login',
    async (route) => {
      started.release();
      await release.promise;
      await route.continue();
    },
    { times: 1 },
  );
  try {
    const profile = page.waitForResponse(
      (r) => r.url().endsWith('/api/v1/me') && r.status() === 200,
    );
    await page.keyboard.press('Enter');
    await started.promise;
    await expect(
      page.getByRole('button', { name: '正在登录…', exact: true }),
    ).toBeDisabled();
    await page.keyboard.press('Enter');
    expect(logins).toBe(2);
    release.release();
    const me = (await (await profile).json()).data as {
      id: string;
    };
    await expect(
      page.getByRole('heading', { name: '个人资料', exact: true }),
    ).toBeVisible();
    phase('routes-direct');
    const routes = [
      ['/account', '个人资料'],
      ['/password', '修改密码'],
      ['/users', '用户管理'],
      [`/users/${me.id}`, 'Browser job administrator'],
      ['/sessions', '我的登录会话'],
      [`/users/${me.id}/sessions`, '用户登录会话'],
      ['/tokens', '我的 API Token'],
      [`/users/${me.id}/tokens`, '用户 API Token'],
      ['/audit', '安全审计'],
    ] as const;
    for (const [path, heading] of routes) {
      const previous = refreshes;
      const refreshed = page.waitForResponse(
        (r) => r.url().endsWith('/auth/refresh') && r.status() === 200,
      );
      const navigation = await page.goto(path);
      expect(navigation?.status()).toBe(200);
      await refreshed;
      await expect(
        page.getByRole('heading', { name: heading, exact: true, level: 1 }),
      ).toBeVisible();
      await expect(
        page.getByRole('status').filter({ hasText: /^正在读取/ }),
      ).toHaveCount(0);
      expect(refreshes).toBe(previous + 1);
      expect(new URL(page.url()).pathname).toBe(path);
      await width();
    }
    expect(refreshes).toBe(9);
    phase('routes-pagination');
    type MetadataPage = {
      items: { id: string }[];
      total: number;
      page: number;
      page_size: number;
    };
    const read = (path: string, number: number) =>
      page.waitForResponse((r) => {
        const url = new URL(r.url());
        return (
          url.pathname === `/api/v1${path}` &&
          url.searchParams.get('page') === String(number) &&
          r.status() === 200
        );
      });
    const pagination = async (path: string, menu: string, label: string) => {
      const response = read(path, 1);
      await page.getByRole('link', { name: menu, exact: true }).click();
      const first: MetadataPage = (await (await response).json()).data;
      expect(first.total).toBeGreaterThan(20);
      const pages = Math.ceil(first.total / 20);
      expect(pages).toBeLessThanOrEqual(20);
      const pager = page.getByRole('navigation', { name: label, exact: true });
      const ids: string[] = [];
      const check = async (data: MetadataPage, number: number) => {
        expect(data.page).toBe(number);
        expect(data.page_size).toBe(20);
        expect(data.total).toBe(first.total);
        if (path === '/security/audit-events') {
          const keys = [
            'id',
            'actor_id',
            'actor_type',
            'action',
            'target_id',
            'outcome',
            'occurred_at',
            'request_id',
          ].sort();
          expect(
            data.items.every(
              (item) =>
                JSON.stringify(Object.keys(item).sort()) ===
                JSON.stringify(keys),
            ),
          ).toBe(true);
        }
        expect(data.items.length).toBe(
          Math.min(20, first.total - (number - 1) * 20),
        );
        await expect(
          pager.getByText(`第${number}页 · 共${first.total}项`, {
            exact: true,
          }),
        ).toBeVisible();
        await expect(page.getByRole('listitem')).toHaveCount(data.items.length);
        await expect(
          pager.getByRole('button', { name: '上一页', exact: true }),
        ).toBeEnabled({ enabled: number !== 1 });
        await expect(
          pager.getByRole('button', { name: '下一页', exact: true }),
        ).toBeEnabled({ enabled: number !== pages });
      };
      await check(first, 1);
      ids.push(...first.items.map((item) => item.id));
      for (let number = 2; number <= pages; number += 1) {
        const response = read(path, number);
        await pager
          .getByRole('button', { name: '下一页', exact: true })
          .click();
        const data: MetadataPage = (await (await response).json()).data;
        await check(data, number);
        ids.push(...data.items.map((item) => item.id));
      }
      expect(ids.length).toBe(first.total);
      expect(new Set(ids).size).toBe(first.total);
      for (let number = pages - 1; number >= 1; number -= 1) {
        const response = read(path, number);
        await pager
          .getByRole('button', { name: '上一页', exact: true })
          .click();
        const data: MetadataPage = (await (await response).json()).data;
        await check(data, number);
        expect(data.items.map((item) => item.id)).toEqual(
          ids.slice((number - 1) * 20, number * 20),
        );
      }
      return first;
    };
    const recover = async (
      path: string,
      button: string,
      data: MetadataPage,
    ) => {
      let requests = 0;
      const listener = (r: import('@playwright/test').Request) => {
        if (new URL(r.url()).pathname === `/api/v1${path}`) requests += 1;
      };
      page.on('request', listener);
      await page.route(`**/api/v1${path}?*`, (route) => route.abort('failed'), {
        times: 1,
      });
      await page.getByRole('button', { name: button, exact: true }).click();
      await expect(
        page.getByText('连接中断，操作结果尚未确认。请重新登录核对。', {
          exact: true,
        }),
      ).toBeVisible();
      await expect(page.getByRole('listitem')).toHaveCount(0);
      await expect(
        page.getByText(data.items[0]!.id, { exact: true }),
      ).toHaveCount(0);
      expect(requests).toBe(1);
      const response = read(path, 1);
      await page.getByRole('button', { name: button, exact: true }).click();
      const restored: MetadataPage = (await (await response).json()).data;
      expect(restored.items.map((item) => item.id)).toEqual(
        data.items.map((item) => item.id),
      );
      await expect(page.getByRole('listitem')).toHaveCount(data.items.length);
      await expect(page.getByRole('alert')).toHaveCount(0);
      expect(requests).toBe(2);
      page.off('request', listener);
    };
    const sessions = await pagination('/me/sessions', '登录会话', '会话分页');
    phase('routes-recovery');
    await recover('/me/sessions', '刷新会话', sessions);
    phase('routes-pagination');
    const audit = await pagination(
      '/security/audit-events',
      '安全审计',
      '审计分页',
    );
    phase('routes-recovery');
    await recover('/security/audit-events', '刷新审计', audit);
    phase('routes-keyboard');
    await page.getByRole('link', { name: '用户管理', exact: true }).click();
    await page
      .getByRole('link', { name: 'Browser job administrator', exact: true })
      .click();
    const adjust = page.getByRole('button', { name: '调整角色', exact: true });
    await adjust.focus();
    await page.keyboard.press('Enter');
    const confirmation = page.getByRole('group', {
      name: '确认账号操作',
      exact: true,
    });
    await expect(
      confirmation.getByText('确认调整角色', { exact: true }),
    ).toBeVisible();
    await page.getByRole('button', { name: '取消操作', exact: true }).focus();
    await page.keyboard.press('Enter');
    await expect(confirmation).toHaveCount(0);
    phase('routes-empty');
    await page.getByRole('link', { name: '用户管理', exact: true }).click();
    await page
      .getByRole('link', { name: 'Browser device', exact: true })
      .click();
    await page.getByRole('link', { name: '查看用户会话', exact: true }).click();
    await expect(
      page.getByText('当前页没有登录会话。', { exact: true }),
    ).toBeVisible();
    await expect(page.getByRole('listitem')).toHaveCount(0);
    const emptyPager = page.getByRole('navigation', {
      name: '会话分页',
      exact: true,
    });
    await expect(
      emptyPager.getByText('第1页 · 共0项', { exact: true }),
    ).toBeVisible();
    await expect(
      emptyPager.getByRole('button', { name: '上一页', exact: true }),
    ).toBeDisabled();
    await expect(
      emptyPager.getByRole('button', { name: '下一页', exact: true }),
    ).toBeDisabled();
    await width();
    expect(writes).toBe(0);
    expect(unsafeTarget).toBe(false);
    expect(logins).toBe(2);
    expect(refreshes).toBe(9);
    expect(
      await page.evaluate(() => localStorage.length + sessionStorage.length),
    ).toBe(0);
    phase('routes-logout');
    await page.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
  } finally {
    release.release();
  }
});
