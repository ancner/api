import { readFileSync, writeFileSync, existsSync } from 'node:fs';
import { test, expect, request as apiRequests } from '@playwright/test';
import { openAccount } from './account';

test('B03-WHOLE committed refresh loses headers and body with explicit session cleanup', async ({
  page,
  context,
}) => {
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const login = async () => {
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await page.getByLabel('账号', { exact: true }).fill(admin.username);
    await page.getByLabel('密码', { exact: true }).fill(admin.password);
    const profile = page.waitForResponse(
      (response) =>
        response.url().endsWith('/api/v1/me') && response.status() === 200,
    );
    await page.getByRole('button', { name: '登录', exact: true }).click();
    return (await profile).request().headers().authorization ?? '';
  };
  const access = (bearer: string) =>
    page.evaluate(
      async (authorization) =>
        (
          await fetch('/api/v1/me', {
            headers: { Authorization: authorization },
          })
        ).status,
      bearer,
    );
  phase('whole-login');
  await page.goto('/login');
  const old = await login();
  const before = (await context.cookies()).find((cookie) =>
    cookie.name.includes('refresh'),
  );
  expect(Boolean(before)).toBe(true);
  let attempts = 0;
  let committed = false;
  // Independent Cookie jar: an intercepted route.fetch would install Set-Cookie
  // in the browser even when delivery is aborted, so cannot model header loss.
  const isolated = await apiRequests.newContext({ ignoreHTTPSErrors: false });
  try {
    await page.route('**/api/v1/auth/refresh', async (route) => {
      attempts += 1;
      const original = route.request();
      const response = await isolated.post(original.url(), {
        headers: await original.allHeaders(),
        data: original.postData() ?? undefined,
        maxRetries: 0,
        maxRedirects: 0,
      });
      committed = response.status() === 200;
      await response.dispose();
      // Neither response headers nor body reach the real browser request.
      await route.abort('failed');
    });
    phase('whole-loss');
    await page.reload();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(committed).toBe(true);
    expect(attempts).toBe(1);
    const after = (await context.cookies()).find((cookie) =>
      cookie.name.includes('refresh'),
    );
    expect(Boolean(before && after && before.value === after.value)).toBe(true);
    await expect(
      page.getByRole('link', { name: '用户管理', exact: true }),
    ).toHaveCount(0);
    expect(
      await page.evaluate(() => localStorage.length + sessionStorage.length),
    ).toBe(0);
    expect(await access(old)).toBe(200);
    await page.unroute('**/api/v1/auth/refresh');
    phase('whole-recover');
    const current = await login();
    expect(attempts).toBe(1);
    expect(await access(current)).toBe(200);
    // Consumed old Cookie bootstrap rejects without revoking its server session.
    // A new login cannot claim the undelivered session was remotely logged out.
    expect(await access(old)).toBe(200);
    phase('whole-revoke');
    await page.getByRole('link', { name: '登录会话', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '撤销此登录', exact: true }),
    ).toHaveCount(1);
    await page.getByRole('button', { name: '撤销此登录', exact: true }).click();
    await page.getByRole('button', { name: '确认撤销', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '撤销此登录', exact: true }),
    ).toHaveCount(0);
    expect(await access(old)).toBe(401);
    expect(await access(current)).toBe(200);
    await page.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(
      (await context.cookies()).some((cookie) =>
        cookie.name.includes('refresh'),
      ),
    ).toBe(false);
  } finally {
    await page.unroute('**/api/v1/auth/refresh');
    await isolated.dispose();
  }
});

test('B14-OUTAGES real Redis PostgreSQL failure and explicit recovery', async ({
  page,
}) => {
  test.setTimeout(120_000);
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const signal = async (
    action: 'redis-down' | 'redis-up' | 'postgres-down' | 'postgres-up',
  ) => {
    writeFileSync('/tmp/browser-fault-request', action, { mode: 0o600 });
    await expect
      .poll(
        () =>
          existsSync('/tmp/browser-fault-ack')
            ? readFileSync('/tmp/browser-fault-ack', 'utf8')
            : '',
        { timeout: 40_000 },
      )
      .toBe(action);
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  await page.goto('/login');
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  await page.getByRole('button', { name: '登录', exact: true }).click();
  await expect(page.getByLabel('账号', { exact: true })).toBeFocused();
  await page.getByLabel('账号', { exact: true }).fill(admin.username);
  await page.getByLabel('密码', { exact: true }).fill(admin.password);
  phase('outage-redis-down');
  await signal('redis-down');
  const rejected = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/auth/context') &&
      response.status() === 503,
  );
  let contexts = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/api/v1/auth/context')) contexts += 1;
  });
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const failure = await rejected;
  expect(await failure.json()).toEqual({
    code: 503,
    message: 'Request rejected',
    data: { error_code: 'AUTH_UNAVAILABLE' },
  });
  expect(failure.headers()['cache-control']).toBe('no-store');
  await expect(
    page.getByText('服务暂时不可用，请稍后再试。', { exact: true }),
  ).toBeVisible();
  expect(await page.getByLabel('密码', { exact: true }).inputValue()).toBe('');
  expect(contexts).toBe(1);
  phase('outage-redis-up');
  await signal('redis-up');
  expect(contexts).toBe(1);
  // A fresh explicit login obtains a new prelogin after the volatile store restarts.
  await page.getByLabel('密码', { exact: true }).fill(admin.password);
  const profile = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/me') && response.status() === 200,
  );
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const original = (await profile).request().headers().authorization ?? '';
  await openAccount(page);
  phase('outage-postgres-down');
  await signal('postgres-down');
  let reads = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/api/v1/me')) reads += 1;
  });
  const denied = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/me') && response.status() === 503,
  );
  await page.getByRole('button', { name: '更新权限', exact: true }).click();
  const unavailable = await denied;
  expect(await unavailable.json()).toEqual({
    code: 503,
    message: 'Request rejected',
    data: { error_code: 'AUTH_UNAVAILABLE' },
  });
  await expect(
    page.getByRole('heading', { name: '暂时无法读取资料', exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole('link', { name: '用户管理', exact: true }),
  ).toHaveCount(0);
  expect(reads).toBe(1);
  phase('outage-postgres-up');
  await signal('postgres-up');
  expect(reads).toBe(1);
  const restored = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/me') && response.status() === 200,
  );
  await page.getByRole('button', { name: '重新读取', exact: true }).click();
  expect((await restored).request().headers().authorization).toBe(original);
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  expect(reads).toBe(2);
  phase('outage-layout');
  for (const width of [390, 1360]) {
    await page.setViewportSize({ width, height: 900 });
    for (const [navigation, heading] of [
      ['个人资料', '个人资料'],
      ['修改密码', '修改密码'],
      ['登录会话', '我的登录会话'],
      ['用户管理', '用户管理'],
      ['API Token', '我的 API Token'],
      ['安全审计', '安全审计'],
    ] as const) {
      // Narrow screens keep the sidebar behind the menu button; it stays open when the
      // chosen page is the one already shown (its close button is then present).
      const entry = page.getByRole('link', { name: navigation, exact: true });
      if (
        width < 768 &&
        (await page
          .getByRole('button', { name: '关闭导航', exact: true })
          .count()) === 0
      )
        await page
          .getByRole('button', { name: '打开导航', exact: true })
          .click();
      await entry.click();
      await expect(
        page.getByRole('heading', { name: heading, exact: true }),
      ).toBeVisible();
      expect(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
      ).toBe(true);
    }
  }
  phase('outage-logout');
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
});

test('B03-LOST committed refresh with missing response body and explicit login', async ({
  page,
  context,
}) => {
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const login = async () => {
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await page.getByLabel('账号', { exact: true }).fill(admin.username);
    await page.getByLabel('密码', { exact: true }).fill(admin.password);
    const profile = page.waitForResponse(
      (response) =>
        response.url().endsWith('/api/v1/me') && response.status() === 200,
    );
    await page.getByRole('button', { name: '登录', exact: true }).click();
    return (await profile).request().headers().authorization ?? '';
  };
  phase('refresh-loss-login');
  await page.goto('/login');
  const previous = await login();
  const before = (await context.cookies()).find((cookie) =>
    cookie.name.includes('refresh'),
  );
  let attempts = 0;
  let committed = false;
  await page.route('**/api/v1/auth/refresh', async (route) => {
    attempts += 1;
    const response = await route.fetch({ maxRetries: 0, maxRedirects: 0 });
    committed = response.status() === 200;
    const headers = response.headers();
    delete headers['content-length'];
    delete headers['content-encoding'];
    delete headers['transfer-encoding'];
    // Cookie headers arrive, but the committed response body is lost.
    await route.fulfill({ response, headers, body: '' });
    await response.dispose();
  });
  phase('refresh-loss-body');
  await page.reload();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  expect(committed).toBe(true);
  expect(attempts).toBe(1);
  await expect(
    page.getByRole('link', { name: '用户管理', exact: true }),
  ).toHaveCount(0);
  expect(
    await page.evaluate(() => localStorage.length + sessionStorage.length),
  ).toBe(0);
  const after = (await context.cookies()).find((cookie) =>
    cookie.name.includes('refresh'),
  );
  expect(Boolean(before && after && before.value !== after.value)).toBe(true);
  expect(
    await page.evaluate(
      async (bearer) =>
        (await fetch('/api/v1/me', { headers: { Authorization: bearer } }))
          .status,
      previous,
    ),
  ).toBe(200);
  await page.unroute('**/api/v1/auth/refresh');
  phase('refresh-loss-recover');
  const current = await login();
  expect(
    await page.evaluate(
      async ({ old, fresh }) => {
        const check = async (bearer: string) =>
          (await fetch('/api/v1/me', { headers: { Authorization: bearer } }))
            .status;
        return [await check(old), await check(fresh)];
      },
      { old: previous, fresh: current },
    ),
  ).toEqual([401, 200]);
  expect(attempts).toBe(1);
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  expect(
    (await context.cookies()).some((cookie) => cookie.name.includes('refresh')),
  ).toBe(false);
});
