import { readFileSync } from 'node:fs';
import { randomBytes } from 'node:crypto';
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

test('B10-MACHINE delegated token status and audit lifecycle', async ({
  page,
  context,
}) => {
  test.setTimeout(120_000);
  const phase = (value: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description: value });
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  phase('create-machine');
  await page.goto('/login');
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  await page.getByLabel('账号', { exact: true }).fill(admin.username);
  await page.getByLabel('密码', { exact: true }).fill(admin.password);
  await page.getByRole('button', { name: '登录', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  await page.getByRole('link', { name: '用户管理', exact: true }).click();
  await page.getByRole('button', { name: '创建用户', exact: true }).click();
  await page.getByLabel('新账号', { exact: true }).fill('browser_device');
  await page.getByLabel('显示名称', { exact: true }).fill('Browser device');
  await page.getByLabel('角色', { exact: true }).selectOption('api_user');
  await page.getByRole('button', { name: '确认创建', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: '用户已创建', exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel('临时密码', { exact: true })).toHaveCount(0);
  await page
    .getByRole('button', { name: '完成并清除交付信息', exact: true })
    .click();
  const openTokens = async () => {
    await page
      .getByRole('link', { name: 'Browser device', exact: true })
      .click();
    await expect(
      page.getByRole('button', { name: '重置密码', exact: true }),
    ).toHaveCount(0);
    await page
      .getByRole('link', { name: '查看用户 Token', exact: true })
      .click();
  };
  const issue = async () => {
    await page.getByRole('button', { name: '签发 Token', exact: true }).click();
    await page
      .getByLabel('Token 名称', { exact: true })
      .fill('browser-device-token');
    await page.getByLabel('有效期（天）', { exact: true }).fill('1');
    await page.getByLabel('读取自身资料', { exact: true }).check();
    const response = page.waitForResponse(
      (item) =>
        new URL(item.url()).pathname.endsWith('/tokens') &&
        item.request().method() === 'POST',
    );
    await page.getByRole('button', { name: '确认签发', exact: true }).click();
    return (await response).status();
  };
  await openTokens();
  phase('delegated-denial');
  expect(await issue()).toBe(403);
  await expect(
    page.getByText('请先验证当前密码，再继续操作。', { exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel('API Token 原文', { exact: true })).toHaveCount(
    0,
  );
  await page.getByRole('button', { name: '取消签发', exact: true }).click();
  phase('reauthenticate');
  await page
    .getByRole('navigation', { name: '账号导航', exact: true })
    .getByRole('link', { name: '个人资料', exact: true })
    .click();
  await page.getByLabel('当前密码', { exact: true }).fill(admin.password);
  await page.getByRole('button', { name: '验证密码', exact: true }).click();
  await expect(
    page.getByText('密码验证完成，可以继续操作。', { exact: true }),
  ).toBeVisible();
  await page.getByRole('link', { name: '用户管理', exact: true }).click();
  await openTokens();
  phase('machine-token');
  expect(await issue()).toBe(201);
  const field = page.getByLabel('API Token 原文', { exact: true });
  await expect(field).toHaveAttribute('type', 'password');
  const token = await field.inputValue();
  const access = await page.evaluate(async (secret) => {
    const headers = { Authorization: `Bearer ${secret}` };
    const profile = await fetch('/api/v1/me', { headers });
    const body = await profile.json();
    const users = await fetch('/api/v1/users', { headers });
    const audit = await fetch('/api/v1/security/audit-events', { headers });
    return {
      profile: profile.status,
      restricted:
        body.data.principal_type === 'machine' &&
        body.data.actions.length === 1 &&
        body.data.actions[0] === 'profile.read' &&
        body.data.ranges['profile.read'].join(',') === 'self',
      users: users.status,
      audit: audit.status,
    };
  }, token);
  expect(access).toEqual({
    profile: 200,
    restricted: true,
    users: 403,
    audit: 403,
  });
  await page.getByRole('button', { name: '显示 Token', exact: true }).click();
  await expect(field).toHaveAttribute('type', 'text');
  await page
    .getByRole('button', { name: '完成并清除 Token 原文', exact: true })
    .click();
  await expect(field).toHaveCount(0);
  await page.getByRole('link', { name: '返回用户详情', exact: true }).click();
  const tokenStatus = () =>
    page.evaluate(
      async (secret) =>
        (
          await fetch('/api/v1/me', {
            headers: { Authorization: `Bearer ${secret}` },
          })
        ).status,
      token,
    );
  phase('disable-machine');
  await page.getByRole('button', { name: '禁用用户', exact: true }).click();
  await page.getByRole('button', { name: '确认执行', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '启用用户', exact: true }),
  ).toBeVisible();
  expect(await tokenStatus()).toBe(401);
  phase('enable-machine');
  await page.getByRole('button', { name: '启用用户', exact: true }).click();
  await page.getByRole('button', { name: '确认执行', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '禁用用户', exact: true }),
  ).toBeVisible();
  expect(await tokenStatus()).toBe(401);
  await page.getByRole('link', { name: '查看用户 Token', exact: true }).click();
  await expect(
    page.getByText('browser-device-token · 已撤销', { exact: true }),
  ).toBeVisible();
  phase('audit-read');
  const auditResponse = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/api/v1/security/audit-events' &&
      response.status() === 200,
  );
  await page.getByRole('link', { name: '安全审计', exact: true }).click();
  const audit = (await (await auditResponse).json()).data;
  expect(audit.page).toBe(1);
  expect(audit.page_size).toBe(20);
  expect(audit.items.length > 0).toBe(true);
  const keys = [
    'id',
    'actor_id',
    'actor_type',
    'action',
    'target_id',
    'outcome',
    'occurred_at',
    'request_id',
  ];
  expect(
    audit.items.every(
      (item: Record<string, unknown>) =>
        Object.keys(item).length === keys.length &&
        Object.keys(item).every((key) => keys.includes(key)),
    ),
  ).toBe(true);
  await expect(
    page.getByText('只读查看最小审计元数据，不提供修改、删除或原始敏感详情。', {
      exact: true,
    }),
  ).toBeVisible();
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  expect(
    (await context.cookies()).some((cookie) => cookie.name.includes('refresh')),
  ).toBe(false);
  expect(
    await page.evaluate(() => localStorage.length + sessionStorage.length),
  ).toBe(0);
});

test('B02-TEMP creation password scope token and current session', async ({
  page,
  context,
}) => {
  test.setTimeout(120_000);
  const phase = (value: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description: value });
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const username = 'browser_member';
  let password = randomBytes(36).toString('base64url');
  while (password.toLowerCase().includes('api'))
    password = randomBytes(36).toString('base64url');
  // Secrets stay only in process/browser memory. Reporter never prints assertions or DOM.
  let bearer = '';
  page.on('request', (request) => {
    if (request.url().endsWith('/api/v1/me'))
      bearer = request.headers().authorization ?? '';
  });
  const login = async (name: string, secret: string) => {
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await page.getByLabel('账号', { exact: true }).fill(name);
    await page.getByLabel('密码', { exact: true }).fill(secret);
    await page.getByRole('button', { name: '登录', exact: true }).click();
  };
  phase('create-user');
  await page.goto('/login');
  await login(admin.username, admin.password);
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  await page.getByRole('link', { name: '用户管理', exact: true }).click();
  await page.getByRole('button', { name: '创建用户', exact: true }).click();
  await page.getByLabel('新账号', { exact: true }).fill(username);
  await page.getByLabel('显示名称', { exact: true }).fill('Browser member');
  await page.getByLabel('角色', { exact: true }).selectOption('user');
  const created = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/users') &&
      response.request().method() === 'POST',
  );
  await page.getByRole('button', { name: '确认创建', exact: true }).click();
  expect((await created).status()).toBe(201);
  await expect(
    page.getByRole('heading', { name: '用户已创建', exact: true }),
  ).toBeVisible();
  const field = page.getByLabel('临时密码', { exact: true });
  await expect(field).toHaveAttribute('type', 'password');
  const temporary = await field.inputValue();
  expect(Boolean(temporary && temporary.length >= 15)).toBe(true);
  await page.getByRole('button', { name: '显示密码', exact: true }).click();
  await expect(field).toHaveAttribute('type', 'text');
  await page
    .getByRole('button', { name: '完成并清除交付信息', exact: true })
    .click();
  await expect(field).toHaveCount(0);
  await expect(
    page.getByRole('link', { name: 'Browser member', exact: true }),
  ).toBeVisible();
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await login(username, temporary);
  phase('temporary-scope');
  await expect(
    page.getByRole('heading', { name: '设置你的新密码', exact: true }),
  ).toBeVisible();
  let forbiddenReads = 0;
  const watch = (request: import('@playwright/test').Request) => {
    const path = new URL(request.url()).pathname;
    if (
      [
        '/api/v1/users',
        '/api/v1/roles',
        '/api/v1/me/sessions',
        '/api/v1/security/audit-events',
      ].includes(path) ||
      /^\/api\/v1\/users\/[^/]+\/tokens/.test(path)
    )
      forbiddenReads += 1;
  };
  page.on('request', watch);
  for (const path of ['/users', '/sessions', '/tokens', '/audit']) {
    await page.goto(path);
    await expect(
      page.getByRole('heading', { name: '设置你的新密码', exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole('link', { name: '登录会话', exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole('link', { name: 'API Token', exact: true }),
    ).toHaveCount(0);
  }
  expect(forbiddenReads).toBe(0);
  page.off('request', watch);
  const temporaryBearer = bearer;
  phase('change-password');
  await page.getByLabel('临时密码', { exact: true }).fill(temporary);
  await page.getByLabel('新密码', { exact: true }).fill(password);
  await page.getByLabel('确认新密码', { exact: true }).fill(password);
  const changed = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/me/password') &&
      response.request().method() === 'PUT',
  );
  await page.getByRole('button', { name: '保存新密码', exact: true }).click();
  expect((await changed).status()).toBe(200);
  expect(
    await page.evaluate(
      async (authorization) =>
        (
          await fetch('/api/v1/me', {
            headers: { Authorization: authorization },
          })
        ).status,
      temporaryBearer,
    ),
  ).toBe(401);
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  expect(
    (await context.cookies()).some((cookie) => cookie.name.includes('refresh')),
  ).toBe(false);
  await login(username, password);
  phase('user-scope');
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  await expect(page.getByText('普通用户', { exact: true })).toBeVisible();
  const ordinaryBearer = bearer;
  expect(ordinaryBearer.startsWith('Bearer ')).toBe(true);
  // Real authenticated requests independently prove rejection, not merely hidden buttons.
  const denied = await page.evaluate(async (authorization) => {
    const headers = {
      Authorization: authorization,
      'Content-Type': 'application/json',
    };
    const audit = await fetch('/api/v1/security/audit-events', { headers });
    const create = await fetch('/api/v1/users', {
      method: 'POST',
      headers,
      body: JSON.stringify({
        username: 'blocked_member',
        display_name: 'Blocked member',
        role_code: 'user',
      }),
    });
    return [audit.status, create.status];
  }, ordinaryBearer);
  expect(denied).toEqual([403, 403]);
  await page.getByRole('link', { name: '用户管理', exact: true }).click();
  await expect(
    page.getByRole('link', { name: 'Browser member', exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole('button', { name: '创建用户', exact: true }),
  ).toHaveCount(0);
  await expect(page.getByText('browser_admin', { exact: true })).toHaveCount(0);
  await expect(
    page.getByRole('link', { name: '安全审计', exact: true }),
  ).toHaveCount(0);
  phase('issue-token');
  await page.getByRole('link', { name: 'API Token', exact: true }).click();
  await page.getByRole('button', { name: '签发 Token', exact: true }).click();
  await page
    .getByLabel('Token 名称', { exact: true })
    .fill('browser-self-token');
  await page.getByLabel('有效期（天）', { exact: true }).fill('1');
  await page.getByLabel('读取自身资料', { exact: true }).check();
  await page.getByRole('button', { name: '确认签发', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: 'Token 已签发', exact: true }),
  ).toBeVisible();
  const tokenField = page.getByLabel('API Token 原文', { exact: true });
  await expect(tokenField).toHaveAttribute('type', 'password');
  const token = await tokenField.inputValue();
  expect(Boolean(token)).toBe(true);
  const access = await page.evaluate(async (secret) => {
    const headers = { Authorization: `Bearer ${secret}` };
    const profile = await fetch('/api/v1/me', { headers });
    const data = await profile.json();
    const users = await fetch('/api/v1/users', { headers });
    return {
      profile: profile.status,
      restricted:
        data.data.principal_type === 'human' &&
        data.data.actions.length === 1 &&
        data.data.actions[0] === 'profile.read' &&
        data.data.ranges['profile.read'].join(',') === 'self',
      users: users.status,
    };
  }, token);
  expect(access).toEqual({ profile: 200, restricted: true, users: 403 });
  await page.getByRole('button', { name: '显示 Token', exact: true }).click();
  await expect(tokenField).toHaveAttribute('type', 'text');
  await page
    .getByRole('button', { name: '完成并清除 Token 原文', exact: true })
    .click();
  await expect(tokenField).toHaveCount(0);
  phase('revoke-token');
  await page.getByRole('button', { name: '撤销此 Token', exact: true }).click();
  await page
    .getByRole('button', { name: '确认撤销 Token', exact: true })
    .click();
  await expect(
    page.getByText('browser-self-token · 已撤销', { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole('heading', { name: '我的 API Token', exact: true }),
  ).toBeVisible();
  const revokedAccess = await page.evaluate(
    async (secret) =>
      (
        await fetch('/api/v1/me', {
          headers: { Authorization: `Bearer ${secret}` },
        })
      ).status,
    token,
  );
  expect(revokedAccess).toBe(401);
  phase('revoke-session');
  await page.getByRole('link', { name: '登录会话', exact: true }).click();
  await page.getByRole('button', { name: '撤销当前登录', exact: true }).click();
  await page.getByRole('button', { name: '确认撤销', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  expect(
    (await context.cookies()).some((cookie) => cookie.name.includes('refresh')),
  ).toBe(false);
  expect(
    await page.evaluate(() => localStorage.length + sessionStorage.length),
  ).toBe(0);
});
