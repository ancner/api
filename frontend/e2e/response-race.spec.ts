import { readFileSync } from 'node:fs';
import { test, expect } from '@playwright/test';

for (const mode of ['committed', 'rejected'] as const) {
  test(`B12-WRITE ${mode} cancelled late write preserves fresh identity`, async ({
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
        (r) => r.url().endsWith('/api/v1/me') && r.status() === 200,
      );
      await page.getByRole('button', { name: '登录', exact: true }).click();
      const response = await profile;
      return {
        bearer: response.request().headers().authorization ?? '',
        id: (await response.json()).data.id as string,
      };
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
    const barrier = () => {
      let release = () => {};
      const promise = new Promise<void>((resolve) => {
        release = resolve;
      });
      return { promise, release };
    };
    phase('late-write-login');
    await page.goto('/login');
    const old = await login();
    const path = `/api/v1/users/${old.id}/tokens`;
    const readStarted = barrier();
    const releaseRead = barrier();
    const writeStarted = barrier();
    const fetchWrite = barrier();
    const fetched = barrier();
    const deliver = barrier();
    const done = barrier();
    let writeRequest: import('@playwright/test').Request | undefined;
    let resultStatus = 0;
    let secret = '';
    let posts = 0;
    let unexpected = false;
    let refreshes = 0;
    let other: import('@playwright/test').Page | undefined;
    page.on('request', (r) => {
      if (new URL(r.url()).pathname === path && r.method() === 'POST')
        posts += 1;
      if (r.url().endsWith('/auth/refresh')) refreshes += 1;
    });
    try {
      await page.route(
        `**${path}?*`,
        async (route) => {
          readStarted.release();
          await releaseRead.promise;
          const response = await route.fetch({
            maxRetries: 0,
            maxRedirects: 0,
          });
          expect(response.status()).toBe(401);
          await route.fulfill({ response });
          await response.dispose();
        },
        { times: 1 },
      );
      await page.route(
        `**${path}`,
        async (route) => {
          if (route.request().method() !== 'POST') return route.continue();
          writeRequest = route.request();
          writeStarted.release();
          if (mode === 'rejected') await fetchWrite.promise;
          const response = await route.fetch({
            maxRetries: 0,
            maxRedirects: 0,
          });
          resultStatus = response.status();
          if (mode === 'committed' && resultStatus === 201)
            secret = (await response.json()).data.token;
          fetched.release();
          await deliver.promise;
          try {
            await route.fulfill({ response });
          } catch {
            unexpected = !writeRequest.failure();
          } finally {
            await response.dispose();
            done.release();
          }
        },
        { times: 1 },
      );
      phase('late-write-submit');
      await page.getByRole('link', { name: 'API Token', exact: true }).click();
      await readStarted.promise;
      await page
        .getByRole('button', { name: '签发 Token', exact: true })
        .click();
      await page
        .getByLabel('Token 名称', { exact: true })
        .fill(`browser-late-write-${mode}`);
      await page.getByLabel('有效期（天）', { exact: true }).fill('1');
      await page.getByLabel('读取自身资料', { exact: true }).check();
      await page.getByRole('button', { name: '确认签发', exact: true }).click();
      await writeStarted.promise;
      await expect(
        page.getByRole('button', { name: '正在签发…', exact: true }),
      ).toBeDisabled();
      await expect(
        page.getByRole('button', { name: '退出登录', exact: true }),
      ).toBeDisabled();
      expect(posts).toBe(1);
      if (mode === 'committed') await fetched.promise;
      phase('late-write-remote-logout');
      other = await context.newPage();
      let otherRefreshes = 0;
      other.on('request', (r) => {
        if (r.url().endsWith('/auth/refresh')) otherRefreshes += 1;
      });
      await other.goto('/account');
      await expect(
        other.getByRole('heading', { name: '个人资料', exact: true }),
      ).toBeVisible();
      expect(otherRefreshes).toBe(1);
      await other
        .getByRole('button', { name: '退出登录', exact: true })
        .click();
      await expect(
        other.getByRole('button', { name: '登录', exact: true }),
      ).toBeEnabled();
      if (mode === 'rejected') {
        fetchWrite.release();
        await fetched.promise;
      }
      expect(resultStatus).toBe(mode === 'committed' ? 201 : 401);
      // Deliver a genuine current-generation read failure while the write is pending.
      const rejected = page.waitForResponse(
        (r) =>
          new URL(r.url()).pathname === path &&
          r.request().method() === 'GET' &&
          r.status() === 401,
      );
      releaseRead.release();
      await rejected;
      await expect(
        page.getByRole('button', { name: '登录', exact: true }),
      ).toBeEnabled();
      await expect.poll(() => Boolean(writeRequest?.failure())).toBe(true);
      await expect(
        page.getByLabel('API Token 原文', { exact: true }),
      ).toHaveCount(0);
      phase('late-write-new-login');
      const current = await login();
      expect(await access(current.bearer)).toBe(200);
      expect(await access(old.bearer)).toBe(401);
      phase('late-write-release');
      deliver.release();
      await done.promise;
      expect(unexpected).toBe(false);
      expect(posts).toBe(1);
      expect(refreshes).toBe(0);
      await expect(
        page.getByRole('heading', { name: '个人资料', exact: true }),
      ).toBeVisible();
      await expect(
        page.getByLabel('API Token 原文', { exact: true }),
      ).toHaveCount(0);
      await expect(
        page.getByRole('heading', { name: '签发结果尚未确认', exact: true }),
      ).toHaveCount(0);
      expect(await access(current.bearer)).toBe(200);
      phase('late-write-reconcile');
      await page.getByRole('link', { name: 'API Token', exact: true }).click();
      const row = page
        .getByRole('listitem')
        .filter({ hasText: `browser-late-write-${mode}` });
      if (mode === 'committed') {
        await expect(row).toHaveCount(1);
        expect(await access(`Bearer ${secret}`)).toBe(200);
        await row
          .getByRole('button', { name: '撤销此 Token', exact: true })
          .click();
        await page
          .getByRole('button', { name: '确认撤销 Token', exact: true })
          .click();
        await expect(
          row.getByText(`browser-late-write-${mode} · 已撤销`, { exact: true }),
        ).toBeVisible();
        expect(await access(`Bearer ${secret}`)).toBe(401);
      } else {
        await expect(
          page.getByText('正在读取 Token…', { exact: true }),
        ).toHaveCount(0);
        await expect(row).toHaveCount(0);
      }
      expect(posts).toBe(1);
      expect(
        await page.evaluate(() => localStorage.length + sessionStorage.length),
      ).toBe(0);
      await page.getByRole('button', { name: '退出登录', exact: true }).click();
      await expect(
        page.getByRole('button', { name: '登录', exact: true }),
      ).toBeEnabled();
    } finally {
      releaseRead.release();
      fetchWrite.release();
      deliver.release();
      await other?.close();
    }
  });
}
