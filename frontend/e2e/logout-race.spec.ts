import { readFileSync } from 'node:fs';
import { test, expect, request as apiRequests } from '@playwright/test';

for (const mode of ['before', 'after'] as const) {
  test(`B12-LOGOUT ${mode} unknown logout and cancelled late 401 preserve new login`, async ({
    page,
    context,
  }) => {
    const phase = (description: string) => {
      test.info().annotations.length = 0;
      test.info().annotations.push({ type: 'phase', description });
    };
    const root: { username: string; password: string } = JSON.parse(
      readFileSync('/credentials/admin.json', 'utf8'),
    );
    const login = async () => {
      await expect(
        page.getByRole('button', { name: '登录', exact: true }),
      ).toBeEnabled();
      await page.getByLabel('账号', { exact: true }).fill(root.username);
      await page.getByLabel('密码', { exact: true }).fill(root.password);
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
    phase('logout-login');
    await page.goto('/login');
    const old = await login();
    const isolated = await apiRequests.newContext({ ignoreHTTPSErrors: false });
    let ready!: () => void;
    let release = () => {};
    let finished!: () => void;
    const intercepted = new Promise<void>((resolve) => {
      ready = resolve;
    });
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const done = new Promise<void>((resolve) => {
      finished = resolve;
    });
    let oldRequest: import('@playwright/test').Request | undefined;
    let lateStatus = 0;
    let unexpected = false;
    let reads = 0;
    let logouts = 0;
    let committed = false;
    page.on('request', (request) => {
      if (
        new URL(request.url()).pathname === '/api/v1/users' &&
        request.method() === 'GET'
      )
        reads += 1;
      if (request.url().endsWith('/auth/logout')) logouts += 1;
    });
    try {
      phase('logout-hold-read');
      await page.route(
        '**/api/v1/users?*',
        async (route) => {
          oldRequest = route.request();
          const headers = await oldRequest.allHeaders();
          ready();
          await gate;
          try {
            // Use the original old JWT against the real server after a new login.
            const response = await isolated.get(oldRequest.url(), {
              headers,
              maxRetries: 0,
              maxRedirects: 0,
            });
            lateStatus = response.status();
            try {
              await route.fulfill({ response });
            } catch {
              unexpected = !oldRequest.failure();
            }
            await response.dispose();
          } finally {
            finished();
          }
        },
        { times: 1 },
      );
      await page.getByRole('link', { name: '用户管理', exact: true }).click();
      await intercepted;
      expect(reads).toBe(1);
      phase('logout-unknown');
      await page.route(
        '**/api/v1/auth/logout',
        async (route) => {
          if (mode === 'before') return route.abort('failed');
          const response = await route.fetch({
            maxRetries: 0,
            maxRedirects: 0,
          });
          committed = response.status() === 200;
          await route.abort('failed');
          await response.dispose();
        },
        { times: 1 },
      );
      await page.getByRole('button', { name: '退出登录', exact: true }).click();
      await expect(
        page.getByRole('button', { name: '登录', exact: true }),
      ).toBeEnabled();
      await expect(
        page.getByText(
          '本机登录信息已清除，但服务端退出尚未确认。请重新登录核对。',
          { exact: true },
        ),
      ).toBeVisible();
      expect(committed).toBe(mode === 'after');
      expect(logouts).toBe(1);
      await expect.poll(() => Boolean(oldRequest?.failure())).toBe(true);
      await expect(
        page.getByRole('link', { name: '用户管理', exact: true }),
      ).toHaveCount(0);
      expect(
        await page.evaluate(() => localStorage.length + sessionStorage.length),
      ).toBe(0);
      expect(await access(old)).toBe(mode === 'after' ? 401 : 200);
      phase('logout-new-login');
      const current = await login();
      expect(await access(current)).toBe(200);
      const settledLogouts = logouts;
      phase('logout-late-error');
      release();
      await done;
      expect(lateStatus).toBe(401);
      expect(unexpected).toBe(false);
      expect(reads).toBe(1);
      expect(logouts).toBe(settledLogouts);
      await expect(
        page.getByRole('heading', { name: '个人资料', exact: true }),
      ).toBeVisible();
      expect(await access(current)).toBe(200);
      expect(await access(old)).toBe(401);
      expect(
        (await context.cookies()).some((cookie) =>
          cookie.name.includes('refresh'),
        ),
      ).toBe(true);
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
      release();
      await page.unroute('**/api/v1/users?*');
      await isolated.dispose();
    }
  });
}
