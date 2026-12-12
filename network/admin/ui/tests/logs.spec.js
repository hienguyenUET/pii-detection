import { test, expect } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => { window.cspViolations = []; document.addEventListener('securitypolicyviolation', (e) => window.cspViolations.push(e.violatedDirective)); });
});
test.afterEach(async ({ page }) => {
  expect(await page.evaluate(() => window.cspViolations)).toEqual([]);
});

async function openLogs(page, role = 'admin') {
  await page.goto('/');
  await page.getByLabel('Tên đăng nhập').fill(role);
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Endpoint', exact: true, level: 2 })).toBeVisible();
  await page.getByRole('navigation', { name: 'Điều hướng chính' }).getByRole('button', { name: 'Logs', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Log của các service' })).toBeVisible();
}
const rows = (page) => page.locator('table.logs tbody tr.log-row');

test('Logs gộp các service, lọc theo request / service / mức, dữ liệu log chỉ là text', async ({ page }) => {
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await openLogs(page);
  await expect(rows(page)).toHaveCount(5);
  await expect(rows(page).locator('td:nth-child(2)')).toHaveText(['Proxy', 'Inspector', 'NER', 'OCR', 'VLM']);
  await expect(rows(page).nth(2)).toContainText('1 đoạn · 812 ký tự · 1 span (PERSON_NAME 1)');
  await expect(page.locator('.log-sources')).toContainText('Vision: chưa có file');

  // Mở dòng VLM: giá trị lạ hiện dạng text, không thành thẻ HTML; trường ngoài danh sách (note) không có.
  await rows(page).nth(4).locator('td').first().click();
  await expect(page.locator('.log-detail')).toContainText('<b>x</b>');
  expect(await page.locator('table.logs b, table.logs img').count()).toBe(0);
  await expect(page.locator('table.logs')).not.toContainText('onerror');

  // Bấm request_id: mọi dòng của request đó trên các service, kèm link sang trace.
  await rows(page).first().getByRole('button', { name: '000000000001' }).click();
  await expect(rows(page)).toHaveCount(4);
  await expect(page.getByRole('status').filter({ hasText: 'Request 000000000001' })).toBeVisible();
  await page.getByRole('button', { name: 'Bỏ request', exact: true }).click();
  await expect(rows(page)).toHaveCount(5);

  await page.getByRole('button', { name: 'VLM', exact: true }).click();
  await expect(rows(page)).toHaveCount(1);
  await page.getByRole('button', { name: 'VLM', exact: true }).click();
  await page.getByRole('combobox', { name: 'Mức', exact: true }).click();
  await page.getByRole('option', { name: 'Lỗi', exact: true }).click();
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page).first()).toContainText('lỗi ValueError');
  await page.getByRole('button', { name: 'Bỏ lọc', exact: true }).click();

  await page.getByLabel('Lọc theo request_id').fill('000000000001');
  await page.getByRole('button', { name: 'Lọc', exact: true }).click();
  await expect(rows(page)).toHaveCount(4);
  await page.getByRole('button', { name: 'Mở trace', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Traces', exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});

test('viewer xem được Logs nhưng không thấy câu hỏi đã che / IP trong log của proxy', async ({ page }) => {
  await openLogs(page, 'viewer');
  await expect(rows(page)).toHaveCount(5);
  await rows(page).first().locator('td').first().click();
  await expect(page.locator('.log-detail')).toContainText('masked');
  await expect(page.locator('.log-detail')).not.toContainText('prompt_preview');
  await expect(page.locator('.log-detail')).not.toContainText('10.0.0.5');
});
