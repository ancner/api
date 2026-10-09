import { readFileSync } from 'node:fs';
import { randomBytes } from 'node:crypto';
import { test, expect, type Page } from '@playwright/test';

test('B08-MANAGE administrator bounds reset conversion and other session', async ({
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
  const password = () => {
    let value = randomBytes(36).toString('base64url');
    while (value.toLowerCase().includes('api'))
      value = randomBytes(36).toString('base64url');
    return value;
  };
  const navigate = (target: Page, name: string) =>
    target
      .getByRole('navigation', { name: '账号导航', exact: true })
      .getByRole('link', { name, exact: true })
      .click();
  const login = async (
    target: Page,
    username: string,
    secret: string,
    temporary = false,
  ) => {
    await target.goto('/login');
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
    await expect(
      target.getByRole('heading', {
        name: temporary ? '设置你的新密码' : '个人资料',
        exact: true,
      }),
    ).toBeVisible();
    return {
      id: (await response.json()).data.id as string,
      bearer: response.request().headers().authorization ?? '',
    };
  };
  const reauthenticate = async (target: Page, secret: string) => {
    await navigate(target, '个人资料');
    await target.getByLabel('当前密码', { exact: true }).fill(secret);
    await target.getByRole('button', { name: '验证密码', exact: true }).click();
    await expect(
      target.getByText('密码验证完成，可以继续操作。', { exact: true }),
    ).toBeVisible();
  };
  const create = async (
    target: Page,
    username: string,
    display: string,
    role: string,
  ) => {
    await navigate(target, '用户管理');
    await target.getByRole('button', { name: '创建用户', exact: true }).click();
    await target.getByLabel('新账号', { exact: true }).fill(username);
    await target.getByLabel('显示名称', { exact: true }).fill(display);
    await target.getByLabel('角色', { exact: true }).selectOption(role);
    await target.getByRole('button', { name: '确认创建', exact: true }).click();
    const field = target.getByLabel('临时密码', { exact: true });
    await expect(field).toHaveAttribute('type', 'password');
    const secret = await field.inputValue();
    await target
      .getByRole('button', { name: '完成并清除交付信息', exact: true })
      .click();
    await expect(field).toHaveCount(0);
    return secret;
  };
  const change = async (target: Page, temporary: string, next: string) => {
    await target.getByLabel('临时密码', { exact: true }).fill(temporary);
    await target.getByLabel('新密码', { exact: true }).fill(next);
    await target.getByLabel('确认新密码', { exact: true }).fill(next);
    await target
      .getByRole('button', { name: '保存新密码', exact: true })
      .click();
    await expect(
      target.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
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
  const administratorContext = await browser.newContext({
    baseURL: 'https://api.test:8443',
  });
  const memberContext = await browser.newContext({
    baseURL: 'https://api.test:8443',
  });
  const otherContext = await browser.newContext({
    baseURL: 'https://api.test:8443',
  });
  try {
    phase('rate-window');
    // All test clients share the actual proxy peer: respect its production 30/60s auth budget.
    // Never reset counters, spoof addresses or relax the configured limiter.
    await new Promise<void>((resolve) => setTimeout(resolve, 60_000));
    phase('grant-admin');
    const rootIdentity = await login(page, root.username, root.password);
    await reauthenticate(page, root.password);
    phase('last-admin');
    await navigate(page, '用户管理');
    await page
      .getByRole('link', { name: 'Browser job administrator', exact: true })
      .click();
    const guarded = async (suffix: string, action: string) => {
      await page.getByRole('button', { name: action, exact: true }).click();
      if (suffix === 'role')
        await page.getByLabel('新角色', { exact: true }).selectOption('user');
      const response = page.waitForResponse(
        (item) =>
          new URL(item.url()).pathname ===
            `/api/v1/users/${rootIdentity.id}/${suffix}` &&
          item.request().method() === 'PUT',
      );
      await page.getByRole('button', { name: '确认执行', exact: true }).click();
      expect((await response).status()).toBe(409);
      await expect(
        page.getByText('必须保留至少一位可用超级管理员。', { exact: true }),
      ).toBeVisible();
      await page.getByRole('button', { name: '取消操作', exact: true }).click();
    };
    await guarded('status', '禁用用户');
    await guarded('role', '调整角色');
    expect(await status(page, rootIdentity.bearer)).toBe(200);
    phase('grant-admin');
    const adminTemporary = await create(
      page,
      'browser_manager',
      'Browser manager',
      'admin',
    );
    await page.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    const administrator = await administratorContext.newPage();
    const adminPassword = password();
    await login(administrator, 'browser_manager', adminTemporary, true);
    await change(administrator, adminTemporary, adminPassword);
    const adminIdentity = await login(
      administrator,
      'browser_manager',
      adminPassword,
    );
    phase('admin-bounds');
    await navigate(administrator, '用户管理');
    await expect(
      administrator.getByText(root.username, { exact: true }),
    ).toHaveCount(0);
    await expect(
      administrator.getByRole('link', { name: '安全审计', exact: true }),
    ).toHaveCount(0);
    await administrator
      .getByRole('button', { name: '创建用户', exact: true })
      .click();
    expect(
      await administrator
        .getByLabel('角色', { exact: true })
        .locator('option')
        .evaluateAll((options) =>
          options.map((option) => (option as HTMLOptionElement).value).sort(),
        ),
    ).toEqual(['api_user', 'user']);
    await administrator
      .getByRole('button', { name: '取消', exact: true })
      .click();
    const denied = await administrator.evaluate(
      async ({ authorization, target }) => {
        const headers = {
          Authorization: authorization,
          'Content-Type': 'application/json',
        };
        return [
          (await fetch(`/api/v1/users/${target}`, { headers })).status,
          (await fetch('/api/v1/security/audit-events', { headers })).status,
          (
            await fetch('/api/v1/users', {
              method: 'POST',
              headers,
              body: JSON.stringify({
                username: 'blocked_manager',
                display_name: 'Blocked manager',
                role_code: 'admin',
              }),
            })
          ).status,
        ];
      },
      { authorization: adminIdentity.bearer, target: rootIdentity.id },
    );
    expect(denied).toEqual([404, 403, 403]);
    phase('privileged-target');
    const mutationDenied = await administrator.evaluate(
      async ({ authorization, rootId, ownId }) => {
        const headers = {
          Authorization: authorization,
          'Content-Type': 'application/json',
        };
        const requests = [
          {
            target: rootId,
            suffix: 'status',
            method: 'PUT',
            body: { status: 'disabled' },
          },
          {
            target: rootId,
            suffix: 'role',
            method: 'PUT',
            body: { role_code: 'user' },
          },
          {
            target: rootId,
            suffix: 'password-reset',
            method: 'POST',
            body: {},
          },
          {
            target: ownId,
            suffix: 'status',
            method: 'PUT',
            body: { status: 'disabled' },
          },
        ];
        const results = [];
        for (const request of requests)
          results.push(
            (
              await fetch(`/api/v1/users/${request.target}/${request.suffix}`, {
                method: request.method,
                headers,
                body: JSON.stringify(request.body),
              })
            ).status,
          );
        return results;
      },
      {
        authorization: adminIdentity.bearer,
        rootId: rootIdentity.id,
        ownId: adminIdentity.id,
      },
    );
    expect(mutationDenied).toEqual([404, 404, 404, 403]);
    phase('own-other-session');
    const other = await otherContext.newPage();
    const otherIdentity = await login(other, 'browser_manager', adminPassword);
    await navigate(administrator, '登录会话');
    await administrator
      .getByRole('button', { name: '撤销此登录', exact: true })
      .click();
    await administrator
      .getByRole('button', { name: '确认撤销', exact: true })
      .click();
    await expect(
      administrator.getByRole('button', { name: '撤销此登录', exact: true }),
    ).toHaveCount(0);
    expect(await status(other, otherIdentity.bearer)).toBe(401);
    expect(await status(administrator, adminIdentity.bearer)).toBe(200);
    expect(
      (await administratorContext.cookies()).some((cookie) =>
        cookie.name.includes('refresh'),
      ),
    ).toBe(true);
    const memberTemporary = await create(
      administrator,
      'browser_managed',
      'Browser managed',
      'user',
    );
    const member = await memberContext.newPage();
    const firstPassword = password();
    await login(member, 'browser_managed', memberTemporary, true);
    await change(member, memberTemporary, firstPassword);
    const initial = await login(member, 'browser_managed', firstPassword);
    phase('privileged-grant');
    const grantDenied = await administrator.evaluate(
      async ({ authorization, target }) => {
        const headers = {
          Authorization: authorization,
          'Content-Type': 'application/json',
        };
        const results = [];
        for (const role of ['admin', 'super_admin'])
          results.push(
            (
              await fetch(`/api/v1/users/${target}/role`, {
                method: 'PUT',
                headers,
                body: JSON.stringify({ role_code: role }),
              })
            ).status,
          );
        return results;
      },
      { authorization: adminIdentity.bearer, target: initial.id },
    );
    expect(grantDenied).toEqual([403, 403]);
    await navigate(member, 'API Token');
    await member
      .getByRole('button', { name: '签发 Token', exact: true })
      .click();
    await member
      .getByLabel('Token 名称', { exact: true })
      .fill('browser-managed-token');
    await member.getByLabel('有效期（天）', { exact: true }).fill('1');
    await member.getByLabel('读取自身资料', { exact: true }).check();
    await member.getByRole('button', { name: '确认签发', exact: true }).click();
    const tokenField = member.getByLabel('API Token 原文', { exact: true });
    await expect(tokenField).toHaveAttribute('type', 'password');
    const token = `Bearer ${await tokenField.inputValue()}`;
    await member
      .getByRole('button', { name: '完成并清除 Token 原文', exact: true })
      .click();
    phase('reset-password');
    await reauthenticate(administrator, adminPassword);
    await navigate(administrator, '用户管理');
    await administrator
      .getByRole('link', { name: 'Browser managed', exact: true })
      .click();
    await administrator
      .getByRole('button', { name: '重置密码', exact: true })
      .click();
    await administrator
      .getByRole('button', { name: '确认执行', exact: true })
      .click();
    const reset = administrator.getByLabel('新临时密码', { exact: true });
    await expect(reset).toHaveAttribute('type', 'password');
    const resetTemporary = await reset.inputValue();
    await administrator
      .getByRole('button', { name: '完成并清除新密码', exact: true })
      .click();
    await expect(reset).toHaveCount(0);
    expect(await status(member, initial.bearer)).toBe(401);
    expect(await status(member, token)).toBe(200);
    const secondPassword = password();
    await login(member, 'browser_managed', resetTemporary, true);
    await change(member, resetTemporary, secondPassword);
    const active = await login(member, 'browser_managed', secondPassword);
    phase('other-session');
    await administrator
      .getByRole('link', { name: '查看用户会话', exact: true })
      .click();
    await administrator
      .getByRole('button', { name: '撤销此登录', exact: true })
      .click();
    await administrator
      .getByRole('button', { name: '确认撤销', exact: true })
      .click();
    await expect(
      administrator.getByRole('button', { name: '撤销此登录', exact: true }),
    ).toHaveCount(0);
    expect(await status(member, active.bearer)).toBe(401);
    expect(await status(member, token)).toBe(200);
    await expect(
      administrator.getByRole('button', { name: '退出登录', exact: true }),
    ).toBeEnabled();
    const converted = await login(member, 'browser_managed', secondPassword);
    phase('convert-machine');
    await administrator
      .getByRole('link', { name: '返回用户详情', exact: true })
      .click();
    await administrator
      .getByRole('button', { name: '调整角色', exact: true })
      .click();
    await administrator
      .getByLabel('新角色', { exact: true })
      .selectOption('api_user');
    await administrator
      .getByRole('button', { name: '确认执行', exact: true })
      .click();
    await expect(
      administrator.getByText('不使用登录密码', { exact: true }),
    ).toBeVisible();
    expect(await status(member, converted.bearer)).toBe(401);
    expect(await status(member, token)).toBe(401);
    phase('convert-human');
    await administrator
      .getByRole('button', { name: '调整角色', exact: true })
      .click();
    await administrator
      .getByLabel('新角色', { exact: true })
      .selectOption('user');
    await administrator
      .getByRole('button', { name: '确认执行', exact: true })
      .click();
    const convertedPassword = administrator.getByLabel('新临时密码', {
      exact: true,
    });
    await expect(convertedPassword).toHaveAttribute('type', 'password');
    expect(Boolean(await convertedPassword.inputValue())).toBe(true);
    await administrator
      .getByRole('button', { name: '完成并清除新密码', exact: true })
      .click();
    await expect(convertedPassword).toHaveCount(0);
    await expect(
      administrator.getByText('临时密码，待修改', { exact: true }),
    ).toBeVisible();
    expect(await status(member, token)).toBe(401);
    await administrator
      .getByRole('button', { name: '退出登录', exact: true })
      .click();
    await expect(
      administrator.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(
      (await administratorContext.cookies()).some((cookie) =>
        cookie.name.includes('refresh'),
      ),
    ).toBe(false);
  } finally {
    await otherContext.close();
    await memberContext.close();
    await administratorContext.close();
  }
});
