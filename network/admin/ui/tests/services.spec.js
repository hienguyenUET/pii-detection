import { test, expect } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => { window.cspViolations = []; document.addEventListener('securitypolicyviolation', (e) => window.cspViolations.push(e.violatedDirective)); });
});
test.afterEach(async ({ page }) => {
  expect(await page.evaluate(() => window.cspViolations)).toEqual([]);
});

async function openServices(page, role = 'admin') {
  await page.goto('/');
  await page.getByLabel('Tên đăng nhập').fill(role);
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Endpoint', exact: true, level: 2 })).toBeVisible();
  await page.getByRole('navigation', { name: 'Điều hướng chính' }).getByRole('button', { name: 'Monitoring', exact: true }).click();
  await page.getByRole('tab', { name: 'Dịch vụ', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Service Proxy' })).toBeVisible();
}
const panel = (page, name) => page.getByRole('region', { name: `Service ${name}`, exact: true });

test('5 panel với trạng thái, thanh uptime 90 ô, sự cố và lần restart', async ({ page }) => {
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await openServices(page);
  await expect(page).toHaveURL(/#monitoring\/services$/);
  for (const name of ['Proxy', 'Inspector', 'NER', 'OCR', 'VLM']) await expect(panel(page, name)).toBeVisible();
  await expect(page.locator('.hl-panel')).toHaveCount(5);
  await expect(panel(page, 'Proxy').locator('.hl-cell')).toHaveCount(90);
  await expect(panel(page, 'Proxy').locator('.hl-head .badge')).toHaveText('Đang chạy');
  await expect(panel(page, 'Inspector').locator('.hl-head .badge')).toHaveText('Down');
  await expect(panel(page, 'Inspector')).toContainText('đang diễn ra');
  await expect(panel(page, 'VLM').locator('.hl-head .badge')).toHaveText('Đã tắt');
  await expect(panel(page, 'NER')).toContainText('2 sự cố');
  await expect(panel(page, 'NER').locator('.hl-cell.hl-down, .hl-cell.hl-partial')).not.toHaveCount(0);
  await expect(panel(page, 'Proxy').locator('.hl-cell.hl-none')).not.toHaveCount(0); // 6 giờ không có dữ liệu
  await expect(panel(page, 'Proxy')).toContainText('restart xong');
  await expect(panel(page, 'Proxy').locator('.hl-mark')).toHaveCount(1);
  await expect(panel(page, 'OCR')).toContainText('restart một bên là restart cả hai');
  await expect(page.locator('.hl-meta')).toContainText('uv run proxy (stack.py)');
  expect(errors).toEqual([]);
});

test('đổi khoảng thời gian: 24 giờ và tuỳ chọn có kiểm tra', async ({ page }) => {
  await openServices(page);
  const requests = [];
  page.on('request', (r) => { if (r.url().includes('/api/services/health')) requests.push(new URL(r.url()).search); });
  await page.getByRole('combobox', { name: 'Khoảng thời gian' }).click();
  await page.getByRole('option', { name: '24 giờ', exact: true }).click();
  await expect.poll(() => requests.at(-1)).toBe('?range=24h');
  await expect(panel(page, 'NER')).toContainText('0 sự cố');
  await page.getByRole('combobox', { name: 'Khoảng thời gian' }).click();
  await page.getByRole('option', { name: 'Tuỳ chọn', exact: true }).click();
  await page.getByLabel('Từ').fill('2026-01-01T00:00');
  await page.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('tối đa 90 ngày');
  const from = new Date(Date.now() - 3 * 86400000);
  const pad = (n) => String(n).padStart(2, '0');
  await page.getByLabel('Từ').fill(`${from.getFullYear()}-${pad(from.getMonth() + 1)}-${pad(from.getDate())}T00:00`);
  await page.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect.poll(() => requests.at(-1)).toMatch(/^\?from=/);
  await expect(page.getByRole('alert')).toHaveCount(0);
});

test('restart có hộp xác nhận, nút giữ kích thước, service không quản lý thì bị khoá', async ({ page }) => {
  await openServices(page);
  await expect(panel(page, 'NER').getByRole('button', { name: 'Restart NER' })).toBeDisabled();
  const button = panel(page, 'OCR').getByRole('button', { name: 'Restart OCR' });
  const before = await button.boundingBox();
  await button.click();
  const dialog = page.getByRole('dialog', { name: 'Restart vision (OCR + VLM)?' });
  await expect(dialog).toContainText('OCR và VLM cùng dừng');
  await dialog.getByRole('button', { name: 'Huỷ', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await button.click();
  await page.getByRole('dialog').getByRole('button', { name: 'Restart', exact: true }).click();
  await expect(page.getByText('Đã gửi yêu cầu restart vision (OCR + VLM)')).toBeVisible();
  await expect(button).toHaveText('Đang restart');
  await expect(panel(page, 'VLM').getByRole('button', { name: 'Restart VLM' })).toBeDisabled();
  const during = await button.boundingBox();
  expect([during.width, during.height]).toEqual([before.width, before.height]);
  await expect(button).toHaveText('Restart', { timeout: 10000 });
  await expect(panel(page, 'OCR')).toContainText('restart xong');
});

test('viewer xem được panel nhưng không có nút restart', async ({ page }) => {
  await openServices(page, 'viewer');
  await expect(page.locator('.hl-panel')).toHaveCount(5);
  await expect(page.getByRole('button', { name: /^Restart/ })).toHaveCount(0);
});
