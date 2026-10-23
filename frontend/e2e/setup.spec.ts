import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';

test('B24-AUTO automatic first setup unknown commit HTTPS and restart', async ({
  page,
  context,
}) => {
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const credentials: {
    setup_code: string;
    username: string;
    password: string;
  } = JSON.parse(readFileSync('/credentials/appliance.json', 'utf8'));
  phase('appliance-setup');
  const landing = await page.goto('/');
  expect(landing?.status()).toBe(200);
  if (process.env.AUTO_PHASE !== 'restart') {
    await expect(page.getByLabel('一次性设置码')).toBeVisible();
    const closed = await context.request.get('/api/v1/me');
    test.info().annotations.push({
      type: 'appliance-http-status',
      description: String(closed.status()),
    });
    expect(closed.status()).toBe(503);
    await page.goto('/setup');
    await expect(
      page.getByRole('heading', { name: '初始化 API 工作空间' }),
    ).toBeVisible();
    await page.getByLabel('一次性设置码').fill(credentials.setup_code);
    await page.getByLabel('管理员账号').fill(credentials.username);
    await page.getByLabel('显示名称').fill('自动部署验收');
    await page.getByLabel('管理员密码').fill(credentials.password);
    await page.getByLabel('确认密码').fill(credentials.password);
    await page.route('**/api/v1/setup/administrator', async (route) => {
      const committed = await route.fetch();
      expect(committed.status()).toBe(200);
      await route.abort('failed');
    });
    await page.getByRole('button', { name: '创建超级管理员' }).click();
    await expect(
      page.getByText('初始化结果尚未确认，请先核对状态，不要重复提交。'),
    ).toBeVisible();
    await expect(page.getByLabel('一次性设置码')).toHaveValue('');
    await expect(page.getByLabel('管理员密码')).toHaveValue('');
    await expect(
      page.getByRole('button', { name: '创建超级管理员' }),
    ).toBeDisabled();
    await page.getByRole('button', { name: '核对初始化状态' }).click();
    await page.unroute('**/api/v1/setup/administrator');
  } else {
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await page.goto('/login');
    await expect(
      page.getByRole('heading', { name: '初始化 API 工作空间' }),
    ).toHaveCount(0);
  }
  phase('appliance-login');
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  await page.getByLabel('账号', { exact: true }).fill(credentials.username);
  await page.getByLabel('密码', { exact: true }).fill(credentials.password);
  await page.getByRole('button', { name: '登录', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  const cookie = (await context.cookies()).find((value) =>
    value.name.includes('refresh'),
  );
  expect(
    Boolean(cookie?.secure && cookie.httpOnly && cookie.sameSite === 'Strict'),
  ).toBe(true);
  const other = await context.newPage();
  await other.goto('/account');
  await expect(
    other.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  await other.close();
  phase('appliance-protocol');
  for (const path of [
    '/api/missing',
    '/api/v1/missing',
    '/docs',
    '/openapi.json',
    '/config/app/environment.json',
    '/.env',
    '/backups/example',
  ]) {
    expect((await context.request.get(path)).status()).toBe(404);
  }
  expect(
    (await context.request.get('/api/v1/setup/status')).headers()[
      'cache-control'
    ],
  ).toBe('no-store');
  const oversized = await context.request.post('/api/v1/devices', {
    data: 'x'.repeat(16385),
    headers: { 'Content-Type': 'application/json' },
  });
  expect(oversized.status()).toBe(413);
  expect(
    await page.evaluate(() => localStorage.length + sessionStorage.length),
  ).toBe(0);
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
});
