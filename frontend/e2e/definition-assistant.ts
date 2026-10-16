import { expect, type Page, type Request } from '@playwright/test';

export async function verifyDefinitionAssistant(page: Page) {
  const confirm =
    '已确认去重范围及激活后冻结；type范围跨提交者拒重可能透露数据已存在';
  const raw = page.getByLabel('类型定义（JSON对象）', { exact: true });
  const original = '{"mode":"content","scope":"owner"}';
  await raw.fill(original);
  await page.getByLabel(confirm, { exact: true }).check();
  let writes = 0;
  const observed = (request: Request) => {
    if (
      ['POST', 'PUT'].includes(request.method()) &&
      new URL(request.url()).pathname.startsWith('/api/v1/data-types')
    )
      writes++;
  };
  page.on('request', observed);
  try {
    await page
      .getByRole('button', { name: '打开配置助手', exact: true })
      .click();
    const assistant = page.getByRole('region', { name: '类型配置助手' });
    await assistant
      .getByLabel('去重方式', { exact: true })
      .selectOption('fields');
    await assistant
      .getByLabel('去重范围', { exact: true })
      .selectOption('owner');
    await assistant
      .getByRole('button', { name: '添加判重字段', exact: true })
      .click();
    await assistant
      .getByLabel('判重字段路径 1', { exact: true })
      .fill('/account');
    await assistant
      .getByLabel('判重字段路径 1', { exact: true })
      .press('Enter');
    await assistant
      .getByRole('button', { name: '添加字段校验', exact: true })
      .click();
    await assistant
      .getByLabel('校验字段路径 1', { exact: true })
      .fill('/account');
    await assistant.getByLabel('字符串', { exact: true }).check();
    await assistant
      .getByRole('button', { name: '添加查询投影', exact: true })
      .click();
    await assistant.getByLabel('投影代码 1', { exact: true }).fill('region');
    await assistant
      .getByLabel('投影字段路径 1', { exact: true })
      .fill('/region');
    await assistant
      .getByRole('button', { name: '生成JSON预览', exact: true })
      .click();
    await expect(assistant.getByRole('alert')).toContainText('明确确认低敏');
    await expect(assistant.getByLabel('定义预览', { exact: true })).toHaveCount(
      0,
    );
    await assistant
      .getByLabel('投影 1 已确认低敏，不含密码、Token或API Key', {
        exact: true,
      })
      .check();
    await assistant
      .getByRole('button', { name: '生成JSON预览', exact: true })
      .click();
    const expected = {
      mode: 'fields',
      scope: 'owner',
      canonical_version: 'jcs-1',
      pointers: ['/account'],
      fields: [
        {
          pointer: '/account',
          kinds: ['string'],
          required: true,
          min_length: 0,
          max_length: 65536,
        },
      ],
      projections: [
        { code: 'region', pointer: '/region', low_sensitivity: true },
      ],
    };
    expect(
      JSON.parse(
        await assistant.getByLabel('定义预览', { exact: true }).innerText(),
      ),
    ).toEqual(expected);
    await expect(raw).toHaveValue(original);
    await expect(
      assistant.getByRole('button', { name: '填入JSON草稿', exact: true }),
    ).toBeDisabled();
    await assistant
      .getByLabel('已核对预览，确认替换当前JSON草稿', { exact: true })
      .check();
    await assistant
      .getByRole('button', { name: '填入JSON草稿', exact: true })
      .click();
    expect(JSON.parse(await raw.inputValue())).toEqual(expected);
    await expect(page.getByLabel(confirm, { exact: true })).not.toBeChecked();
    await expect(assistant).toHaveCount(0);
    expect(writes).toBe(0);
  } finally {
    page.off('request', observed);
  }
}
