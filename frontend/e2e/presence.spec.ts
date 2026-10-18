import { readFileSync } from 'node:fs';
import { test, expect, type Page } from '@playwright/test';

type Device = {
  id: string;
  code: string;
  revision: number;
  updated_at: string;
  name: string;
  status: string;
};
type Token = { id: string; secret: string; user: string };
function phase(description: string) {
  test.info().annotations.splice(0);
  test.info().annotations.push({ type: 'phase', description });
}
async function http(
  page: Page,
  access: string,
  path: string,
  method = 'GET',
  body?: unknown,
) {
  return page.evaluate(
    async ({ access, path, method, body }) => {
      const result = await fetch(`/api/v1${path}`, {
        method,
        signal: AbortSignal.timeout(15_000),
        headers: {
          Authorization: `Bearer ${access}`,
          ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
      return {
        status: result.status,
        data: (await result.json()).data,
        cache: result.headers.get('Cache-Control'),
      };
    },
    { access, path, method, body },
  );
}
async function login(
  page: Page,
  member: { username: string; password: string },
) {
  await page.goto('/login');
  await page.getByLabel('账号', { exact: true }).fill(member.username);
  await page.getByLabel('密码', { exact: true }).fill(member.password);
  const reply = page.waitForResponse(
    (r) => new URL(r.url()).pathname === '/api/v1/auth/login',
  );
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const response = await reply;
  expect(response.status()).toBe(200);
  const access: string = (await response.json()).data.access_token;
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  return access;
}
async function logout(page: Page) {
  const reply = page.waitForResponse(
    (r) => new URL(r.url()).pathname === '/api/v1/auth/logout',
  );
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  const response = await reply;
  expect(response.status()).toBe(200);
  await response.finished();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
}
async function issue(
  page: Page,
  access: string,
  device: Device,
  name: string,
): Promise<Token> {
  await page.goto(`/devices/${device.id}`);
  await page
    .getByRole('link', { name: '管理此设备的 Token', exact: true })
    .click();
  await page.getByRole('button', { name: '签发 Token', exact: true }).click();
  await page.getByLabel('Token 名称', { exact: true }).fill(name);
  const box = page.getByLabel('上报此设备心跳（仅观测）', { exact: true });
  await expect(box).not.toBeChecked();
  await expect(
    page.getByLabel('读取自身资料', { exact: true }),
  ).not.toBeChecked();
  await box.check();
  const reply = page.waitForResponse(
    (r) =>
      new URL(r.url()).pathname === `/api/v1/users/${device.id}/tokens` &&
      r.request().method() === 'POST',
  );
  await page.getByRole('button', { name: '确认签发', exact: true }).click();
  const response = await reply;
  expect(response.status()).toBe(201);
  const data = (await response.json()).data;
  expect(data.scopes).toEqual(['device.heartbeat']);
  const secret = await page
    .getByLabel('API Token 原文', { exact: true })
    .inputValue();
  await page
    .getByRole('button', { name: '完成并清除 Token 原文', exact: true })
    .click();
  expect((await http(page, secret, '/me')).status).toBe(403);
  expect(
    (await http(page, access, `/device-presence?device_id=${device.id}`))
      .status,
  ).toBe(200);
  return { id: data.id, secret, user: device.id };
}

test('B22-PRESENCE explicit heartbeat snapshots natural offline epochs and old facts', async ({
  page,
  browser,
}) => {
  test.setTimeout(240_000);
  page.setDefaultTimeout(15_000);
  const root = JSON.parse(readFileSync('/credentials/admin.json', 'utf8'));
  const admin = JSON.parse(
    readFileSync('/credentials/devices-admin.json', 'utf8'),
  );
  const unbound = JSON.parse(
    readFileSync('/credentials/data-members.json', 'utf8'),
  ).api_user;
  const peerContext = await browser.newContext({
    baseURL: 'https://api.test:8443',
    ignoreHTTPSErrors: false,
  });
  const peer = await peerContext.newPage();
  peer.setDefaultTimeout(15_000);
  const tokens: Token[] = [];
  try {
    phase('presence-create');
    const access = await login(page, root);
    await page.getByLabel('当前密码', { exact: true }).fill(root.password);
    await page.getByRole('button', { name: '验证密码', exact: true }).click();
    await expect(
      page.getByText('密码验证完成，可以继续操作。', { exact: true }),
    ).toBeVisible();
    const pair: Device[] = [];
    for (const suffix of ['a', 'b']) {
      const created = await http(page, access, '/devices', 'POST', {
        code: `presence_device_${suffix}`,
        name: `Presence device ${suffix.toUpperCase()}`,
      });
      expect(created.status).toBe(201);
      pair.push(created.data as Device);
    }
    const a = pair[0]!,
      b = pair[1]!;
    const view = `/device-presence?device_id=${a.id}&device_id=${b.id}`;
    const initial = await http(page, access, view);
    expect(initial.status).toBe(200);
    expect(initial.cache).toBe('no-store');
    expect(initial.data.items.map((v: { state: string }) => v.state)).toEqual([
      'unreported',
      'unreported',
    ]);
    expect(initial.data.heartbeat_interval_seconds).toBe(10);
    expect(initial.data.offline_after_seconds).toBe(30);
    expect(
      (await http(page, access, '/device-heartbeats', 'POST', {})).status,
    ).toBe(403);
    phase('presence-scopes');
    const first = await issue(page, access, a, 'presence_a_first');
    tokens.push(first);
    const old = await http(page, access, `/users/${b.id}/tokens`, 'POST', {
      name: 'presence_b_legacy',
      scopes: ['profile.read', 'data.read', 'data.claim.read'],
    });
    expect(old.status).toBe(201);
    const legacy: Token = {
      id: old.data.id,
      secret: old.data.token,
      user: b.id,
    };
    tokens.push(legacy);
    expect(
      (await http(page, legacy.secret, '/device-heartbeats', 'POST', {}))
        .status,
    ).toBe(403);
    expect((await http(page, first.secret, view)).status).toBe(403);
    expect(
      (
        await http(page, access, `/users/${unbound.id}/tokens`, 'POST', {
          name: 'blocked',
          scopes: ['device.heartbeat'],
        })
      ).status,
    ).toBe(403);
    const loose = await http(
      page,
      access,
      `/users/${unbound.id}/tokens`,
      'POST',
      { name: 'presence_unbound', scopes: ['profile.read'] },
    );
    expect(loose.status).toBe(201);
    const unboundToken: Token = {
      id: loose.data.id,
      secret: loose.data.token,
      user: unbound.id,
    };
    tokens.push(unboundToken);
    expect(
      (await http(page, unboundToken.secret, '/device-heartbeats', 'POST', {}))
        .status,
    ).toBe(403);
    const heartbeatB = await issue(page, access, b, 'presence_b_heartbeat');
    tokens.push(heartbeatB);
    phase('presence-observe');
    for (const token of [first, heartbeatB]) {
      const response = await http(
        page,
        token.secret,
        '/device-heartbeats',
        'POST',
        {},
      );
      expect(response.status).toBe(200);
      expect(response.cache).toBe('no-store');
      expect(response.data.device_id).toBe(token.user);
    }
    const observed = await http(page, access, view);
    expect(observed.data.items.map((v: { state: string }) => v.state)).toEqual([
      'online',
      'online',
    ]);
    for (const device of pair)
      expect((await http(page, access, `/devices/${device.id}`)).data).toEqual(
        device,
      );
    await page.goto('/devices');
    const panel = page.getByRole('region', {
      name: '设备心跳快照',
      exact: true,
    });
    await expect(panel.getByText(/截至服务器 UTC/)).toBeVisible();
    await expect(
      panel
        .getByRole('listitem', {
          name: '心跳观测 presence_device_a',
          exact: true,
        })
        .getByText('在线（最近收到心跳）', { exact: true }),
    ).toBeVisible();
    await page.goto(`/devices/${a.id}`);
    await expect(
      page
        .getByRole('region', { name: '设备心跳快照' })
        .getByText('在线（最近收到心跳）', { exact: true }),
    ).toBeVisible();
    await page.route('**/api/v1/device-presence?**', (route) =>
      route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({
          code: 503,
          message: 'Request rejected',
          data: { error_code: 'AUTH_UNAVAILABLE' },
        }),
      }),
    );
    await page
      .getByRole('button', { name: '刷新心跳状态', exact: true })
      .click();
    await expect(
      page.getByText('心跳状态暂不可用，请显式刷新重试。', { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText('在线（最近收到心跳）', { exact: true }),
    ).toHaveCount(0);
    await page.unroute('**/api/v1/device-presence?**');
    phase('presence-offline');
    await page.waitForTimeout(31_000);
    // Existing business reads must not refresh telemetry.
    expect((await http(page, legacy.secret, '/data-records')).status).toBe(200);
    expect((await http(page, legacy.secret, '/data-claims')).status).toBe(200);
    const expired = await http(page, access, view);
    expect(expired.data.items.map((v: { state: string }) => v.state)).toEqual([
      'offline',
      'offline',
    ]);
    expect(
      expired.data.items.map(
        (v: { last_heartbeat_at: string }) => v.last_heartbeat_at,
      ),
    ).toEqual(
      observed.data.items.map(
        (v: { last_heartbeat_at: string }) => v.last_heartbeat_at,
      ),
    );
    await page
      .getByRole('button', { name: '刷新心跳状态', exact: true })
      .click();
    await expect(
      page.getByText('离线（超过上报阈值）', { exact: true }),
    ).toBeVisible();
    expect(
      (await http(page, first.secret, '/device-heartbeats', 'POST', {})).status,
    ).toBe(200);
    const renamed = await http(page, access, `/devices/${a.id}`, 'PUT', {
      name: 'Presence renamed A',
      expected_revision: 1,
    });
    expect(renamed.status).toBe(200);
    expect((await http(page, access, view)).data.items[0].state).toBe('online');
    phase('presence-lifecycle');
    expect(
      (await http(page, access, `/users/${a.id}/tokens/${first.id}`, 'DELETE'))
        .status,
    ).toBe(200);
    expect(
      (await http(page, first.secret, '/device-heartbeats', 'POST', {})).status,
    ).toBe(401);
    expect((await http(page, access, view)).data.items[0].state).toBe('online');
    const same = await issue(
      page,
      access,
      { ...a, ...renamed.data },
      'presence_a_same_epoch',
    );
    tokens.push(same);
    expect(
      (await http(page, same.secret, '/device-heartbeats', 'POST', {})).status,
    ).toBe(200);
    for (const [status, revision, state] of [
      ['disabled', 2, 'unknown'],
      ['active', 3, 'unreported'],
    ] as const) {
      expect(
        (
          await http(page, access, `/devices/${a.id}/status`, 'PUT', {
            status,
            expected_revision: revision,
          })
        ).status,
      ).toBe(200);
      expect(
        (await http(page, same.secret, '/device-heartbeats', 'POST', {}))
          .status,
      ).toBe(401);
      const value = (await http(page, access, view)).data.items[0];
      expect(value.state).toBe(state);
      expect(value.last_heartbeat_at).toBeNull();
      if (status === 'disabled') expect(value.reason).toBe('device_disabled');
      await page.goto(`/devices/${a.id}`);
      await expect(
        page
          .getByRole('region', { name: '设备心跳快照' })
          .getByText(
            status === 'disabled'
              ? '设备已停用，暂不作在线判断。'
              : '本次启用后尚未上报',
            { exact: true },
          ),
      ).toBeVisible();
    }
    const replacement = await issue(
      page,
      access,
      { ...a, revision: 4 },
      'presence_a_new_epoch',
    );
    tokens.push(replacement);
    expect(
      (await http(page, replacement.secret, '/device-heartbeats', 'POST', {}))
        .status,
    ).toBe(200);
    expect((await http(page, access, view)).data.items[0].state).toBe('online');
    phase('presence-authority');
    const adminAccess = await login(peer, admin);
    expect((await http(peer, adminAccess, view)).status).toBe(403);
    await peer.goto('/devices');
    await expect(
      peer.getByText('当前账号没有设备查看权限。', { exact: true }),
    ).toBeVisible();
    await expect(
      peer.getByRole('region', { name: '设备心跳快照' }),
    ).toHaveCount(0);
    await logout(peer);
    phase('presence-cleanup');
    for (const token of tokens)
      expect(
        (
          await http(
            page,
            access,
            `/users/${token.user}/tokens/${token.id}`,
            'DELETE',
          )
        ).status,
      ).toBe(200);
    for (const device of pair) {
      const value = (await http(page, access, `/devices/${device.id}`)).data;
      expect(value.revision).toBe(device.id === a.id ? 4 : 1);
      expect(value.status).toBe('active');
    }
    await logout(page);
    expect(
      await page.evaluate(
        (values) =>
          localStorage.length + sessionStorage.length === 0 &&
          !values.some((value) => document.body.textContent?.includes(value)) &&
          !Array.from(
            document.querySelectorAll<HTMLInputElement>('input'),
          ).some((input) =>
            values.some((value) => input.value.includes(value)),
          ),
        tokens.map((token) => token.secret),
      ),
    ).toBe(true);
  } finally {
    await peerContext.close();
  }
});
