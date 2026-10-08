import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';

test('B01-BASE real HTTPS login refresh and logout', async ({
  page,
  context,
}) => {
  const phase = (value: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description: value });
  };
  phase('startup');
  expect(process.getuid?.()).toBe(1000);
  expect(context.browser()?.version().startsWith('156.')).toBe(true);
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  let refreshes = 0;
  page.on('response', (response) => {
    if (response.url().endsWith('/auth/refresh') && response.status() === 200)
      refreshes += 1;
  });
  await page.goto('/login');
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  await page.getByLabel('账号', { exact: true }).fill(admin.username);
  await page.getByLabel('密码', { exact: true }).fill(admin.password);
  phase('login');
  await page.getByRole('button', { name: '登录', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  phase('cookie');
  const before = (await context.cookies()).find((cookie) =>
    cookie.name.includes('refresh'),
  );
  expect(
    Boolean(
      before &&
      before.secure &&
      before.httpOnly &&
      before.sameSite === 'Strict' &&
      before.path === '/',
    ),
  ).toBe(true);
  expect(await page.evaluate(() => document.cookie.includes('refresh'))).toBe(
    false,
  );
  expect(
    await page.evaluate(() => localStorage.length + sessionStorage.length),
  ).toBe(0);
  phase('refresh');
  await page.reload();
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  expect(refreshes).toBe(1);
  const after = (await context.cookies()).find((cookie) =>
    cookie.name.includes('refresh'),
  );
  expect(Boolean(after && before && after.value !== before.value)).toBe(true);
  phase('logout');
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
  expect(
    (await context.cookies()).some((cookie) => cookie.name.includes('refresh')),
  ).toBe(false);
  phase('reload-after-logout');
  await page.reload();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  expect(refreshes).toBe(1);
});
