import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';

test('B14-RATE real peer limit no retry and natural window recovery', async ({
  page,
}) => {
  test.setTimeout(150_000);
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const root: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  phase('limit-denial');
  await page.goto('/login');
  let posts = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/auth/login') && request.method() === 'POST')
      posts += 1;
  });
  let limited = false;
  for (let attempt = 0; attempt < 31; attempt += 1) {
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    // Independent nonexistent names isolate the peer limit from the 5-failure account limit.
    await page
      .getByLabel('账号', { exact: true })
      .fill(`browser_limit_${attempt}`);
    await page.getByLabel('密码', { exact: true }).fill(root.password);
    const received = page.waitForResponse((r) =>
      r.url().endsWith('/auth/login'),
    );
    await page.getByRole('button', { name: '登录', exact: true }).click();
    const response = await received;
    expect(posts).toBe(attempt + 1);
    await expect(page.getByLabel('密码', { exact: true })).toHaveValue('');
    if (response.status() === 429) {
      expect(await response.json()).toEqual({
        code: 429,
        message: 'Request rejected',
        data: { error_code: 'RATE_LIMITED' },
      });
      expect(response.headers()['cache-control']).toBe('no-store');
      await expect(
        page.getByText('操作过于频繁，请稍后再试。', { exact: true }),
      ).toBeVisible();
      limited = true;
      break;
    }
    expect(response.status()).toBe(401);
  }
  expect(limited).toBe(true);
  const rejectedPosts = posts;
  await expect(
    page.getByRole('link', { name: '用户管理', exact: true }),
  ).toHaveCount(0);
  phase('limit-window');
  // Real server wall-clock TTL; no Redis edits, IP spoofing or reduced limit.
  await new Promise((resolve) => setTimeout(resolve, 61_000));
  expect(posts).toBe(rejectedPosts);
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  phase('limit-recover');
  await page.getByLabel('账号', { exact: true }).fill(root.username);
  await page.getByLabel('密码', { exact: true }).fill(root.password);
  const received = page.waitForResponse((r) => r.url().endsWith('/auth/login'));
  await page.getByRole('button', { name: '登录', exact: true }).click();
  expect((await received).status()).toBe(200);
  expect(posts).toBe(rejectedPosts + 1);
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  expect(
    await page.evaluate(() => localStorage.length + sessionStorage.length),
  ).toBe(0);
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
});
