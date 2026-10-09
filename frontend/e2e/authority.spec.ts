import { readFileSync } from 'node:fs';
import { randomBytes } from 'node:crypto';
import { test, expect, type Page } from '@playwright/test';

test('B07-AUTHORITY remote disable recovery and cancelled old successful read', async ({
  page,
  browser,
}) => {
  test.setTimeout(120_000);
  const phase = (value: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description: value });
  };
  const root: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  let password = randomBytes(36).toString('base64url');
  while (password.toLowerCase().includes('api'))
    password = randomBytes(36).toString('base64url');
  const login = async (target: Page, username: string, secret: string) => {
    await expect(
      target.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await target.getByLabel('账号', { exact: true }).fill(username);
    await target.getByLabel('密码', { exact: true }).fill(secret);
    const profile = target.waitForResponse(
      (response) =>
        response.url().endsWith('/api/v1/me') && response.status() === 200,
    );
    await target.getByRole('button', { name: '登录', exact: true }).click();
    const response = await profile;
    return response.request().headers().authorization ?? '';
  };
  const status = (target: Page, bearer: string) =>
    target.evaluate(
      async (authorization) =>
        (
          await fetch('/api/v1/me', {
            headers: { Authorization: authorization },
          })
        ).status,
      bearer,
    );
  phase('authority-create');
  await page.goto('/login');
  await login(page, root.username, root.password);
  await page.getByRole('link', { name: '用户管理', exact: true }).click();
  await page.getByRole('button', { name: '创建用户', exact: true }).click();
  await page.getByLabel('新账号', { exact: true }).fill('browser_changed');
  await page.getByLabel('显示名称', { exact: true }).fill('Browser changed');
  await page.getByLabel('角色', { exact: true }).selectOption('user');
  await page.getByRole('button', { name: '确认创建', exact: true }).click();
  const field = page.getByLabel('临时密码', { exact: true });
  await expect(field).toHaveAttribute('type', 'password');
  const temporary = await field.inputValue();
  await page
    .getByRole('button', { name: '完成并清除交付信息', exact: true })
    .click();
  await page
    .getByRole('link', { name: 'Browser changed', exact: true })
    .click();
  const memberContext = await browser.newContext({
    baseURL: 'https://api.test:8443',
  });
  let release = () => {};
  try {
    const member = await memberContext.newPage();
    await member.goto('/login');
    await login(member, 'browser_changed', temporary);
    await expect(
      member.getByRole('heading', { name: '设置你的新密码', exact: true }),
    ).toBeVisible();
    await member.getByLabel('临时密码', { exact: true }).fill(temporary);
    await member.getByLabel('新密码', { exact: true }).fill(password);
    await member.getByLabel('确认新密码', { exact: true }).fill(password);
    await member
      .getByRole('button', { name: '保存新密码', exact: true })
      .click();
    const oldBearer = await login(member, 'browser_changed', password);
    await expect(
      member.getByRole('heading', { name: '个人资料', exact: true }),
    ).toBeVisible();
    phase('authority-hold-read');
    let ready!: () => void;
    let finished!: () => void;
    const fetched = new Promise<void>((resolve) => {
      ready = resolve;
    });
    const done = new Promise<void>((resolve) => {
      finished = resolve;
    });
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let oldRequest: import('@playwright/test').Request | undefined;
    let delivered = false;
    let unexpected = false;
    await member.route(
      '**/api/v1/users?*',
      async (route) => {
        oldRequest = route.request();
        const response = await route.fetch();
        expect(response.status()).toBe(200);
        ready();
        await gate;
        try {
          await route.fulfill({ response });
          delivered = true;
        } catch {
          unexpected = !oldRequest.failure();
        } finally {
          finished();
        }
      },
      { times: 1 },
    );
    await member.getByRole('link', { name: '用户管理', exact: true }).click();
    await fetched;
    phase('authority-disable');
    await page.getByRole('button', { name: '禁用用户', exact: true }).click();
    await page.getByRole('button', { name: '确认执行', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '启用用户', exact: true }),
    ).toBeVisible();
    expect(await status(member, oldBearer)).toBe(401);
    // A real protected request drives the application's own invalidation and query cancellation.
    await member.getByRole('link', { name: '登录会话', exact: true }).click();
    await expect(
      member.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await expect.poll(() => Boolean(oldRequest?.failure())).toBe(true);
    await expect(
      member.getByRole('link', { name: '用户管理', exact: true }),
    ).toHaveCount(0);
    phase('authority-enable');
    await page.getByRole('button', { name: '启用用户', exact: true }).click();
    await page.getByRole('button', { name: '确认执行', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '禁用用户', exact: true }),
    ).toBeVisible();
    expect(await status(member, oldBearer)).toBe(401);
    const recovered = await login(member, 'browser_changed', password);
    phase('authority-release-old');
    release();
    await done;
    expect(unexpected).toBe(false);
    // Fulfill may report success for a cancelled interception; cancellation is the evidence.
    expect(Boolean(oldRequest?.failure())).toBe(true);
    void delivered;
    await expect(
      member.getByRole('heading', { name: '个人资料', exact: true }),
    ).toBeVisible();
    expect(await status(member, recovered)).toBe(200);
    expect(await status(member, oldBearer)).toBe(401);
    await member.getByRole('link', { name: '用户管理', exact: true }).click();
    await expect(
      member.getByRole('link', { name: 'Browser changed', exact: true }),
    ).toBeVisible();
    await expect(
      member.getByRole('button', { name: '创建用户', exact: true }),
    ).toHaveCount(0);
    await expect(member.getByText(root.username, { exact: true })).toHaveCount(
      0,
    );
    expect(
      await member.evaluate(() => localStorage.length + sessionStorage.length),
    ).toBe(0);
    phase('authority-logout');
    await member.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(
      member.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(
      (await memberContext.cookies()).some((cookie) =>
        cookie.name.includes('refresh'),
      ),
    ).toBe(false);
    await page.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
  } finally {
    release();
    await memberContext.close();
  }
});

test('B07-ROLE live human role reduction preserves session and denies old authority', async ({
  page,
  browser,
}) => {
  test.setTimeout(120_000);
  const phase = (value: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description: value });
  };
  const root: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  let password = randomBytes(36).toString('base64url');
  while (password.toLowerCase().includes('api'))
    password = randomBytes(36).toString('base64url');
  const login = async (target: Page, username: string, secret: string) => {
    await expect(
      target.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await target.getByLabel('账号', { exact: true }).fill(username);
    await target.getByLabel('密码', { exact: true }).fill(secret);
    const response = target.waitForResponse(
      (item) => item.url().endsWith('/api/v1/me') && item.status() === 200,
    );
    await target.getByRole('button', { name: '登录', exact: true }).click();
    const result = await response;
    return {
      id: (await result.json()).data.id as string,
      bearer: result.request().headers().authorization ?? '',
    };
  };
  phase('role-create');
  await page.goto('/login');
  await login(page, root.username, root.password);
  await page.getByLabel('当前密码', { exact: true }).fill(root.password);
  await page.getByRole('button', { name: '验证密码', exact: true }).click();
  await expect(
    page.getByText('密码验证完成，可以继续操作。', { exact: true }),
  ).toBeVisible();
  await page.getByRole('link', { name: '用户管理', exact: true }).click();
  await page.getByRole('button', { name: '创建用户', exact: true }).click();
  await page.getByLabel('新账号', { exact: true }).fill('browser_reduced');
  await page.getByLabel('显示名称', { exact: true }).fill('Browser reduced');
  await page.getByLabel('角色', { exact: true }).selectOption('admin');
  await page.getByRole('button', { name: '确认创建', exact: true }).click();
  const temporary = await page
    .getByLabel('临时密码', { exact: true })
    .inputValue();
  await page
    .getByRole('button', { name: '完成并清除交付信息', exact: true })
    .click();
  await page
    .getByRole('link', { name: 'Browser reduced', exact: true })
    .click();
  const memberContext = await browser.newContext({
    baseURL: 'https://api.test:8443',
  });
  try {
    const member = await memberContext.newPage();
    await member.goto('/login');
    await login(member, 'browser_reduced', temporary);
    await member.getByLabel('临时密码', { exact: true }).fill(temporary);
    await member.getByLabel('新密码', { exact: true }).fill(password);
    await member.getByLabel('确认新密码', { exact: true }).fill(password);
    await member
      .getByRole('button', { name: '保存新密码', exact: true })
      .click();
    const original = await login(member, 'browser_reduced', password);
    await expect(member.getByText('管理员', { exact: true })).toBeVisible();
    await member.getByRole('link', { name: '用户管理', exact: true }).click();
    await member.getByRole('button', { name: '创建用户', exact: true }).click();
    await member.getByLabel('新账号', { exact: true }).fill('reduced_denied');
    await member.getByLabel('显示名称', { exact: true }).fill('Reduced denied');
    await member.getByLabel('角色', { exact: true }).selectOption('user');
    phase('role-reduce');
    await page.getByRole('button', { name: '调整角色', exact: true }).click();
    await page.getByLabel('新角色', { exact: true }).selectOption('user');
    await page.getByRole('button', { name: '确认执行', exact: true }).click();
    await expect(
      page.getByText('用户资料已更新。', { exact: true }),
    ).toBeVisible();
    const authority = await member.evaluate(
      async ({ bearer, own }) => {
        const headers = { Authorization: bearer };
        const profile = await fetch('/api/v1/me', { headers });
        const body = await profile.json();
        const users = await fetch('/api/v1/users', { headers });
        const listed = await users.json();
        return {
          status: profile.status,
          reduced:
            body.data.role === 'user' &&
            !body.data.actions.includes('user.create') &&
            body.data.ranges['user.read'].join(',') === 'self',
          onlyOwn:
            users.status === 200 &&
            listed.data.items.length === 1 &&
            listed.data.items[0].id === own,
        };
      },
      { bearer: original.bearer, own: original.id },
    );
    expect(authority).toEqual({ status: 200, reduced: true, onlyOwn: true });
    phase('role-denied-submit');
    let submissions = 0;
    member.on('request', (request) => {
      if (
        request.url().endsWith('/api/v1/users') &&
        request.method() === 'POST'
      )
        submissions += 1;
    });
    const denied = member.waitForResponse(
      (response) =>
        response.url().endsWith('/api/v1/users') &&
        response.request().method() === 'POST',
    );
    await member.getByRole('button', { name: '确认创建', exact: true }).click();
    expect((await denied).status()).toBe(403);
    expect(submissions).toBe(1);
    phase('role-in-page-reread');
    await member.evaluate(() => {
      Object.assign(window, { browserDocumentMarker: true });
    });
    const reread = member.waitForResponse(
      (response) =>
        response.url().endsWith('/api/v1/me') && response.status() === 200,
    );
    await member.getByRole('button', { name: '更新权限', exact: true }).click();
    expect((await reread).request().headers().authorization).toBe(
      original.bearer,
    );
    await expect(member.getByLabel('新账号', { exact: true })).toHaveCount(0);
    await expect(
      member.getByRole('button', { name: '创建用户', exact: true }),
    ).toHaveCount(0);
    expect(await member.evaluate(() => 'browserDocumentMarker' in window)).toBe(
      true,
    );
    // Same document, same session; permission refresh does not rotate the Cookie.
    for (const width of [390, 1360]) {
      await member.setViewportSize({ width, height: 900 });
      expect(
        await member.evaluate(
          () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
      ).toBe(true);
    }
    phase('role-reload');
    let refreshes = 0;
    member.on('response', (response) => {
      if (
        response.url().endsWith('/api/v1/auth/refresh') &&
        response.status() === 200
      )
        refreshes += 1;
    });
    const profile = member.waitForResponse(
      (response) =>
        response.url().endsWith('/api/v1/me') && response.status() === 200,
    );
    await member.reload();
    const updated = await profile;
    const current = updated.request().headers().authorization ?? '';
    await expect(
      member.getByRole('link', { name: 'Browser reduced', exact: true }),
    ).toBeVisible();
    await expect(
      member.getByRole('button', { name: '创建用户', exact: true }),
    ).toHaveCount(0);
    await expect(member.getByLabel('新账号', { exact: true })).toHaveCount(0);
    await expect(
      member.getByText('Browser changed', { exact: true }),
    ).toHaveCount(0);
    expect(refreshes).toBe(1);
    expect(submissions).toBe(1);
    const sessions = await member.evaluate(async (bearer) => {
      const response = await fetch('/api/v1/me/sessions', {
        headers: { Authorization: bearer },
      });
      const body = await response.json();
      return body.data.items.filter(
        (item: { is_current: boolean }) => item.is_current,
      ).length;
    }, current);
    expect(sessions).toBe(1);
    expect(
      await member.evaluate(() => localStorage.length + sessionStorage.length),
    ).toBe(0);
    phase('role-logout');
    await member.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(
      member.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(
      (await memberContext.cookies()).some((cookie) =>
        cookie.name.includes('refresh'),
      ),
    ).toBe(false);
    await page.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
  } finally {
    await memberContext.close();
  }
});
