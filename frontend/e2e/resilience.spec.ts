import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';

test('B11-WRITES real commits lost malformed responses and explicit recovery', async ({
  page,
}) => {
  test.setTimeout(120_000);
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  phase('write-login');
  await page.goto('/login');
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
  const me = await profile;
  const owner: string = (await me.json()).data.id;
  const bearer = me.request().headers().authorization ?? '';
  const path = `/api/v1/users/${owner}/tokens`;
  await page.getByRole('link', { name: 'API Token', exact: true }).click();
  let posts = 0;
  let deletes = 0;
  page.on('request', (request) => {
    if (new URL(request.url()).pathname === path && request.method() === 'POST')
      posts += 1;
    if (
      new URL(request.url()).pathname.startsWith(`${path}/`) &&
      request.method() === 'DELETE'
    )
      deletes += 1;
  });
  const fill = async (name: string) => {
    await page.getByRole('button', { name: '签发 Token', exact: true }).click();
    await page.getByLabel('Token 名称', { exact: true }).fill(name);
    await page.getByLabel('有效期（天）', { exact: true }).fill('1');
    await page.getByLabel('读取自身资料', { exact: true }).check();
  };
  const metadata = async () =>
    page.evaluate(
      async ({ path, bearer }) => {
        const response = await fetch(path, {
          headers: { Authorization: bearer },
        });
        const body = await response.json();
        return {
          status: response.status,
          items: body.data.items as {
            id: string;
            name: string;
            revoked_at: string | null;
            token?: string;
          }[],
        };
      },
      { path, bearer },
    );
  const access = async (token: string) =>
    page.evaluate(
      async (secret) =>
        (
          await fetch('/api/v1/me', {
            headers: { Authorization: `Bearer ${secret}` },
          })
        ).status,
      token,
    );
  for (const [index, mode] of [
    'before',
    'lost',
    'nonjson',
    'incomplete',
  ].entries()) {
    phase(`write-${mode}`);
    const name = `browser-${mode}-token`;
    let committed = false;
    let secret = '';
    await page.route(`**${path}`, async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      if (mode === 'before') return route.abort('failed');
      const response = await route.fetch({ maxRetries: 0, maxRedirects: 0 });
      committed = response.status() === 201;
      const body = await response.json();
      secret = body.data.token;
      const headers = response.headers();
      delete headers['content-length'];
      delete headers['content-encoding'];
      delete headers['transfer-encoding'];
      delete headers['content-type'];
      if (mode === 'lost') await route.abort('failed');
      else if (mode === 'nonjson')
        await route.fulfill({
          response,
          headers,
          body: '<html>invalid response</html>',
          contentType: 'text/html',
        });
      else {
        delete body.data.token;
        await route.fulfill({ response, headers, json: body });
      }
      await response.dispose();
    });
    await fill(name);
    const received = ['nonjson', 'incomplete'].includes(mode)
      ? page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname === path &&
            response.request().method() === 'POST',
        )
      : undefined;
    await page.getByRole('button', { name: '确认签发', exact: true }).click();
    await expect(
      page.getByRole('heading', { name: '签发结果尚未确认', exact: true }),
    ).toBeVisible();
    expect(posts).toBe(index + 1);
    expect(committed).toBe(mode !== 'before');
    if (received) {
      const response = await received;
      expect(response.status()).toBe(201);
      if (mode === 'nonjson')
        expect(await response.text()).toBe('<html>invalid response</html>');
      else expect('token' in (await response.json()).data).toBe(false);
    }
    await expect(
      page.getByLabel('API Token 原文', { exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole('button', { name: '确认签发', exact: true }),
    ).toHaveCount(0);
    await page.unroute(`**${path}`);
    await page
      .getByRole('button', { name: '核对 Token 列表', exact: true })
      .click();
    const listed = await metadata();
    expect(listed.status).toBe(200);
    expect(listed.items.some((item) => 'token' in item)).toBe(false);
    const found = listed.items.filter((item) => item.name === name);
    expect(found.length).toBe(mode === 'before' ? 0 : 1);
    if (mode === 'before') continue;
    const target = found[0];
    if (!target) throw new Error('Committed Token metadata missing');
    expect(await access(secret)).toBe(200);
    const row = page.getByRole('listitem').filter({ hasText: name });
    await row
      .getByRole('button', { name: '撤销此 Token', exact: true })
      .click();
    if (mode === 'lost') {
      phase('write-lost-revoke');
      await page.route(`**${path}/${target.id}`, async (route) => {
        const response = await route.fetch({ maxRetries: 0, maxRedirects: 0 });
        expect(response.status()).toBe(200);
        await route.abort('failed');
        await response.dispose();
      });
    }
    await page
      .getByRole('button', { name: '确认撤销 Token', exact: true })
      .click();
    if (mode === 'lost') {
      await expect(
        page.getByRole('button', { name: '刷新 Token 核对', exact: true }),
      ).toBeVisible();
      await page.unroute(`**${path}/${target.id}`);
      await page
        .getByRole('button', { name: '刷新 Token 核对', exact: true })
        .click();
    }
    await expect(
      row.getByText(`${name} · 已撤销`, { exact: true }),
    ).toBeVisible();
    expect(deletes).toBe(index);
    expect(await access(secret)).toBe(401);
    expect(posts).toBe(index + 1);
  }
  phase('write-replacement');
  await fill('browser-replacement-token');
  await page.getByRole('button', { name: '确认签发', exact: true }).click();
  const field = page.getByLabel('API Token 原文', { exact: true });
  await expect(field).toHaveAttribute('type', 'password');
  const replacement = await field.inputValue();
  expect(await access(replacement)).toBe(200);
  await page
    .getByRole('button', { name: '完成并清除 Token 原文', exact: true })
    .click();
  await expect(field).toHaveCount(0);
  const row = page
    .getByRole('listitem')
    .filter({ hasText: 'browser-replacement-token' });
  await row.getByRole('button', { name: '撤销此 Token', exact: true }).click();
  await page
    .getByRole('button', { name: '确认撤销 Token', exact: true })
    .click();
  await expect(
    row.getByText('browser-replacement-token · 已撤销', { exact: true }),
  ).toBeVisible();
  expect(await access(replacement)).toBe(401);
  expect(posts).toBe(5);
  expect(deletes).toBe(4);
  expect((await metadata()).items.length).toBe(4);
  expect(
    await page.evaluate(() => localStorage.length + sessionStorage.length),
  ).toBe(0);
  phase('write-logout');
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
});
