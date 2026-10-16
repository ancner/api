import { expect, type Page, type Request } from '@playwright/test';

export async function verifyTypeSelection(
  page: Page,
  field: string,
  typeId: string,
) {
  let writes = 0;
  const observed = (request: Request) => {
    if (
      request.method() === 'POST' &&
      ['/api/v1/data-records', '/api/v1/data-claims'].includes(
        new URL(request.url()).pathname,
      )
    )
      writes++;
  };
  page.on('request', observed);
  try {
    const received = page.waitForResponse((item) => {
      const url = new URL(item.url());
      return (
        item.request().method() === 'GET' &&
        url.pathname === '/api/v1/data-types' &&
        url.searchParams.get('page') === '1' &&
        url.searchParams.get('page_size') === '20'
      );
    });
    await page
      .getByRole('button', { name: '从目录选择类型', exact: true })
      .click();
    const response = await received;
    expect(response.status()).toBe(200);
    expect(response.headers()['cache-control']).toContain('no-store');
    const catalogue = page.getByRole('region', { name: '选择数据类型' });
    await catalogue
      .locator('li')
      .filter({ has: page.getByText(typeId, { exact: true }) })
      .getByRole('button')
      .click();
    await expect(page.getByLabel(field, { exact: true })).toHaveValue(typeId);
    await expect(catalogue).toHaveCount(0);
    expect(writes).toBe(0);
  } finally {
    page.off('request', observed);
  }
}
