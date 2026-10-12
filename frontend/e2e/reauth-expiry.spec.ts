import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';

test('B10-EXPIRY natural reauthentication expiry shared near-expiry refresh and recovery', async ({
  page,
  context,
}) => {
  test.setTimeout(690_000);
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const root: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  phase('expiry-login');
  await page.goto('/login');
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  await page.getByLabel('账号', { exact: true }).fill(root.username);
  await page.getByLabel('密码', { exact: true }).fill(root.password);
  await page.getByRole('button', { name: '登录', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  const reauthenticate = async () => {
    await page.getByLabel('当前密码', { exact: true }).fill(root.password);
    await page.getByRole('button', { name: '验证密码', exact: true }).click();
    await expect(
      page.getByText('密码验证完成，可以继续操作。', { exact: true }),
    ).toBeVisible();
    await expect(page.getByLabel('当前密码', { exact: true })).toHaveValue('');
  };
  await page.getByRole('link', { name: '用户管理', exact: true }).click();
  await page.getByRole('button', { name: '创建用户', exact: true }).click();
  await page.getByLabel('新账号', { exact: true }).fill('browser_expiry');
  await page.getByLabel('显示名称', { exact: true }).fill('Browser expiry');
  await page.getByLabel('角色', { exact: true }).selectOption('api_user');
  await page.getByRole('button', { name: '确认创建', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: '用户已创建', exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel('临时密码', { exact: true })).toHaveCount(0);
  await page
    .getByRole('button', { name: '完成并清除交付信息', exact: true })
    .click();
  await page
    .getByRole('navigation', { name: '账号导航', exact: true })
    .getByRole('link', { name: '个人资料', exact: true })
    .click();
  await reauthenticate();
  const before = (await context.cookies()).find((cookie) =>
    cookie.name.includes('refresh'),
  );
  let refreshes = 0;
  let issues = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/auth/refresh')) refreshes += 1;
    if (
      new URL(request.url()).pathname.endsWith('/tokens') &&
      request.method() === 'POST'
    )
      issues += 1;
  });
  let release = () => {};
  let started!: () => void;
  const began = new Promise<void>((resolve) => {
    started = resolve;
  });
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route('**/api/v1/auth/refresh', async (route) => {
    started();
    await gate;
    await route.continue();
  });
  phase('expiry-window');
  // Real server/browser time: five-minute proof expires before the ten-minute JWT.
  await new Promise((resolve) => setTimeout(resolve, 301_000));
  expect(refreshes).toBe(0);
  phase('expiry-near-refresh');
  // The existing timer starts refresh thirty seconds before the original JWT expires.
  await began;
  expect(refreshes).toBe(1);
  let reads = 0;
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname;
    if (
      request.method() === 'GET' &&
      ['/api/v1/users', '/api/v1/roles'].includes(path)
    )
      reads += 1;
  });
  const refresh = page.waitForResponse((response) =>
    response.url().endsWith('/auth/refresh'),
  );
  const users = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/api/v1/users' &&
      response.request().method() === 'GET',
  );
  const roles = page.waitForResponse((response) =>
    response.url().endsWith('/api/v1/roles'),
  );
  await page.getByRole('link', { name: '用户管理', exact: true }).click();
  await expect(page.getByText('正在读取角色…', { exact: true })).toBeVisible();
  await expect(page.getByText('正在读取用户…', { exact: true })).toBeVisible();
  expect(reads).toBe(0);
  expect(refreshes).toBe(1);
  release();
  expect((await refresh).status()).toBe(200);
  const userRead = await users;
  const roleRead = await roles;
  expect(userRead.status()).toBe(200);
  expect(roleRead.status()).toBe(200);
  expect(userRead.request().headers().authorization).toBe(
    roleRead.request().headers().authorization,
  );
  expect(reads).toBe(2);
  await page.unroute('**/api/v1/auth/refresh');
  expect(refreshes).toBe(1);
  const after = (await context.cookies()).find((cookie) =>
    cookie.name.includes('refresh'),
  );
  expect(Boolean(before && after && before.value !== after.value)).toBe(true);
  const openTokens = async () => {
    await page
      .getByRole('link', { name: 'Browser expiry', exact: true })
      .click();
    await page
      .getByRole('link', { name: '查看用户 Token', exact: true })
      .click();
  };
  const fill = async () => {
    await page.getByRole('button', { name: '签发 Token', exact: true }).click();
    await page
      .getByLabel('Token 名称', { exact: true })
      .fill('browser-expiry-token');
    await page.getByLabel('有效期（天）', { exact: true }).fill('1');
    await page.getByLabel('读取自身资料', { exact: true }).check();
  };
  await openTokens();
  phase('expiry-denied');
  await fill();
  const denied = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname.endsWith('/tokens') &&
      response.request().method() === 'POST',
  );
  await page.getByRole('button', { name: '确认签发', exact: true }).click();
  const failure = await denied;
  expect(failure.status()).toBe(403);
  expect(await failure.json()).toEqual({
    code: 403,
    message: 'Request rejected',
    data: { error_code: 'AUTH_REAUTH_REQUIRED' },
  });
  expect(failure.headers()['cache-control']).toBe('no-store');
  await expect(
    page.getByText('请先验证当前密码，再继续操作。', { exact: true }),
  ).toBeVisible();
  expect(issues).toBe(1);
  await expect(page.getByLabel('API Token 原文', { exact: true })).toHaveCount(
    0,
  );
  await page.getByRole('button', { name: '取消签发', exact: true }).click();
  await expect(
    page.getByText('browser-expiry-token · 有效', { exact: true }),
  ).toHaveCount(0);
  phase('expiry-recover');
  await page
    .getByRole('navigation', { name: '账号导航', exact: true })
    .getByRole('link', { name: '个人资料', exact: true })
    .click();
  await reauthenticate();
  await page.getByRole('link', { name: '用户管理', exact: true }).click();
  await openTokens();
  await fill();
  const accepted = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname.endsWith('/tokens') &&
      response.request().method() === 'POST',
  );
  await page.getByRole('button', { name: '确认签发', exact: true }).click();
  expect((await accepted).status()).toBe(201);
  const field = page.getByLabel('API Token 原文', { exact: true });
  await expect(field).toHaveAttribute('type', 'password');
  const token = await field.inputValue();
  const access = () =>
    page.evaluate(
      async (secret) =>
        (
          await fetch('/api/v1/me', {
            headers: { Authorization: `Bearer ${secret}` },
          })
        ).status,
      token,
    );
  expect(await access()).toBe(200);
  await page
    .getByRole('button', { name: '完成并清除 Token 原文', exact: true })
    .click();
  await expect(field).toHaveCount(0);
  await page.getByRole('button', { name: '撤销此 Token', exact: true }).click();
  await page
    .getByRole('button', { name: '确认撤销 Token', exact: true })
    .click();
  await expect(
    page.getByText('browser-expiry-token · 已撤销', { exact: true }),
  ).toBeVisible();
  expect(await access()).toBe(401);
  expect(issues).toBe(2);
  expect(refreshes).toBe(1);
  expect(
    await page.evaluate(() => localStorage.length + sessionStorage.length),
  ).toBe(0);
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  expect(
    (await context.cookies()).some((cookie) => cookie.name.includes('refresh')),
  ).toBe(false);
});
