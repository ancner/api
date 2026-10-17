import { readFileSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { test, expect, type Page } from '@playwright/test';

type Member = { username: string; password: string };
type Device = { id: string; code: string; revision: number };
function phase(description: string) {
  test.info().annotations.splice(0);
  test.info().annotations.push({ type: 'phase', description });
}
function received(page: Page, path: string, method: string) {
  return page.waitForResponse(
    (r) =>
      new URL(r.url()).pathname === `/api/v1${path}` &&
      r.request().method() === method,
  );
}
async function login(page: Page, member: Member) {
  await page.goto('/login');
  await page.getByLabel('账号', { exact: true }).fill(member.username);
  await page.getByLabel('密码', { exact: true }).fill(member.password);
  const reply = received(page, '/auth/login', 'POST');
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const response = await reply;
  expect(response.status()).toBe(200);
  const access: string = (await response.json()).data.access_token;
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  return access;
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
      const reply = await fetch(`/api/v1${path}`, {
        method,
        signal: AbortSignal.timeout(15_000),
        headers: {
          Authorization: `Bearer ${access}`,
          ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
      return { status: reply.status, body: await reply.json() };
    },
    { access, path, method, body },
  );
}
async function logout(page: Page) {
  const reply = received(page, '/auth/logout', 'POST');
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  const result = await reply;
  expect(result.status()).toBe(200);
  await result.finished();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
}
async function create(
  page: Page,
  code: string,
  lost: boolean,
): Promise<Device> {
  await page.goto('/devices');
  await page.getByRole('button', { name: '创建设备', exact: true }).click();
  await page.getByLabel('设备代码', { exact: true }).fill(code);
  await page.getByLabel('设备名称', { exact: true }).fill(code);
  await expect(
    page.getByRole('button', { name: '确认创建设备', exact: true }),
  ).toBeDisabled();
  let writes = 0;
  let created: Device | undefined;
  await page.route('**/api/v1/devices', async (route) => {
    if (route.request().method() !== 'POST') {
      await route.continue();
      return;
    }
    writes += 1;
    const actual = await route.fetch();
    expect(actual.status()).toBe(201);
    created = (await actual.json()).data as Device;
    if (lost) await route.abort('failed');
    else await route.fulfill({ response: actual });
  });
  await page
    .getByLabel('我确认创建独立设备主体，之后单独签发凭据', { exact: true })
    .check();
  await page.getByRole('button', { name: '确认创建设备', exact: true }).click();
  if (lost) {
    await expect(
      page.getByRole('heading', { name: '设备创建结果尚未确认', exact: true }),
    ).toBeVisible();
    await page
      .getByRole('button', { name: '按原代码核对', exact: true })
      .click();
    await expect(page.getByText(/找到同代码的候选设备/)).toBeVisible();
    await expect(
      page.getByRole('link', { name: '打开已核对的候选设备', exact: true }),
    ).toHaveCount(0);
    await page
      .getByLabel('我已人工核对创建者与候选设备资料', { exact: true })
      .check();
    await page
      .getByRole('link', { name: '打开已核对的候选设备', exact: true })
      .click();
  } else {
    await expect(
      page.getByRole('heading', { name: '设备已创建', exact: true }),
    ).toBeVisible();
    await page.getByRole('link', { name: '查看新设备', exact: true }).click();
  }
  await expect(
    page.getByRole('heading', { name: '设备资料', exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText(`设备代码：${code}`, { exact: true }),
  ).toBeVisible();
  await page.unroute('**/api/v1/devices');
  expect(writes).toBe(1);
  expect(Boolean(created)).toBe(true);
  return created!;
}
async function issue(page: Page, device: Device, name: string) {
  await page.goto(`/devices/${device.id}`);
  await page
    .getByRole('link', { name: '管理此设备的 Token', exact: true })
    .click();
  await expect(
    page.getByRole('link', { name: '返回设备资料', exact: true }),
  ).toBeVisible();
  await page.getByRole('button', { name: '签发 Token', exact: true }).click();
  await page.getByLabel('Token 名称', { exact: true }).fill(name);
  const labels = [
    '读取自身资料',
    '提交自身数据',
    '查询自身数据元信息',
    '读取自身数据原文（敏感内容）',
    '领取一条数据（永久归属自身）',
    '查询自身领取记录与核对结果',
    '读取自身领取原文（敏感内容）',
  ];
  for (const label of labels) {
    const box = page.getByLabel(label, { exact: true });
    await expect(box).not.toBeChecked();
    await box.check();
  }
  const reply = received(page, `/users/${device.id}/tokens`, 'POST');
  await page.getByRole('button', { name: '确认签发', exact: true }).click();
  const actual = await reply;
  expect(actual.status()).toBe(201);
  const meta: { id: string } = (await actual.json()).data;
  const secret = await page
    .getByLabel('API Token 原文', { exact: true })
    .inputValue();
  expect(secret.startsWith('apt1.')).toBe(true);
  await page
    .getByRole('button', { name: '完成并清除 Token 原文', exact: true })
    .click();
  await expect(page.getByLabel('API Token 原文', { exact: true })).toHaveCount(
    0,
  );
  return { id: meta.id, secret };
}

test('B21-DEVICES managed UI unknown writes independent ownership disable and replacement', async ({
  page,
  browser,
}) => {
  test.setTimeout(240_000);
  page.setDefaultTimeout(15_000);
  const root: Member = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const admin: Member = JSON.parse(
    readFileSync('/credentials/devices-admin.json', 'utf8'),
  );
  const secret: string = JSON.parse(
    readFileSync('/credentials/data.json', 'utf8'),
  ).secret;
  const peerContext = await browser.newContext({
    baseURL: 'https://api.test:8443',
    ignoreHTTPSErrors: false,
  });
  const peer = await peerContext.newPage();
  peer.setDefaultTimeout(15_000);
  try {
    phase('device-create');
    const access = await login(page, root);
    await page.getByLabel('当前密码', { exact: true }).fill(root.password);
    await page.getByRole('button', { name: '验证密码', exact: true }).click();
    await expect(
      page.getByText('密码验证完成，可以继续操作。', { exact: true }),
    ).toBeVisible();
    const a = await create(page, 'browser_device_a', true);
    const b = await create(page, 'browser_device_b', false);
    expect(a.id).not.toBe(b.id);
    phase('device-rename');
    await page.goto(`/devices/${a.id}`);
    let renamed = 0;
    await page.route(`**/api/v1/devices/${a.id}`, async (route) => {
      if (route.request().method() !== 'PUT') {
        await route.continue();
        return;
      }
      renamed += 1;
      const actual = await route.fetch();
      expect(actual.status()).toBe(200);
      await route.abort('failed');
    });
    await page
      .getByLabel('新的设备名称', { exact: true })
      .fill('Renamed device A');
    await page
      .getByLabel('我已核对当前设备、版本及本次修改的影响', { exact: true })
      .check();
    await page
      .getByRole('button', { name: '确认修改设备名称', exact: true })
      .click();
    await expect(page.getByText(/设备修改结果尚未确认/)).toBeVisible();
    await expect(
      page.getByRole('button', { name: '确认停用设备并撤销凭据', exact: true }),
    ).toBeDisabled();
    await page
      .getByRole('button', { name: '核对设备修改结果', exact: true })
      .click();
    await expect(
      page.getByRole('heading', { name: 'Renamed device A', exact: true }),
    ).toBeVisible();
    expect(renamed).toBe(1);
    await page.unroute(`**/api/v1/devices/${a.id}`);
    phase('device-tokens');
    const first = [
      await issue(page, a, 'device-a-first'),
      await issue(page, b, 'device-b-first'),
    ] as const;
    const pair = [a, b] as const;
    phase('device-authority');
    const adminAccess = await login(peer, admin);
    expect((await http(peer, adminAccess, '/devices')).status).toBe(403);
    expect((await http(peer, adminAccess, `/users/${a.id}`)).status).toBe(200);
    expect(
      (
        await http(peer, adminAccess, `/users/${a.id}/status`, 'PUT', {
          status: 'disabled',
        })
      ).status,
    ).toBe(409);
    expect(
      (
        await http(peer, adminAccess, `/users/${a.id}/tokens`, 'POST', {
          name: 'forbidden',
          scopes: ['profile.read'],
        })
      ).status,
    ).toBe(403);
    await peer.goto('/devices');
    await expect(
      peer.getByText('当前账号没有设备查看权限。', { exact: true }),
    ).toBeVisible();
    await logout(peer);
    expect((await http(page, first[0].secret, '/devices')).status).toBe(403);
    phase('device-isolation');
    const type = await http(page, access, '/data-types', 'POST', {
      code: 'browser_devices_data',
      name: 'Device data',
      definition: {
        mode: 'fields',
        scope: 'owner',
        pointers: ['/account'],
        projections: [],
      },
    });
    expect(type.status).toBe(201);
    const typeId: string = type.body.data.id;
    expect(
      (
        await http(page, access, `/data-types/${typeId}/status`, 'PUT', {
          status: 'active',
          expected_revision: 1,
        })
      ).status,
    ).toBe(200);
    const sources: string[] = [];
    for (const token of first) {
      const result = await http(page, token.secret, '/data-records', 'POST', {
        type_id: typeId,
        submission_id: randomUUID(),
        payload: { account: 'shared-device-content', secret },
      });
      expect(result.status).toBe(201);
      sources.push(result.body.data.id);
    }
    for (const index of [0, 1] as const) {
      const list = await http(
        page,
        first[index]!.secret,
        `/data-records?type_id=${typeId}`,
      );
      expect(list.status).toBe(200);
      expect(list.body.data.total).toBe(1);
      expect(list.body.data.items[0].owner_id).toBe(pair[index]!.id);
      expect(
        (
          await http(
            page,
            first[index]!.secret,
            `/data-records/${sources[1 - index]}`,
          )
        ).status,
      ).toBe(404);
      expect(
        (
          await http(
            page,
            first[index]!.secret,
            `/data-records/${sources[1 - index]}/payload`,
          )
        ).status,
      ).toBe(404);
    }
    expect(
      (
        await http(page, access, `/data-publications/${sources[0]}`, 'PUT', {
          status: 'published',
          expected_revision: 0,
        })
      ).status,
    ).toBe(201);
    expect(
      (
        await http(page, access, `/data-publications/${sources[1]}`, 'PUT', {
          status: 'published',
          expected_revision: 0,
        })
      ).status,
    ).toBe(409);
    const requestIds = [randomUUID(), randomUUID()] as const;
    const claims = await Promise.all(
      first.map((t, index) =>
        http(page, t.secret, '/data-claims', 'POST', {
          type_id: typeId,
          request_id: requestIds[index],
        }),
      ),
    );
    expect(claims.every((r) => r.status === 201)).toBe(true);
    expect(
      claims.filter((r) => r.body.data.outcome === 'allocated'),
    ).toHaveLength(1);
    const winner = claims.findIndex((r) => r.body.data.outcome === 'allocated');
    if (winner !== 0 && winner !== 1)
      throw new Error('Invalid allocation index');
    const loser = winner === 0 ? 1 : 0;
    for (const index of [0, 1] as const) {
      expect(
        (
          await http(
            page,
            first[index]!.secret,
            `/data-claims/${claims[1 - index]!.body.data.id}`,
          )
        ).status,
      ).toBe(404);
      expect(
        (
          await http(
            page,
            first[index]!.secret,
            `/data-claims/${claims[1 - index]!.body.data.id}/payload`,
          )
        ).status,
      ).toBe(404);
      const history = await http(
        page,
        first[index]!.secret,
        `/data-claims?type_id=${typeId}`,
      );
      expect(history.body.data.total).toBe(1);
      expect(history.body.data.items[0].request_id).toBe(requestIds[index]);
    }
    const allocated = claims[winner]!.body.data;
    expect(
      (
        await http(
          page,
          first[winner]!.secret,
          `/data-claims/${allocated.id}/payload`,
        )
      ).body.data.secret,
    ).toBe(secret);
    phase('device-disable');
    await page.goto(`/devices/${pair[winner]!.id}`);
    await page
      .getByLabel('我已核对当前设备、版本及本次修改的影响', { exact: true })
      .check();
    await page
      .getByRole('button', { name: '确认停用设备并撤销凭据', exact: true })
      .click();
    await expect(
      page.getByRole('button', { name: '确认重新启用设备', exact: true }),
    ).toBeVisible();
    expect((await http(page, first[winner]!.secret, '/me')).status).toBe(401);
    expect((await http(page, first[loser].secret, '/me')).status).toBe(200);
    await page
      .getByLabel('我已核对当前设备、版本及本次修改的影响', { exact: true })
      .check();
    await page
      .getByRole('button', { name: '确认重新启用设备', exact: true })
      .click();
    await expect(
      page.getByRole('button', { name: '确认停用设备并撤销凭据', exact: true }),
    ).toBeVisible();
    expect((await http(page, first[winner]!.secret, '/me')).status).toBe(401);
    phase('device-replacement');
    const replacement = await issue(page, pair[winner]!, 'device-replacement');
    expect(
      (
        await http(
          page,
          replacement.secret,
          `/data-claims/${allocated.id}/payload`,
        )
      ).body.data.secret,
    ).toBe(secret);
    const replay = await http(
      page,
      replacement.secret,
      '/data-claims',
      'POST',
      { type_id: typeId, request_id: requestIds[winner] },
    );
    expect(replay.status).toBe(200);
    expect(replay.body.data.id).toBe(allocated.id);
    const next = await http(page, replacement.secret, '/data-claims', 'POST', {
      type_id: typeId,
      request_id: randomUUID(),
    });
    expect(next.status).toBe(201);
    expect(next.body.data.outcome).toBe('no_candidate');
    for (const [device, token] of [
      [pair[loser], first[loser]],
      [pair[winner]!, replacement],
    ] as const) {
      expect(
        (
          await http(
            page,
            access,
            `/users/${device.id}/tokens/${token.id}`,
            'DELETE',
          )
        ).status,
      ).toBe(200);
    }
    phase('device-cleanup');
    await logout(page);
    expect(
      await page.evaluate(
        (values) =>
          localStorage.length + sessionStorage.length === 0 &&
          !values.some((v) => document.body.textContent?.includes(v)) &&
          !Array.from(
            document.querySelectorAll<HTMLInputElement>('input'),
          ).some((e) => values.some((v) => e.value.includes(v))),
        [secret, ...first.map((t) => t.secret), replacement.secret],
      ),
    ).toBe(true);
  } finally {
    await peerContext.close();
  }
});
