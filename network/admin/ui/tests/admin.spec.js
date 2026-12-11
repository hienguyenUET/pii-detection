import { test, expect } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => { window.cspViolations = []; document.addEventListener('securitypolicyviolation', (e) => window.cspViolations.push(e.violatedDirective)); });
});
test.afterEach(async ({ page }) => {
  expect(await page.evaluate(() => window.cspViolations)).toEqual([]);
});

async function login(page, role = 'admin') {
  await page.goto('/');
  await page.getByLabel('Tên đăng nhập').fill(role);
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Bảng endpoint' })).toBeVisible();
}
const nav = (page, name) => page.getByRole('tab', { name, exact: true }).first().click();

test('đăng nhập, sửa / lưu endpoint và kích thước nút ổn định', async ({ page }, testInfo) => {
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.goto('/');
  await page.getByLabel('Tên đăng nhập').fill('admin');
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.route('**/api/login', async (route) => { await new Promise((resolve) => setTimeout(resolve, 350)); await route.continue(); });
  const loginButton = page.getByRole('button', { name: 'Đăng nhập', exact: true });
  const before = await loginButton.boundingBox();
  await loginButton.click();
  const during = await page.getByRole('button', { name: 'Đang đăng nhập…' }).boundingBox();
  expect(during.width).toBe(before.width); expect(during.height).toBe(before.height);
  await expect(page.getByRole('heading', { name: 'Bảng endpoint' })).toBeVisible();
  const host = page.getByRole('textbox', { name: 'Host 1', exact: true });
  await host.fill('new.example.test');
  await expect(host).toBeFocused();
  await expect(page.getByLabel('Host endpoint 1', { exact: true })).toHaveValue('new.example.test');
  await expect(page.locator('#dirty')).toBeVisible();
  await page.getByRole('button', { name: 'Huỷ thay đổi' }).click();
  await expect(host).toHaveValue('api.example.test');
  await page.getByLabel('Hành động endpoint 1', { exact: true }).selectOption('pass');
  await expect(page.getByLabel('Parser endpoint 1', { exact: true })).toBeDisabled();
  await page.getByLabel('Hành động endpoint 1', { exact: true }).selectOption('mask');
  await expect(page.getByLabel('Parser endpoint 1', { exact: true })).toBeEnabled();
  await page.getByLabel('Ghi chú endpoint 1', { exact: true }).fill('test React');
  await page.route('**/api/endpoints', async (route) => {
    if (route.request().method() === 'POST') await new Promise((resolve) => setTimeout(resolve, 350));
    await route.continue();
  });
  const save = page.getByRole('button', { name: 'Lưu và kích hoạt', exact: true });
  const size = await save.boundingBox();
  await save.click();
  const saving = await page.getByRole('button', { name: 'Đang lưu…' }).boundingBox();
  expect(saving.width).toBe(size.width); expect(saving.height).toBe(size.height);
  await expect(page.locator('#dirty')).toBeHidden();
  await page.screenshot({ path: testInfo.outputPath('endpoints.png'), fullPage: true, animations: 'disabled' });
  await expect(page.getByRole('alert')).toContainText('Đã tạo');
  await page.getByLabel('URL thử').fill('https://api.example.test/v1/messages');
  await page.getByRole('button', { name: 'Thử', exact: true }).click();
  await expect(page.locator('.check-result')).toContainText('Che');
  await nav(page, 'Version');
  await expect(page.getByRole('heading', { name: 'Version policy' })).toBeVisible();
  expect(errors).toEqual([]);
  expect(await page.evaluate(() => window.cspViolations)).toEqual([]);
});

test('Đã gặp tạo đúng bản nháp khi chưa từng mở Endpoint', async ({ page }) => {
  await page.route('**/api/seen', (route) => route.fulfill({ json: { rows: [{ host: 'api.example.test', method: 'POST', path: '/new/{id}', suggest_path: '/new/[^/]+', count: 1, blocked: 1, last_status: 403, now: { decision: 'unknown-block', label: 'Chưa cấu hình' }, body_keys: ['messages'] }] } }));
  await page.goto('/#seen');
  await page.getByLabel('Tên đăng nhập').fill('admin');
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await page.getByRole('button', { name: 'Cấu hình', exact: true }).click();
  await expect(page.getByLabel('Path endpoint 2', { exact: true })).toHaveValue('/new/[^/]+');
  await expect(page.locator('#dirty')).toBeVisible();
});

test('Traces, Drawer, Monitoring, logout và quyền viewer', async ({ page }, testInfo) => {
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await login(page);
  await nav(page, 'Traces');
  const row = page.locator('#tab-traces tbody tr').first();
  await expect(row).toBeVisible();
  await row.click();
  const drawer = page.getByRole('dialog');
  await expect(drawer).toBeVisible();
  await expect(drawer.locator('.drawer-body')).toContainText('Các bước xử lý');
  await drawer.getByRole('tab', { name: 'Request', exact: true }).click();
  await expect(drawer.locator('pre').first()).toContainText('<img src=x onerror=alert(1)>');
  await expect(drawer.locator('img')).toHaveCount(0);
  await drawer.getByRole('button', { name: 'Xem thô' }).click();
  await expect(drawer.getByRole('button', { name: 'Xem đẹp' })).toHaveCSS('width', '120px');
  await drawer.locator('pre mark').first().click();
  await expect(drawer.locator('.entity').first()).toHaveAttribute('open', '');
  await page.screenshot({ path: testInfo.outputPath('trace-request.png'), animations: 'disabled' });
  for (const tab of ['Phản hồi', 'Tool', 'Hội thoại', 'Header']) {
    await drawer.getByRole('tab', { name: tab, exact: true }).click();
    await expect(drawer.locator('.drawer-body')).not.toBeEmpty();
  }
  await drawer.getByRole('button', { name: 'Đóng', exact: true }).click();
  await expect(drawer).toHaveCount(0);
  await row.click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(row).toBeFocused();
  await nav(page, 'Monitoring');
  await expect(page.locator('#monitor-panel .kpis')).toBeVisible();
  await expect(page.locator('#monitor-panel svg').first()).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('monitoring.png'), fullPage: true, animations: 'disabled' });
  const monitoring = page.locator('#tab-monitoring');
  for (const tab of ['Version', 'Hiệu năng', 'Luồng', 'Phát hiện']) {
    await monitoring.getByRole('tab', { name: tab, exact: true }).click();
    await expect(page.locator('#monitor-panel')).not.toBeEmpty();
  }
  await monitoring.getByRole('tab', { name: 'Version', exact: true }).click();
  await page.getByLabel('Chọn version 1 để so sánh').check();
  await page.getByLabel('Chọn version 2 để so sánh').check();
  await page.getByRole('button', { name: 'So sánh', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'So sánh số liệu' })).toBeVisible();
  await monitoring.getByRole('tab', { name: 'Tổng quan', exact: true }).click();
  await page.locator('#monitor-panel button.kpi').first().click();
  await expect(page.locator('#tab-traces')).toBeVisible();
  await page.getByRole('button', { name: 'Đăng xuất', exact: true }).click();
  await page.getByLabel('Tên đăng nhập').fill('viewer');
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Lưu và kích hoạt', exact: true })).toHaveCount(0);
  await nav(page, 'Traces');
  await expect(page.locator('#tab-traces tbody tr').first()).toBeVisible();
  await expect(page.getByRole('button', { name: 'Xuất JSONL' })).toHaveCount(0);
  await expect(page.getByText('10.9.8.7', { exact: true })).toHaveCount(0);
  await page.locator('#tab-traces tbody tr').first().click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('mobile và giảm chuyển động giữ nút trong khung', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await login(page);
  await expect(page.getByRole('button', { name: 'Lưu và kích hoạt', exact: true })).toHaveCSS('width', '160px');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await nav(page, 'Traces');
  await page.locator('#tab-traces tbody tr').first().click();
  const drawer = page.getByRole('dialog');
  await expect(drawer).toHaveCSS('width', '390px');
  await expect(drawer).toHaveCSS('transition-duration', '0s');
  await drawer.getByRole('button', { name: 'Đóng', exact: true }).click();
  await expect(drawer).toHaveCount(0);
});

test('transition Drawer, đổi bộ lọc nhanh và nhãn nút dài', async ({ page }) => {
  await login(page);
  await nav(page, 'Traces');
  const rows = page.locator('#tab-traces tbody tr');
  await expect(rows.first()).toBeVisible();
  let delayed;
  await page.route('**/api/traces?*', async (route) => {
    if (new URL(route.request().url()).searchParams.get('result') === 'blocked') {
      const response = await route.fetch();
      delayed = new Promise((resolve) => setTimeout(resolve, 400)).then(() => route.fulfill({ response }));
      await delayed;
    } else await route.continue();
  });
  await page.getByLabel('Kết quả', { exact: true }).selectOption('blocked');
  await expect.poll(() => !!delayed).toBe(true);
  await page.getByLabel('Kết quả', { exact: true }).selectOption('filtered');
  await delayed;
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toHaveClass(/r-row-filtered/);
  await rows.first().click();
  const drawer = page.getByRole('dialog');
  await expect(drawer).toBeVisible();
  await expect(drawer).toHaveCSS('transition-duration', '0.28s');
  const next = drawer.getByRole('button', { name: '← Trước' });
  const before = await next.boundingBox();
  await next.hover();
  expect((await next.boundingBox()).width).toBe(before.width);
  await drawer.getByRole('button', { name: 'Đóng', exact: true }).click();
  await expect(drawer).toHaveCount(0);
  expect(await page.locator('button.btn, button.MuiTab-root').evaluateAll((buttons) => buttons.every((button) => {
    const before = button.getBoundingClientRect();
    const label = button.querySelector('.button-label') || button;
    label.textContent = 'Nhãn kiểm thử rất dài để kiểm tra kích thước luôn giữ nguyên';
    const after = button.getBoundingClientRect();
    return before.width === after.width && before.height === after.height;
  }))).toBe(true);
});

test('bộ lọc Traces và Monitoring chỉ giữ các lựa chọn chính', async ({ page }) => {
  await login(page);
  await nav(page, 'Traces');
  const traces = page.locator('#tab-traces');
  await expect(traces.getByRole('combobox')).toHaveCount(2);
  await expect(traces.getByLabel('Tìm trace')).toBeVisible();
  await expect(traces.getByLabel('Khoảng thời gian', { exact: true })).toBeVisible();
  await expect(traces.getByLabel('Kết quả', { exact: true })).toBeVisible();
  await nav(page, 'Monitoring');
  const monitoring = page.locator('#tab-monitoring');
  await expect(monitoring.getByRole('combobox')).toHaveCount(2);
  await monitoring.getByRole('tab', { name: 'Phát hiện', exact: true }).click();
  await monitoring.getByRole('button', { name: 'Xem trace', exact: true }).first().click();
  const service = traces.getByRole('button', { name: 'Bỏ lọc Service: Từ điển', exact: true });
  await expect(service).toBeVisible();
  await service.click();
  await expect(service).toHaveCount(0);
  await traces.getByRole('button', { name: 'Bỏ lọc', exact: true }).click();
  await expect(traces.locator('.active-filters')).toHaveCount(0);
});

test('chi tiết trace không còn tab so sánh request trước', async ({ page }) => {
  await login(page);
  await nav(page, 'Traces');
  await page.locator('#tab-traces tbody tr').first().click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByRole('dialog').getByRole('tab', { name: 'So sánh', exact: true })).toHaveCount(0);
});
