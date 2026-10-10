import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';

test('B11-PASSWORD lost create reset and missing password explicit recovery', async ({
  page,
  browser,
}) => {
  test.setTimeout(120_000);
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const root: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  phase('password-login');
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
  await page.getByLabel('当前密码', { exact: true }).fill(root.password);
  await page.getByRole('button', { name: '验证密码', exact: true }).click();
  await expect(
    page.getByText('密码验证完成，可以继续操作。', { exact: true }),
  ).toBeVisible();
  let creates = 0;
  let resets = 0;
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname;
    if (path === '/api/v1/users' && request.method() === 'POST') creates += 1;
    if (path.endsWith('/password-reset') && request.method() === 'POST')
      resets += 1;
  });
  for (const [index, mode] of ['lost', 'incomplete'].entries()) {
    const username = `browser_password_${mode}`;
    const display = `Browser password ${mode}`;
    let original = '';
    let id = '';
    phase('password-create');
    await page.getByRole('link', { name: '用户管理', exact: true }).click();
    await page.route('**/api/v1/users', async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      const response = await route.fetch({ maxRetries: 0, maxRedirects: 0 });
      expect(response.status()).toBe(201);
      const body = await response.json();
      original = body.data.temporary_password;
      id = body.data.id;
      if (mode === 'lost') await route.abort('failed');
      else {
        delete body.data.temporary_password;
        const headers = response.headers();
        delete headers['content-length'];
        delete headers['content-encoding'];
        delete headers['transfer-encoding'];
        await route.fulfill({ response, headers, json: body });
      }
      await response.dispose();
    });
    await page.getByRole('button', { name: '创建用户', exact: true }).click();
    await page.getByLabel('新账号', { exact: true }).fill(username);
    await page.getByLabel('显示名称', { exact: true }).fill(display);
    await page.getByLabel('角色', { exact: true }).selectOption('user');
    const received =
      mode === 'incomplete'
        ? page.waitForResponse(
            (r) =>
              r.url().endsWith('/api/v1/users') &&
              r.request().method() === 'POST',
          )
        : undefined;
    await page.getByRole('button', { name: '确认创建', exact: true }).click();
    await expect(
      page.getByRole('heading', { name: '开户结果尚未确认', exact: true }),
    ).toBeVisible();
    expect(creates).toBe(index + 1);
    await expect(page.getByLabel('临时密码', { exact: true })).toHaveCount(0);
    await expect(
      page.getByRole('button', { name: '确认创建', exact: true }),
    ).toHaveCount(0);
    if (received) {
      const response = await received;
      expect(response.status()).toBe(201);
      expect('temporary_password' in (await response.json()).data).toBe(false);
    }
    await page.unroute('**/api/v1/users');
    await page
      .getByRole('button', { name: '核对用户列表', exact: true })
      .click();
    await expect(
      page.getByRole('link', { name: display, exact: true }),
    ).toHaveCount(1);
    await page.getByRole('link', { name: display, exact: true }).click();
    await expect(
      page.getByRole('button', { name: '重置密码', exact: true }),
    ).toBeVisible();
    phase('password-reset');
    const path = `**/api/v1/users/${id}/password-reset`;
    if (mode === 'lost') {
      await page.route(path, async (route) => {
        const response = await route.fetch({ maxRetries: 0, maxRedirects: 0 });
        expect(response.status()).toBe(200);
        await route.abort('failed');
        await response.dispose();
      });
      await page.getByRole('button', { name: '重置密码', exact: true }).click();
      await page.getByRole('button', { name: '确认执行', exact: true }).click();
      await expect(
        page.getByRole('heading', { name: '修改结果尚未确认', exact: true }),
      ).toBeVisible();
      expect(resets).toBe(1);
      await expect(page.getByLabel('新临时密码', { exact: true })).toHaveCount(
        0,
      );
      await expect(
        page.getByRole('button', { name: '确认执行', exact: true }),
      ).toHaveCount(0);
      await page.unroute(path);
      await page
        .getByRole('button', { name: '刷新资料核对', exact: true })
        .click();
      await expect(
        page.getByRole('button', { name: '重置密码', exact: true }),
      ).toBeVisible();
      expect(resets).toBe(1);
    }
    await page.getByRole('button', { name: '重置密码', exact: true }).click();
    await page.getByRole('button', { name: '确认执行', exact: true }).click();
    const delivery = page.getByLabel('新临时密码', { exact: true });
    await expect(delivery).toHaveAttribute('type', 'password');
    const replacement = await delivery.inputValue();
    expect(replacement !== original).toBe(true);
    expect(resets).toBe(index + 2);
    await page
      .getByRole('button', { name: '完成并清除新密码', exact: true })
      .click();
    await expect(delivery).toHaveCount(0);
    phase('password-recover');
    const memberContext = await browser.newContext({
      baseURL: 'https://api.test:8443',
    });
    try {
      const member = await memberContext.newPage();
      await member.goto('/login');
      await expect(
        member.getByRole('button', { name: '登录', exact: true }),
      ).toBeEnabled();
      await member.getByLabel('账号', { exact: true }).fill(username);
      await member.getByLabel('密码', { exact: true }).fill(original);
      const denied = member.waitForResponse((r) =>
        r.url().endsWith('/auth/login'),
      );
      await member.getByRole('button', { name: '登录', exact: true }).click();
      expect((await denied).status()).toBe(401);
      await expect(member.getByLabel('密码', { exact: true })).toHaveValue('');
      await member.getByLabel('密码', { exact: true }).fill(replacement);
      await member.getByRole('button', { name: '登录', exact: true }).click();
      await expect(
        member.getByRole('heading', { name: '设置你的新密码', exact: true }),
      ).toBeVisible();
      await expect(
        member.getByRole('link', { name: '用户管理', exact: true }),
      ).toHaveCount(0);
      await member
        .getByRole('button', { name: '退出登录', exact: true })
        .click();
      await expect(
        member.getByRole('button', { name: '登录', exact: true }),
      ).toBeEnabled();
      expect(
        await member.evaluate(
          () => localStorage.length + sessionStorage.length,
        ),
      ).toBe(0);
    } finally {
      await memberContext.close();
    }
    expect(creates).toBe(index + 1);
  }
  phase('password-logout');
  expect(creates).toBe(2);
  expect(resets).toBe(3);
  expect(
    await page.evaluate(() => localStorage.length + sessionStorage.length),
  ).toBe(0);
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
});
