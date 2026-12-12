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

test('5 panel với trạng thái, thanh uptime 30 ô (mỗi ô một ngày), sự cố và lần restart', async ({ page }) => {
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await openServices(page);
  await expect(page).toHaveURL(/#monitoring\/services$/);
  for (const name of ['Proxy', 'Inspector', 'NER', 'OCR', 'VLM']) await expect(panel(page, name)).toBeVisible();
  await expect(page.locator('.hl-panel')).toHaveCount(5);
  await expect(panel(page, 'Proxy').locator('.hl-cell')).toHaveCount(30);
  await expect(panel(page, 'Proxy').locator('.hl-axis')).toContainText('Hôm nay');
  await expect(panel(page, 'Proxy').locator('.hl-head .badge')).toHaveText('Đang chạy');
  await expect(panel(page, 'Inspector').locator('.hl-head .badge')).toHaveText('Down');
  await expect(panel(page, 'Inspector')).toContainText('đang diễn ra');
  await expect(panel(page, 'VLM').locator('.hl-head .badge')).toHaveText('Đã tắt');
  await expect(panel(page, 'NER')).toContainText('2 sự cố');
  await expect(panel(page, 'NER').locator('.hl-cell.hl-down, .hl-cell.hl-partial')).not.toHaveCount(0);
  await expect(panel(page, 'Proxy').locator('.hl-cell.hl-none')).not.toHaveCount(0); // các ngày trước khi có dữ liệu
  await expect(panel(page, 'Proxy')).toContainText('restart xong');
  await expect(panel(page, 'Proxy').locator('.hl-mark')).toHaveCount(1);
  await expect(panel(page, 'OCR')).toContainText('restart một bên là restart cả hai');
  await expect(page.locator('#tab-monitoring')).not.toContainText('mỗi ô');  // không còn dòng khoảng thời gian / bên giám sát
  await expect(page.locator('#tab-monitoring')).not.toContainText('Bên giám sát');
  expect(errors).toEqual([]);
});

test('xem 30 ngày một lần, lùi tối đa 90 ngày, nút giữ kích thước', async ({ page }) => {
  await openServices(page);
  const requests = [];
  page.on('request', (r) => { if (r.url().includes('/api/services/health')) requests.push(new URL(r.url()).searchParams); });
  const prev = page.getByRole('button', { name: '30 ngày trước', exact: true });
  const next = page.getByRole('button', { name: '30 ngày sau', exact: true });
  await expect(next).toBeDisabled();
  const size = await prev.boundingBox();
  await prev.click();
  await expect.poll(() => requests.at(-1)?.get('days')).toBe('30');
  const from = new Date(requests.at(-1).get('from'));
  expect([from.getHours(), from.getMinutes()]).toEqual([0, 0]);  // ô bắt đầu lúc 0 giờ giờ máy
  expect(Math.round((Date.now() - from) / 86400000)).toBeGreaterThanOrEqual(59);
  await expect(panel(page, 'Proxy').locator('.hl-cell')).toHaveCount(30);
  await expect(panel(page, 'Proxy').locator('.hl-axis')).not.toContainText('Hôm nay');
  await expect(panel(page, 'NER')).toContainText('0 sự cố');  // dữ liệu mẫu chỉ có 7 ngày gần nhất
  await prev.click();
  await expect(prev).toBeDisabled();  // 90 ngày lưu
  expect(await prev.boundingBox()).toEqual(size);
  await next.click();
  await next.click();
  await expect(next).toBeDisabled();
  await expect(panel(page, 'NER')).toContainText('2 sự cố');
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
