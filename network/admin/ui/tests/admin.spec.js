import { test, expect } from '@playwright/test';
import { action, fakeWrites, press } from './actions.js';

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
  await expect(page.getByRole('heading', { name: 'Endpoint', exact: true, level: 2 })).toBeVisible();
}
async function nav(page, name) {
  const link = page.getByRole('navigation', { name: 'Điều hướng chính' }).getByRole('button', { name, exact: true });
  if (page.viewportSize().width < 900) await page.getByRole('button', { name: 'Mở điều hướng', exact: true }).click();
  await link.click();
}
// Chi tiết trace nằm trong Drawer trên mọi kích thước màn hình.
const panel = (page) => page.getByRole('dialog', { name: 'Chi tiết trace', exact: true });
async function choose(page, label, option) {
  await page.getByRole('combobox', { name: label, exact: true }).click();
  await page.getByRole('option', { name: option, exact: true }).click();
}

test('đăng nhập, sửa endpoint áp dụng ngay, PII không còn tab Version, kích thước nút ổn định', async ({ page }, testInfo) => {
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
  await expect(page.getByRole('heading', { name: 'Endpoint', exact: true, level: 2 })).toBeVisible();
  const hosts = page.getByRole('treegrid', { name: 'Endpoint', exact: true });
  const endpoints = page.getByRole('treegrid', { name: 'Endpoint', exact: true });
  await hosts.getByText('api.example.test', { exact: true }).dblclick();
  await endpoints.getByText('/v1/messages', { exact: true }).dblclick();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(hosts.getByRole('textbox')).toHaveCount(0);
  await expect(endpoints.getByRole('textbox')).toHaveCount(0);
  // Không còn Huỷ / Lưu: Áp dụng trong popup là ghi luôn.
  const posts = await fakeWrites(page, '**/api/endpoints', 350);
  await expect(page.getByRole('button', { name: /^(Huỷ|Lưu) bảng endpoint$/ })).toHaveCount(0);
  await expect(page.getByLabel('Ghi chú thay đổi')).toHaveCount(0);
  await expect(page.locator('#dirty')).toHaveCount(0);
  await action(page, 'Thao tác endpoint 1', 'Sửa endpoint 1');
  const dialog = page.getByRole('dialog');
  const host = dialog.getByRole('textbox', { name: 'Endpoint', exact: true });
  await host.fill('new.example.test');
  await expect(host).toBeFocused();
  const apply = dialog.getByRole('button', { name: 'Áp dụng', exact: true });
  const size = await apply.boundingBox();
  await apply.click();
  const saving = await apply.boundingBox();
  expect(saving.width).toBe(size.width); expect(saving.height).toBe(size.height);
  await expect(page.getByRole('alert')).toContainText('Đã sửa endpoint new.example.test');
  await expect(dialog).toHaveCount(0);
  await expect(endpoints).toContainText('new.example.test');
  expect(posts).toHaveLength(1);
  expect(posts[0].endpoints.hosts[0].host).toBe('new.example.test');
  expect(posts[0].endpoints.endpoints[0].host).toBe('new.example.test');  // sub-endpoint theo host mới
  expect(posts[0].revision).toBe(1);
  await action(page, 'Thao tác sub-endpoint 1', 'Sửa sub-endpoint 1');
  await page.getByRole('combobox', { name: 'Hành động', exact: true }).click();
  await expect(page.getByRole('option')).toHaveText(['Cho qua', 'Chặn', 'Che PII']);
  await page.getByRole('option', { name: 'Chặn', exact: true }).click();
  await choose(page, 'Hành động', 'Che PII');
  // Che PII có ô chọn Parser; bảng cũ được chuyển: /v1/messages gán sẵn anthropic_messages.
  await expect(dialog.getByRole('combobox', { name: 'Parser', exact: true })).toContainText('anthropic_messages');
  await dialog.getByLabel('Ghi chú', { exact: true }).fill('test React');
  await page.screenshot({ path: testInfo.outputPath('endpoint-editor.png'), animations: 'disabled' });
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Đã sửa sub-endpoint');
  expect(posts).toHaveLength(2);
  expect(posts[1].revision).toBe(101);  // dùng lần sửa server vừa trả
  expect(posts[1].endpoints.endpoints[0]).toMatchObject({ note: 'test React', action: 'mask', parsers: ['anthropic_messages'] });
  expect(posts[1].endpoints.parsers.map(p => p.id)).toEqual(['openai_chat', 'openai_responses', 'anthropic_messages']);
  await page.locator('.table-scroll').evaluateAll((nodes) => nodes.forEach((node) => { node.scrollLeft = 0; }));
  await page.screenshot({ path: testInfo.outputPath('endpoints.png'), fullPage: true, animations: 'disabled' });
  await expect(page.getByRole('heading', { name: 'Thử với bảng đang soạn' })).toHaveCount(0);
  await expect(page.getByLabel('URL thử')).toHaveCount(0);
  // Version (tag) đã tạm bỏ: PII không còn tab Version.
  await nav(page, 'PII');
  await expect(page.getByRole('tab', { name: 'Version', exact: true })).toHaveCount(0);
  expect(errors).toEqual([]);
  expect(await page.evaluate(() => window.cspViolations)).toEqual([]);
});

test('một bảng: thêm, huỷ, xoá, đóng / mở endpoint và sub-endpoint', async ({ page }) => {
  await page.route('**/api/endpoints', async route => {
    const response = await route.fetch();
    const data = await response.json();
    delete data.endpoints.endpoints[0].method;
    await route.fulfill({ response, json: data });
  });
  const posts = await fakeWrites(page, '**/api/endpoints');
  await login(page);
  await expect(page.getByRole('treegrid')).toHaveCount(1);  // Endpoint chỉ còn một bảng (treetable)
  await expect(page.locator('#tab-endpoints').getByRole('table')).toHaveCount(1);  // bảng còn lại là card Parser
  await expect(page.getByRole('table', { name: 'Parser', exact: true })).toBeVisible();
  const table = page.getByRole('treegrid', { name: 'Endpoint', exact: true });
  const rows = table.locator('tbody tr');
  const dialog = page.getByRole('dialog');
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText('api.example.test');
  await expect(rows.nth(0)).toContainText('Cho qua');  // version cũ có "unknown": block, không còn tác dụng
  await expect(rows.nth(1)).toHaveClass(/ep-sub/);
  // Dòng cha đậm màu hơn dòng sub-endpoint.
  const bg = (row) => row.locator('td').first().evaluate(n => getComputedStyle(n).backgroundColor);
  expect(await bg(rows.nth(0))).toBe('rgb(232, 238, 246)');
  expect(await bg(rows.nth(0))).not.toBe(await bg(rows.nth(1)));
  await expect(rows.nth(1).locator('.method-chip')).toHaveText('ALL');
  await expect(table.getByText('Tắt', { exact: true })).toHaveCount(0);  // sub-endpoint không còn trạng thái
  await expect(rows.nth(0).locator('.method-chip.m-all')).toHaveText('ALL');
  await expect(table.getByRole('columnheader')).toHaveText(['Endpoint', 'Method', 'Hành động', 'Parser', 'Trả lại gốc', 'Ghi chú', 'Thao tác']);
  await action(page, 'Thao tác sub-endpoint 1', 'Sửa sub-endpoint 1');
  await expect(dialog.getByRole('combobox', { name: 'Method', exact: true })).toContainText('ALL');
  await dialog.getByRole('button', { name: 'Huỷ', exact: true }).click();
  await press(page, 'Thêm endpoint');
  await dialog.getByRole('textbox', { name: 'Endpoint', exact: true }).fill('cancel.example.test');
  await dialog.getByRole('button', { name: 'Huỷ', exact: true }).click();
  await expect(rows).toHaveCount(2);
  expect(posts).toHaveLength(0);  // Huỷ trong popup không gửi gì
  // Endpoint cha chặn, sub-endpoint cho qua.
  await press(page, 'Thêm endpoint');
  await dialog.getByRole('textbox', { name: 'Endpoint', exact: true }).fill('NEW.example.test');
  await expect(dialog.getByRole('combobox', { name: 'Hành động', exact: true })).toContainText('Cho qua');
  await expect(dialog.getByRole('combobox', { name: 'Method', exact: true })).toContainText('ALL');
  await expect(dialog.getByRole('combobox', { name: 'Method', exact: true })).toHaveAttribute('aria-disabled', 'true');
  await expect(dialog.getByRole('textbox')).toHaveCount(2);  // Endpoint, Ghi chú
  await choose(page, 'Hành động', 'Chặn');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(rows.nth(2)).toContainText('new.example.test');
  await expect(rows.nth(2)).toContainText('Chặn');
  await action(page, 'Thao tác endpoint 2', 'Thêm sub-endpoint cho endpoint 2');
  // Popup có đúng các trường như cột của bảng: Endpoint (path), Method, Hành động, Ghi chú.
  await expect(dialog.getByRole('textbox')).toHaveCount(2);
  await expect(dialog.getByRole('textbox', { name: 'Ghi chú', exact: true })).toBeVisible();
  await expect(dialog.getByRole('combobox')).toHaveCount(2);
  for (const name of ['Method', 'Hành động']) await expect(dialog.getByRole('combobox', { name, exact: true })).toBeVisible();
  await dialog.getByRole('textbox', { name: 'Path', exact: true }).fill('/open/.*');
  await choose(page, 'Hành động', 'Cho qua');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(rows).toHaveCount(4);
  await expect(rows.nth(3)).toHaveClass(/ep-sub/);
  await expect(rows.nth(3)).toContainText('/open/.*');
  await expect(rows.nth(3).locator('.method-chip.m-post')).toHaveText('POST');  // mỗi method một màu riêng
  expect(await rows.nth(3).locator('.method-chip').evaluate(n => getComputedStyle(n).backgroundColor))
    .not.toBe(await rows.nth(0).locator('.method-chip').evaluate(n => getComputedStyle(n).backgroundColor));
  await expect(rows.nth(2)).not.toContainText('sub-endpoint');  // không ghi số sub-endpoint
  await expect(rows.nth(1).locator('td').nth(3)).toHaveText('anthropic_messages');  // parser ở cột riêng
  await expect(rows.nth(1).locator('td').nth(2)).toHaveText('Che PII');
  await expect(rows.nth(3).locator('td').nth(3)).toHaveText('');  // Cho qua: không có parser
  // Đóng / mở endpoint cha: sub-endpoint ẩn rồi hiện lại, nút giữ nguyên kích thước.
  const toggle = table.getByRole('button', { name: 'Mở / đóng sub-endpoint của new.example.test', exact: true });
  const size = await toggle.boundingBox();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');
  await expect(rows.nth(2)).toHaveAttribute('aria-level', '1');
  await expect(rows.nth(3)).toHaveAttribute('aria-level', '2');
  await toggle.click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'false');
  await expect(rows.nth(2)).toHaveAttribute('aria-expanded', 'false');
  await expect(rows).toHaveCount(3);
  await expect(table).not.toContainText('/open/.*');
  expect(await toggle.boundingBox()).toEqual(size);
  await table.getByRole('button', { name: 'Mở / đóng sub-endpoint của api.example.test', exact: true }).click();
  await expect(rows).toHaveCount(2);
  await table.getByRole('button', { name: 'Mở / đóng sub-endpoint của api.example.test', exact: true }).click();
  await toggle.click();
  await expect(rows).toHaveCount(4);
  await expect(rows.nth(3)).toContainText('/open/.*');
  await action(page, 'Thao tác sub-endpoint 2', 'Sửa sub-endpoint 2');
  await dialog.getByRole('textbox', { name: 'Path', exact: true }).fill('/cancelled-edit');
  await page.keyboard.press('Escape');
  await expect(rows.nth(3)).toContainText('/open/.*');
  await action(page, 'Thao tác sub-endpoint 2', 'Sửa sub-endpoint 2');
  await expect(dialog.getByRole('checkbox')).toHaveCount(0);  // popup không còn trường trạng thái
  await expect(dialog.getByRole('textbox', { name: 'Path (regex)', exact: true })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Huỷ', exact: true }).click();
  await toggle.click();
  await action(page, 'Thao tác endpoint 2', 'Thêm sub-endpoint cho endpoint 2');
  await dialog.getByRole('textbox', { name: 'Path', exact: true }).fill('/second');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(toggle).toHaveAttribute('aria-expanded', 'true');  // tự mở để thấy dòng mới
  await expect(rows).toHaveCount(5);
  page.once('dialog', d => d.accept());
  await action(page, 'Thao tác sub-endpoint 3', 'Xoá sub-endpoint 3');
  await expect(rows).toHaveCount(4);
  page.once('dialog', d => d.dismiss());
  await action(page, 'Thao tác endpoint 2', 'Xoá endpoint 2');
  await expect(rows).toHaveCount(4);
  page.once('dialog', async d => {
    expect(d.message()).toContain('1 sub-endpoint');
    await d.accept();
  });
  await action(page, 'Thao tác endpoint 2', 'Xoá endpoint 2');
  await expect(rows).toHaveCount(2);
  page.once('dialog', d => d.dismiss());
  await action(page, 'Thao tác sub-endpoint 1', 'Xoá sub-endpoint 1');
  await expect(table).toContainText('messages');
  page.once('dialog', d => d.accept());
  await action(page, 'Thao tác sub-endpoint 1', 'Xoá sub-endpoint 1');
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText('api.example.test');
  page.once('dialog', d => d.accept());
  await action(page, 'Thao tác endpoint 1', 'Xoá endpoint 1');
  await expect(table).toContainText('Chưa có endpoint');
  // Mỗi Áp dụng / Xoá (đã xác nhận) là một lần ghi; Huỷ / Esc / bỏ xác nhận không gửi gì.
  expect(posts).toHaveLength(7);
  expect(posts.at(-1).endpoints).toMatchObject({ hosts: [], endpoints: [] });  // parser giữ nguyên
  expect(posts.map(post => post.revision)).toEqual([1, 101, 102, 103, 104, 105, 106]);
});

test('sub-endpoint đã tắt bị bỏ ở lần sửa tiếp theo và báo cho admin', async ({ page }) => {
  await page.route('**/api/endpoints', async route => {
    if (route.request().method() !== 'GET') return route.continue();
    const response = await route.fetch();
    const data = await response.json();
    data.endpoints.endpoints.push({ id: 'old-off', host: 'api.example.test', method: 'GET', path: '/old', action: 'block', enabled: false });
    await route.fulfill({ response, json: data });
  });
  await login(page);
  await expect(page.getByRole('alert')).toContainText('1 sub-endpoint đã tắt');
  const table = page.getByRole('treegrid', { name: 'Endpoint', exact: true });
  await expect(table).not.toContainText('old-off');
  await expect(table.locator('tbody tr')).toHaveCount(2);
  await expect(page.locator('#dirty')).toHaveCount(0);
});

test('trả lại giá trị gốc: chỉ dòng Che PII, bật / tắt ghi ngay, popup có ô chọn', async ({ page }) => {
  await page.route('**/api/endpoints', async (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const response = await route.fetch();
    const data = await response.json();
    data.endpoints.endpoints = [{ id: 'msg', host: 'api.example.test', method: 'POST', path: '/v1/messages', action: 'mask' },
      { id: 'tel', host: 'api.example.test', method: 'POST', path: '/telemetry', action: 'pass', restore: true }];
    await route.fulfill({ response, json: data });
  });
  const posts = await fakeWrites(page, '**/api/endpoints');
  await login(page);
  const rows = page.getByRole('treegrid', { name: 'Endpoint', exact: true }).locator('tbody tr');
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(1).locator('td').nth(4)).toHaveText('Không');
  await expect(rows.nth(2).locator('td').nth(4)).toHaveText('');  // Cho qua: không có tuỳ chọn
  await page.getByRole('button', { name: 'Thao tác sub-endpoint 1', exact: true }).click();
  await expect(page.getByRole('menuitem', { name: 'Bật tắt trả lại giá trị gốc cho sub-endpoint /v1/messages', exact: true })).toHaveText(/Bật trả lại gốc/);
  await page.getByRole('menuitem', { name: 'Bật tắt trả lại giá trị gốc cho sub-endpoint /v1/messages', exact: true }).click();
  await expect(rows.nth(1).locator('td').nth(4)).toHaveText('Bật');
  expect(posts).toHaveLength(1);
  expect(posts[0].endpoints.endpoints[0].restore).toBe(true);
  expect(posts[0].endpoints.endpoints[1].restore).toBeUndefined();  // dòng không phải Che PII không ghi khoá
  await page.getByRole('button', { name: 'Thao tác sub-endpoint 2', exact: true }).click();
  await expect(page.getByRole('menuitem', { name: /trả lại giá trị gốc/ })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await action(page, 'Thao tác sub-endpoint 1', 'Sửa sub-endpoint 1');
  const dialog = page.getByRole('dialog');
  const box = dialog.getByRole('checkbox', { name: 'Trả lại giá trị gốc trong phản hồi', exact: true });
  await expect(box).toBeChecked();
  await box.uncheck();
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(rows.nth(1).locator('td').nth(4)).toHaveText('Không');
  expect(posts[1].endpoints.endpoints[0].restore).toBeUndefined();
  await action(page, 'Thao tác sub-endpoint 2', 'Sửa sub-endpoint 2');
  await expect(dialog.getByRole('checkbox', { name: 'Trả lại giá trị gốc trong phản hồi', exact: true })).toHaveCount(0);
});

test('viewer thấy trạng thái trả lại gốc, không có thao tác', async ({ page }) => {
  await page.route('**/api/endpoints', async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    data.endpoints.endpoints = [{ id: 'msg', host: 'api.example.test', method: 'POST', path: '/v1/messages', action: 'mask', restore: true }];
    await route.fulfill({ response, json: data });
  });
  await login(page, 'viewer');
  const table = page.getByRole('treegrid', { name: 'Endpoint', exact: true });
  await expect(table.locator('tbody tr').nth(1).locator('td').nth(4)).toHaveText('Bật');
  await expect(table.getByRole('button', { name: /Thao tác/ })).toHaveCount(0);
});

test('link #seen cũ mở Endpoint › Đã gặp, thêm API mở sẵn popup Chặn ở Cấu hình', async ({ page }) => {
  await page.route('**/api/seen', (route) => route.fulfill({ json: { rows: [{ host: 'api.example.test', method: 'POST', path: '/new/{id}', suggest_path: '/new/[^/]+', count: 1, blocked: 0, last_status: 200, now: { decision: 'default', endpoint: null, label: 'Cho qua (mặc định, không quét)' }, body_keys: ['messages'] }] } }));
  await page.goto('/#seen');
  await page.getByLabel('Tên đăng nhập').fill('admin');
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Endpoint', exact: true, level: 2 })).toBeVisible();
  await expect(page.getByRole('tab', { name: 'Đã gặp', exact: true })).toHaveAttribute('aria-selected', 'true');
  const navigation = page.getByRole('navigation', { name: 'Điều hướng chính' });
  await expect(navigation.getByRole('button', { name: 'Endpoint', exact: true })).toHaveAttribute('aria-current', 'page');
  await expect(navigation.getByRole('button', { name: 'API History', exact: true })).toHaveCount(0);
  await expect(page).toHaveURL(/#endpoints\/seen$/);
  await page.getByRole('tab', { name: 'Cấu hình', exact: true }).click();
  await expect(page).toHaveURL(/#endpoints$/);
  const posts = await fakeWrites(page, '**/api/endpoints');
  await page.getByRole('tab', { name: 'Đã gặp', exact: true }).click();
  await press(page, 'Thêm API 1 vào bảng Endpoint');
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByRole('textbox', { name: 'Path', exact: true })).toHaveValue('/new/[^/]+');
  await expect(dialog.getByRole('combobox', { name: 'Hành động', exact: true })).toContainText('Chặn');
  expect(posts).toHaveLength(0);  // chưa ghi cho tới khi bấm Áp dụng
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  const endpoints = page.getByRole('treegrid', { name: 'Endpoint', exact: true });
  await expect(endpoints).toContainText('/new/[^/]+');
  await expect(endpoints.locator('tbody tr').last()).toContainText('Chặn');
  expect(posts).toHaveLength(1);
});

test('Endpoint › Đã gặp lọc tất cả hoặc chỉ API chưa có trong bảng Endpoint', async ({ page }) => {
  await page.route('**/api/seen', (route) => route.fulfill({ json: { rows: [
    { host: 'api.example.test', method: 'POST', path: '/v1/messages', suggest_path: '/v1/messages', count: 2, blocked: 0, last_status: 200, now: { decision: 'mask', endpoint: 'messages', label: 'Che' }, body_keys: ['messages'] },
    { host: 'api.example.test', method: 'GET', path: '/v1/models', suggest_path: '/v1/models', count: 1, blocked: 0, last_status: 200, now: { decision: 'nobody', endpoint: null, label: 'Cho qua (không có body)' }, body_keys: [] },
    { host: 'api.example.test', method: 'POST', path: '/new', suggest_path: '/new', count: 1, blocked: 1, last_status: 403, now: { decision: 'default', endpoint: null, label: 'Cho qua (mặc định, không quét)' }, body_keys: ['x'] }
  ] } }));
  await login(page);
  await page.getByRole('tab', { name: 'Đã gặp', exact: true }).click();
  const rows = page.getByRole('table', { name: 'Endpoint đã gặp', exact: true }).locator('tbody tr');
  await expect(page.getByRole('combobox', { name: 'Lọc endpoint', exact: true })).toContainText('Chưa có trong bảng Endpoint');
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText('/v1/models');
  await expect(rows.last()).toContainText('/new');
  await expect(rows.last()).toHaveClass(/needs/);  // cho qua mà không quét
  await choose(page, 'Lọc endpoint', 'Tất cả endpoint');
  await expect(rows).toHaveCount(3);
  await expect(rows.first()).toContainText('/v1/messages');
});

test('Endpoint › Đã gặp liệt kê traffic không giải mã và thêm host vào bảng Endpoint', async ({ page }) => {
  const at = '2026-12-11T00:00:00+00:00';
  await page.route('**/api/seen', (route) => route.fulfill({ json: { rows: [], hosts: [
    { kind: 'tunnel', host: 'gemini.example.test', port: 443, method: '', path: '', client_addr: '192.168.64.4', client_app: 'browser', count: 3, first_seen: at, last_seen: at },
    { kind: 'http', host: 'plain.example.test', port: 80, method: 'GET', path: '/u/{id}', client_addr: '192.168.64.4', client_app: 'curl', count: 1, first_seen: at, last_seen: at }
  ] } }));
  await login(page);
  await page.getByRole('tab', { name: 'Đã gặp', exact: true }).click();
  const table = page.getByRole('table', { name: 'Traffic không giải mã', exact: true });
  const rows = table.locator('tbody tr');
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText('HTTPS (tunnel)');
  await expect(rows.first()).toContainText('192.168.64.4');
  await expect(rows.last()).toContainText('/u/{id}');
  await choose(page, 'Lọc loại traffic', 'HTTP');
  await expect(rows).toHaveCount(1);
  await choose(page, 'Lọc loại traffic', 'Mọi loại');
  const posts = await fakeWrites(page, '**/api/endpoints');
  await press(page, 'Thêm host gemini.example.test');
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByRole('textbox', { name: 'Endpoint', exact: true })).toHaveValue('gemini.example.test');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(page.getByRole('treegrid', { name: 'Endpoint', exact: true })).toContainText('gemini.example.test');
  expect(posts.map(post => post.endpoints.hosts.at(-1).host)).toEqual(['gemini.example.test']);
});

test('dropdown thao tác hỗ trợ bàn phím, đóng ngoài menu, chỉ có sửa / bật tắt trả lại gốc / xoá', async ({ page }, testInfo) => {
  await login(page);
  const row = page.locator('table.endpoint-grid tbody tr.ep-sub').first();
  await expect(row.getByRole('button')).toHaveCount(1);
  const trigger = row.getByRole('button', { name: 'Thao tác sub-endpoint 1', exact: true, includeHidden: true });
  await expect(trigger).toHaveAttribute('aria-expanded', 'false');
  await trigger.focus();
  await page.keyboard.press('Enter');
  const menu = page.getByRole('menu', { name: 'Thao tác sub-endpoint 1', exact: true });
  await expect(menu).toBeVisible();
  await expect(trigger).toHaveAttribute('aria-expanded', 'true');
  await expect(menu.getByRole('menuitem', { name: 'Sửa sub-endpoint 1', exact: true })).toBeFocused();
  await expect(menu.getByRole('menuitem')).toHaveCount(3);  // sub-endpoint Che PII có thêm Bật trả lại gốc
  await page.keyboard.press('ArrowDown');
  await page.keyboard.press('ArrowDown');
  await expect(menu.getByRole('menuitem', { name: 'Xoá sub-endpoint 1', exact: true })).toBeFocused();
  await page.screenshot({ path: testInfo.outputPath('actions-desktop.png'), animations: 'disabled' });
  await page.keyboard.press('Escape');
  await expect(menu).toHaveCount(0);
  await expect(trigger).toBeFocused();
  await trigger.click();
  await page.mouse.click(10, 10);
  await expect(menu).toHaveCount(0);
  await expect(trigger).toBeFocused();
  await page.setViewportSize({ width: 390, height: 844 });
  await trigger.click();
  await expect(menu).toBeInViewport();
  expect(await menu.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('actions-mobile.png'), animations: 'disabled' });
  await page.keyboard.press('Escape');
  await action(page, 'Thao tác sub-endpoint 1', 'Sửa sub-endpoint 1');
  await expect(page.getByRole('dialog').getByRole('textbox', { name: 'Path', exact: true })).toBeFocused();
});

test('trace giữ kích hoạt, xuất file và quyền truy cập', async ({ page }) => {
  await login(page);
  await nav(page, 'Traces');
  const exported = page.waitForEvent('download');
  await press(page, 'Xuất trace JSONL');
  expect((await exported).suggestedFilename()).toMatch(/\.jsonl$/);
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const detail = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Thao tác với trace', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Tải trace JSON', exact: true }).click();
  expect((await detail).suggestedFilename()).toMatch(/^trace-.*\.json$/);
  await expect(panel(page)).toBeVisible();
});

test('Traces, panel chi tiết 2 cột, Monitoring, logout và quyền viewer', async ({ page }, testInfo) => {
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await login(page);
  await nav(page, 'Traces');
  const row = page.locator('#tab-traces tbody tr.r-row-filtered').first();
  await expect(row).toBeVisible();
  await expect(page.locator('#tab-traces thead th')).toHaveText(['#', 'Trace ID', 'Đích', 'Kết quả', 'Status', 'Thời lượng', 'Thời điểm']);
  await expect(page.locator('#tab-traces tbody tr.r-row-filtered').first().locator('.c-id')).toHaveText(/^[0-9a-f]{12}$/);  // id đầy đủ
  // Nút nhãn không bị cắt "…" trong khung cố định (trước khi panel phủ danh sách).
  const fits = (locator) => locator.evaluate((node) => node.scrollWidth <= node.clientWidth);
  const exportLabel = page.getByRole('button', { name: 'Xuất trace JSONL', exact: true }).locator('.button-label');
  await expect(exportLabel).toHaveText('Xuất JSONL');
  expect(await fits(exportLabel)).toBe(true);
  await row.click();
  const drawer = panel(page);
  await expect(drawer).toBeVisible();
  await expect(drawer.locator('.td-cols > *')).toHaveCount(2);
  await expect(drawer.getByRole('tab', { name: 'Request' })).toHaveAttribute('aria-selected', 'true');
  await expect(drawer.getByRole('region', { name: 'Spans', exact: true })).toBeVisible();
  const center = drawer.getByRole('region', { name: 'Chi tiết span', exact: true });
  await expect(center.getByRole('tab')).toHaveText(['Request', 'Response', 'Attributes', 'Events', 'Che dữ liệu', 'Tóm tắt']);
  await expect(center.locator('.turn-text').first()).toContainText('<img src=x onerror=alert(1)>');
  await expect(drawer.locator('img')).toHaveCount(0);
  // Bấm placeholder mở đúng phát hiện trong tab Che dữ liệu, bấm lần nữa quay về nội dung.
  await center.locator('.turn-text mark').first().click();
  const masking = drawer.getByRole('region', { name: 'Che dữ liệu', exact: true });
  await expect(masking.locator('.entity').first()).toHaveAttribute('open', '');
  await masking.locator('.entity mark').first().click();
  await expect(center.locator('mark.ph.pulse').first()).toBeVisible();
  const request = center.getByRole('region', { name: 'Request', exact: true });
  await center.getByRole('button', { name: 'JSON', exact: true }).click();
  await expect(request.locator('pre').first()).toContainText('messages');
  await center.getByRole('button', { name: 'Pretty', exact: true }).click();
  await page.screenshot({ path: testInfo.outputPath('trace-request.png'), animations: 'disabled' });
  await drawer.getByRole('tab', { name: 'Che dữ liệu' }).click();
  await expect(masking).toContainText('Kết quả chung');
  await drawer.getByRole('tab', { name: 'Tóm tắt', exact: true }).click();
  await expect(drawer.locator('.td-summary')).toContainText('Kết quả chung');
  await drawer.getByRole('tab', { name: 'Request' }).click();
  await drawer.getByRole('button', { name: 'Đóng', exact: true }).click();
  await expect(drawer).toHaveCount(0);
  await row.click();
  await expect(panel(page)).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(panel(page)).toHaveCount(0);
  await expect(row).toBeFocused();
  await nav(page, 'Monitoring');
  await expect(page.locator('#monitor-panel .kpis')).toBeVisible();
  await expect(page.locator('#monitor-panel svg').first()).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('monitoring.png'), fullPage: true, animations: 'disabled' });
  const monitoring = page.locator('#tab-monitoring');
  await monitoring.getByRole('tab', { name: 'Dịch vụ', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Service Proxy' })).toBeVisible();
  await monitoring.getByRole('tab', { name: 'Tổng quan', exact: true }).click();
  await page.locator('#monitor-panel button.kpi', { hasText: 'Đã che rồi gửi' }).click();
  await expect(page.locator('#tab-traces')).toBeVisible();
  await page.getByRole('button', { name: 'Đăng xuất', exact: true }).click();
  await page.getByLabel('Tên đăng nhập').fill('viewer');
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.getByRole('button', { name: 'Thêm endpoint', exact: true })).toHaveCount(0);
  await expect(page.locator('#tab-endpoints').getByRole('button', { name: /^(Thao tác|Thêm|Sửa|Xoá|Huỷ|Lưu)/ })).toHaveCount(0);
  await expect(page.getByRole('treegrid', { name: 'Endpoint', exact: true }).getByRole('textbox')).toHaveCount(0);
  await nav(page, 'Traces');
  await expect(page.locator('#tab-traces tbody tr').first()).toBeVisible();
  await expect(page.locator('#tab-traces thead th', { hasText: 'Input' })).toHaveCount(0);  // không còn cột Input
  await expect(page.getByRole('button', { name: 'Tải lại', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Xuất trace JSONL', exact: true })).toHaveCount(0);
  await expect(page.getByText('10.9.8.7', { exact: true })).toHaveCount(0);
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();  // viewer: chỉ danh sách
  await expect(panel(page)).toHaveCount(0);
  await nav(page, 'Monitoring');  // viewer xem được Dịch vụ nhưng không có nút restart
  await page.locator('#tab-monitoring').getByRole('tab', { name: 'Dịch vụ', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Service Proxy' })).toBeVisible();
  await expect(page.getByRole('button', { name: /^Restart /i })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('Monitoring: biểu đồ theo nhóm, hash cũ về Tổng quan, 6 KPI (Lỗi và Huỷ tách riêng), không hiển thị phiên bản', async ({ page }, testInfo) => {
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await login(page);
  await nav(page, 'Monitoring');
  const monitoring = page.locator('#tab-monitoring');
  await expect(monitoring.getByRole('tab')).toHaveText(['Tổng quan', 'Nguồn', 'Bảo vệ dữ liệu', 'Hiệu năng', 'Tài nguyên', 'Dịch vụ']);
  await expect(page.getByRole('combobox', { name: 'Khoảng thời gian', exact: true })).toContainText('7 ngày');
  await expect(page.locator('#monitor-panel .kpi')).toHaveCount(6);
  await expect(page.locator('#monitor-panel .kpi-label')).toHaveText(['Tổng request', 'Cho qua', 'Đã che rồi gửi', 'Bị chặn', 'Lỗi', 'Huỷ']);
  await expect(monitoring.locator('.kpi-value')).toHaveText(['54', '51', '2', '1', '0', '0']);
  await expect(monitoring.locator('.kpi-hint').first()).toContainText('Đã gửi 53');
  await expect(monitoring.getByText('Có mã phản hồi cho 53 / 53 request đã gửi.')).toBeVisible();
  await expect(monitoring.locator('.mo-ring')).toContainText('100%');
  await expect(monitoring.locator('svg.plot')).toHaveCount(1);
  await expect(monitoring).not.toContainText(/bản sửa|phiên bản|policy|\br\d+\b/i);
  await page.screenshot({ path: testInfo.outputPath('monitoring-overview.png'), fullPage: true, animations: 'disabled' });
  await choose(page, 'Khoảng thời gian', '30 ngày');
  await monitoring.getByRole('tab', { name: 'Bảo vệ dữ liệu' }).click();
  await expect(monitoring.getByRole('tabpanel', { name: 'Bảo vệ dữ liệu' })).toBeVisible();
  await expect(monitoring.locator('svg .r-masked').first()).toBeVisible();
  await expect(monitoring.locator('button.hbar .hbar-label')).toHaveText(['Endpoint', 'Từ điển', 'CUSTOMER_NAME']);
  await expect(monitoring.locator('button.hbar .hbar-num')).toHaveText(['1 (100%)', '2 (3.7%)', '4']);
  await page.screenshot({ path: testInfo.outputPath('monitoring-protection.png'), fullPage: true, animations: 'disabled' });
  await monitoring.getByRole('tab', { name: 'Hiệu năng' }).click();
  await expect(monitoring.getByRole('img', { name: 'Độ trễ p95 theo thời gian' })).toBeVisible();
  await expect(monitoring.getByRole('table', { name: 'Độ trễ theo bước' })).toContainText('Inspector');
  await expect(monitoring.locator('.mo-percentile .p95').first()).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('monitoring-performance.png'), fullPage: true, animations: 'disabled' });
  await monitoring.getByRole('tab', { name: 'Tài nguyên' }).click();
  await expect(monitoring.getByRole('combobox')).toContainText('30 ngày');
  await expect(monitoring.locator('svg .r-input_tokens').first()).toBeVisible();
  await expect(monitoring.locator('svg .r-output_tokens').first()).toBeVisible();
  await expect(page).toHaveURL(/#monitoring\/usage$/);
  await page.screenshot({ path: testInfo.outputPath('monitoring-usage.png'), fullPage: true, animations: 'disabled' });
  // Hash cũ của hai tab đã bỏ về Tổng quan; #monitoring/services giữ nguyên.
  for (const old of ['#monitoring/versions', '#monitoring/latency']) {
    await page.goto(`/${old}`);
    await expect(page).toHaveURL(/#monitoring\/overview$/);
    await expect(monitoring.getByRole('tab', { name: 'Tổng quan', exact: true })).toHaveAttribute('aria-selected', 'true');
  }
  await page.goto('/#monitoring/services');
  await expect(page).toHaveURL(/#monitoring\/services$/);
  await expect(page.getByRole('region', { name: 'Service Proxy' })).toBeVisible();
  expect(errors).toEqual([]);
});

test('Monitoring trên điện thoại, viewer mở đúng nguồn và kết quả', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await login(page, 'viewer');
  await nav(page, 'Monitoring');
  const panel = page.locator('#monitor-panel');
  await expect(panel.locator('.kpi-value')).toHaveText(['54', '51', '2', '1', '0', '0']);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await expect(page.getByRole('tab', { name: 'Dịch vụ', exact: true })).toBeInViewport({ ratio: 1 });
  await page.screenshot({ path: testInfo.outputPath('monitoring-mobile.png'), fullPage: true, animations: 'disabled' });
  for (const name of ['Bảo vệ dữ liệu', 'Hiệu năng', 'Tài nguyên', 'Nguồn']) {
    await page.getByRole('tab', { name, exact: true }).click();
    await expect(page.getByRole('tabpanel', { name, exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
    if (name === 'Bảo vệ dữ liệu') await expect(panel.locator('div.hbar .hbar-num')).toHaveText(['50 (98%)', '1 (2.0%)']);
  }
  const group = panel.getByRole('group', { name: 'Nhóm theo' });
  await group.getByText('Endpoint').click();
  await expect(panel.getByRole('table', { name: 'Request theo Endpoint' })).toContainText('messages');
  await group.getByText('Model').click();
  await expect(panel.locator('.mo-sources .hbar-label')).toContainText(['claude-x']);
  await page.screenshot({ path: testInfo.outputPath('monitoring-sources-mobile.png'), fullPage: true, animations: 'disabled' });
  await panel.getByRole('button', { name: 'claude-x · Cho qua · 51' }).click();
  const traces = page.locator('#tab-traces');
  await expect(traces.locator('.trace-fields')).toContainText('Model: claude-x');
  await expect(traces.locator('.active-filter')).toHaveCount(1);
  await expect(traces.locator('tbody tr.r-row-passed')).toHaveCount(20);
  await expect(traces).not.toContainText('10.9.8.7');
});

test('Monitoring phân biệt lỗi kết nối với mã HTTP và số liệu ảnh với token', async ({ page }) => {
  await login(page);
  await page.route('**/api/monitoring?*', async route => {
    const data = await (await route.fetch()).json();
    Object.assign(data.overview, {
      http: { '2xx': 30, '4xx': 8, '5xx': 2 }, failures: { upstream_error: 2, cancelled: 1 },
      results: { passed: 48, filtered: 2, blocked: 1, error: 2, cancelled: 1 },
      images: { clean: 7, masked: 2, blocked: 1 },
    });
    data.overview.totals.requests_with_usage = 0;
    await route.fulfill({ json: data });
  });
  await nav(page, 'Monitoring');
  const panel = page.locator('#monitor-panel');
  await expect(panel.locator('.mo-ring')).toContainText('75%');
  await expect(panel.locator('.hbar-num')).toHaveText(['2', '1']);
  await page.getByRole('tab', { name: 'Tài nguyên' }).click();
  await expect(panel.getByText('Chưa có số liệu token.')).toBeVisible();
  await expect(panel.locator('svg.plot')).toHaveCount(0);
  await expect(panel.locator('section').filter({ hasText: 'Kết quả xử lý ảnh' }).locator('.hbar-num')).toHaveText(['7', '2', '1', '0']);
});

test('Monitoring dùng chung số liệu giữa các tab, dừng tự tải khi tắt hoặc chuyển sang Dịch vụ', async ({ page }) => {
  await page.clock.install();
  await login(page);
  let loads = 0;
  page.on('request', request => { if (new URL(request.url()).pathname === '/api/monitoring') loads++; });
  await nav(page, 'Monitoring');
  const panel = page.locator('#monitor-panel');
  await expect(panel.locator('.kpi')).toHaveCount(6);
  const auto = panel.getByRole('checkbox', { name: 'Tự tải mỗi 30 giây' });
  await auto.uncheck();
  await page.getByRole('tab', { name: 'Hiệu năng' }).click();
  await page.clock.fastForward(31000);
  expect(loads).toBe(1);
  await auto.check();
  await page.clock.fastForward(31000);
  await expect.poll(() => loads).toBe(2);
  await page.getByRole('tab', { name: 'Dịch vụ' }).click();
  await expect(page.getByRole('region', { name: 'Service Proxy' })).toBeVisible();
  await page.clock.fastForward(31000);
  expect(loads).toBe(2);
});

test('Monitoring tách số liệu cũ, lỗi tải và bộ lọc trống', async ({ page }) => {
  await login(page);
  await page.route('**/api/monitoring?*', async route => {
    const url = new URL(route.request().url());
    if (url.searchParams.get('range') === '90d') return route.fulfill({ status: 503, json: { error: 'Lỗi đọc metrics' } });
    const data = await (await route.fetch()).json();
    data.overview.http = {};
    if (url.searchParams.get('range') === '24h') data.overview.totals.requests = 0;
    await route.fulfill({ json: data });
  });
  await nav(page, 'Monitoring');
  const panel = page.locator('#monitor-panel');
  await expect(panel.getByText('Chưa ghi nhận mã phản hồi.')).toBeVisible();
  await choose(page, 'Khoảng thời gian', '24 giờ');
  await expect(panel.getByText(/Không có request trong khoảng này/)).toBeVisible();
  await expect(panel.locator('.kpi')).toHaveCount(0);
  await choose(page, 'Khoảng thời gian', '90 ngày');
  await expect(panel.getByRole('alert')).toContainText('Lỗi đọc metrics');
  await panel.getByText('Bỏ lọc').click();
  await expect(panel.locator('.kpi')).toHaveCount(6);
});

test('Monitoring › drill-down: 90 ngày mở Traces đúng cửa sổ, Tất cả giữ cửa sổ mở, rỗng thì nói rõ', async ({ page }) => {
  await login(page);
  const activity = [];
  page.on('request', (request) => { if (request.url().includes('/api/activity')) activity.push(new URL(request.url())); });
  await nav(page, 'Monitoring');
  await choose(page, 'Khoảng thời gian', '90 ngày');
  await expect(page.getByRole('combobox', { name: 'Khoảng thời gian', exact: true })).toContainText('90 ngày');
  await page.locator('#monitor-panel button.kpi', { hasText: 'Bị chặn' }).click();
  await expect(page.getByRole('combobox', { name: 'Thời gian', exact: true })).toContainText('Tự chọn');
  await expect.poll(() => activity.filter(u => u.searchParams.get('result') === 'blocked').length).toBeGreaterThan(0);
  const blocked = activity.filter(u => u.searchParams.get('result') === 'blocked').pop();
  expect(blocked.searchParams.has('type')).toBe(false);  // không còn Loại
  expect(blocked.searchParams.has('range')).toBe(false);
  const span = Date.parse(blocked.searchParams.get('to')) - Date.parse(blocked.searchParams.get('from'));
  expect(span).toBeGreaterThanOrEqual(90 * 86400000);  // đúng 90 ngày (làm tròn đầu giờ), không thành Tất cả
  expect(span).toBeLessThan(90 * 86400000 + 3600000);
  // Tất cả: cửa sổ mở (range=all, không có from / to).
  await nav(page, 'Monitoring');
  await choose(page, 'Khoảng thời gian', 'Tất cả');
  await page.locator('#monitor-panel button.kpi', { hasText: 'Bị chặn' }).click();
  await expect.poll(() => activity.filter(u => u.searchParams.get('range') === 'all').length).toBeGreaterThan(0);
  const all = activity.filter(u => u.searchParams.get('result') === 'blocked').pop();
  expect(all.searchParams.get('range')).toBe('all');
  expect(all.searchParams.has('from') || all.searchParams.has('to')).toBe(false);
  // Lỗi không có trace trong fixture: danh sách rỗng, nói rõ là hết thời gian lưu.
  await nav(page, 'Monitoring');
  await page.locator('#monitor-panel button.kpi', { hasText: /^Lỗi/ }).click();
  await expect(page.locator('#tab-traces .empty')).toHaveText('Không còn trace chi tiết khớp trong thời gian lưu.');
});

test('Traces chỉ có request đã xử lý (như mitmweb): không có dòng tunnel / HTTP / CONNECT, không có ô Loại', async ({ page }) => {
  await login(page);
  const monitoring = [], activity = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname === '/api/monitoring') monitoring.push(request.url());
    if (url.pathname === '/api/activity') activity.push(url);
  });
  await nav(page, 'Traces');
  const body = page.locator('#tab-traces tbody');
  await expect(body.locator('tr').first()).toBeVisible();
  await expect(page.locator('#tab-traces [role=tab]')).toHaveCount(0);  // không còn tab Request / Traffic
  await expect(page.locator('#tab-traces thead th')).toHaveText(['#', 'Trace ID', 'Đích', 'Kết quả', 'Status', 'Thời lượng', 'Thời điểm']);
  await expect(page.locator('#tab-traces .req-card, #tab-traces svg[role="img"]')).toHaveCount(0);
  expect(monitoring).toEqual([]);
  expect(activity.every(url => !url.searchParams.has('type'))).toBe(true);
  await expect(body).not.toContainText('outside.example');
  await expect(body).not.toContainText('plain.example');
  await expect(body.locator('tr:not([class*="r-row-"])')).toHaveCount(0);  // mọi dòng là trace có kết quả
  await expect(body.locator('tr').first().locator('.c-status')).toHaveText(/^\d{3}$|^—$/);
  await expect(page.getByRole('combobox', { name: 'Loại', exact: true })).toHaveCount(0);
  await expect(page.getByRole('combobox', { name: 'Thời gian', exact: true })).toContainText('24 giờ');
  await choose(page, 'Kết quả', 'Chặn');
  await expect(body.locator('tr')).toHaveCount(1);
  // Kết quả chỉ ghi "Chặn"; chip Status cùng màu với badge Kết quả.
  await expect(body.locator('tr').first().locator('.badge.r-blocked')).toHaveText(/^⛔Chặn$/);
  await expect(body.locator('tr').first().locator('.c-status .chip')).toHaveClass(/\bst-blocked\b/);
  await page.getByRole('button', { name: 'Bỏ lọc', exact: true }).click();
  await expect(page.getByRole('combobox', { name: 'Kết quả', exact: true })).toContainText('Mọi kết quả');
  // Traffic không giải mã vẫn ở Endpoint › Đã gặp, payload chỉ hiện là chữ.
  await page.goto('/#endpoints/seen');
  await expect(page.locator('body')).toContainText('outside.example');
  await expect(page.locator('body')).toContainText('<img src=x onerror=alert(1)>');
  expect(await page.evaluate(() => document.querySelectorAll('img[src="x"]').length)).toBe(0);
});

test('hash Traces: #traces/<id> mở chi tiết (admin), viewer về danh sách không gọi chi tiết, link cũ chuyển hướng', async ({ page }) => {
  await page.goto('/#traces/000000000002');
  await page.getByLabel('Tên đăng nhập').fill('admin');
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(panel(page)).toBeVisible();
  await expect(page).toHaveURL(/#traces\/000000000002$/);
  await page.goto('/#traces/requests');
  await expect(page).toHaveURL(/#traces$/);
  await expect(panel(page)).toHaveCount(0);
  await page.goto('/#traces/traffic');
  await expect(page).toHaveURL(/#endpoints\/seen$/);
  await expect(page.getByRole('tab', { name: 'Đã gặp', exact: true })).toHaveAttribute('aria-selected', 'true');
  await page.goto('/#seen');
  await expect(page).toHaveURL(/#endpoints\/seen$/);
  await page.getByRole('button', { name: 'Đăng xuất', exact: true }).click();

  const requested = [];
  page.on('request', (request) => { if (/\/api\/traces\/[0-9a-f]{12}$/.test(request.url())) requested.push(request.url()); });
  await page.goto('/#traces/000000000002');
  await page.getByLabel('Tên đăng nhập').fill('viewer');
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.locator('#tab-traces tbody tr').first()).toBeVisible();
  await expect(page).toHaveURL(/#traces$/);
  await expect(panel(page)).toHaveCount(0);
  expect(requested).toEqual([]);
});

test('phân trang Traces: mặc định 20 dòng, chọn 5 / 10 / 20 / 50 / 100, Trước / Sau theo cursor, không lặp dòng', async ({ page }) => {
  await login(page);
  const activity = [];
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.pathname === '/api/activity') activity.push(url);
  });
  await nav(page, 'Traces');
  const traces = page.locator('#tab-traces');
  const rows = traces.locator('tbody tr');
  const pager = traces.getByRole('navigation', { name: 'Phân trang Traces', exact: true });
  await expect(traces.getByLabel('Tự tải 5 giây')).toHaveCount(0);  // không còn tự tải
  await expect(rows).toHaveCount(20);
  await expect(pager.getByRole('status')).toHaveText('1–20 / 54 · Trang 1 / 3');  // 4 trace + 50 trace qua nguyên văn
  expect(activity.at(-1).searchParams.get('limit')).toBe('20');
  const select = pager.getByRole('combobox', { name: 'Số dòng mỗi trang', exact: true });
  await select.click();
  await expect(page.getByRole('option')).toHaveText(['5', '10', '20', '50', '100']);
  await page.keyboard.press('Escape');
  await expect(pager.getByRole('button', { name: 'Trước', exact: true })).toBeDisabled();
  const sizeBefore = await pager.getByRole('button', { name: 'Sau', exact: true }).boundingBox();
  const seen = await rows.evaluateAll(nodes => nodes.map(node => node.dataset.rowkey));
  await expect(rows.first().locator('.c-no')).toHaveText('1');
  for (const next of [2, 3]) {
    await pager.getByRole('button', { name: 'Sau', exact: true }).click();
    await expect(pager.getByRole('status')).toContainText(`Trang ${next} / 3`);
    await expect(rows.first().locator('.c-no')).toHaveText(String((next - 1) * 20 + 1));  // số thứ tự nối tiếp qua trang
    if (next < 3) seen.push(...await rows.evaluateAll(nodes => nodes.map(node => node.dataset.rowkey)));
  }
  await expect(rows).toHaveCount(14);
  await expect(pager.getByRole('status')).toHaveText('41–54 / 54 · Trang 3 / 3');
  await expect(pager.getByRole('button', { name: 'Sau', exact: true })).toBeDisabled();
  expect(await pager.getByRole('button', { name: 'Sau', exact: true }).boundingBox()).toEqual(sizeBefore);  // nút giữ kích thước
  seen.push(...await rows.evaluateAll(nodes => nodes.map(node => node.dataset.rowkey)));
  expect(new Set(seen).size).toBe(54);
  await pager.getByRole('button', { name: 'Trước', exact: true }).click();
  await expect(pager.getByRole('status')).toHaveText('21–40 / 54 · Trang 2 / 3');
  await pager.getByRole('button', { name: 'Trang đầu', exact: true }).click();
  await expect(pager.getByRole('status')).toHaveText('1–20 / 54 · Trang 1 / 3');
  await select.click();
  await page.getByRole('option', { name: '100', exact: true }).click();
  await expect(rows).toHaveCount(54);
  await expect(pager.getByRole('status')).toHaveText('1–54 / 54 · Trang 1 / 1');
  await select.click();
  await page.getByRole('option', { name: '5', exact: true }).click();
  await expect(rows).toHaveCount(5);
  await expect(pager.getByRole('status')).toHaveText('1–5 / 54 · Trang 1 / 11');
  // Cột Kết quả không còn kèm status (có cột Status riêng); thời lượng là chip; không còn Token / Input.
  const filtered = traces.locator('tbody tr.r-row-filtered').first();
  await expect(filtered.locator('td').nth(3).locator('.badge')).toHaveText(/^\S*\s*Đã lọc$/);
  await expect(filtered.locator('.c-status')).toHaveText('200');
  await expect(filtered.locator('.c-dur .dur-chip')).toHaveText(/\d+\s*(ms|s)/);
  await expect(traces.locator('thead th', { hasText: /^(Token|Input)$/ })).toHaveCount(0);
});

test('mobile và giảm chuyển động giữ nút trong khung', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await login(page);
  await expect(page.getByRole('button', { name: 'Thêm endpoint', exact: true })).toHaveCSS('width', '160px');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await action(page, 'Thao tác sub-endpoint 1', 'Sửa sub-endpoint 1');
  const editor = page.getByRole('dialog');
  await expect(editor.getByRole('textbox', { name: 'Path', exact: true })).toHaveValue('/v1/messages');
  expect(await editor.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true);
  await editor.getByRole('button', { name: 'Áp dụng', exact: true }).scrollIntoViewIfNeeded();
  await expect(editor.getByRole('button', { name: 'Áp dụng', exact: true })).toBeInViewport();
  await page.screenshot({ path: testInfo.outputPath('endpoint-editor-mobile.png'), animations: 'disabled' });
  await editor.getByRole('button', { name: 'Huỷ', exact: true }).click();
  await nav(page, 'Traces');
  await expect(page.getByRole('navigation', { name: 'Điều hướng chính' })).toHaveCount(0);
  await expect(page.locator('#tab-traces tbody tr').first()).toBeInViewport();
  await page.screenshot({ path: testInfo.outputPath('material-mobile.png'), animations: 'disabled', fullPage: true });
  await page.locator('#tab-traces tbody tr').first().click();
  const drawer = page.getByRole('dialog');
  await expect(drawer).toHaveCSS('width', '390px');
  await expect(drawer).toHaveCSS('transition-duration', '0s');
  await drawer.getByRole('button', { name: 'Đóng', exact: true }).click();
  await expect(drawer).toHaveCount(0);
});

test('chi tiết trace, bộ lọc nhanh và nhãn nút dài giữ kích thước', async ({ page }) => {
  await login(page);
  await nav(page, 'Traces');
  const rows = page.locator('#tab-traces tbody tr');
  await expect(rows.first()).toBeVisible();
  let delayed;
  await page.route('**/api/activity?*', async (route) => {
    if (new URL(route.request().url()).searchParams.get('result') === 'blocked') {
      const response = await route.fetch();
      delayed = new Promise((resolve) => setTimeout(resolve, 400)).then(() => route.fulfill({ response }));
      await delayed;
    } else await route.continue();
  });
  await choose(page, 'Kết quả', 'Chặn');
  await expect.poll(() => !!delayed).toBe(true);
  await choose(page, 'Kết quả', 'Đã lọc');  // trả về muộn không được ghi đè kết quả mới
  await delayed;
  await expect(rows).toHaveCount(2);  // trace 1 và 3 được che rồi gửi
  await expect(rows.first()).toHaveClass(/r-row-filtered/);
  await rows.first().click();
  const detail = panel(page);
  await expect(detail).toBeVisible();
  const next = detail.getByRole('button', { name: 'Sau', exact: true });
  const before = await next.boundingBox();
  await next.hover();
  expect((await next.boundingBox()).width).toBe(before.width);
  await detail.getByRole('button', { name: 'Đóng', exact: true }).click();
  await expect(detail).toHaveCount(0);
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
  await expect(traces.getByRole('combobox')).toHaveCount(4);  // Thời gian, Kết quả, Sắp xếp, Số dòng mỗi trang; trường khác là chip
  await expect(traces.getByRole('button', { name: 'Thêm bộ lọc', exact: true })).toBeVisible();
  // Các trường Monitoring mở sang luôn có sẵn, chưa cần bấm từ Monitoring.
  const fields = traces.getByRole('group', { name: 'Lọc theo trường' });
  for (const name of ['Ứng dụng', 'Model', 'Endpoint', 'Service', 'Nhãn', 'Chặn bởi']) {
    await expect(fields.getByRole('button', { name: `${name}: Tất cả`, exact: true })).toBeVisible();
  }
  await expect(traces.getByLabel('Tìm kiếm', { exact: true })).toBeVisible();
  await expect(traces.getByRole('combobox', { name: 'Thời gian', exact: true })).toBeVisible();
  await expect(traces.getByRole('combobox', { name: 'Kết quả', exact: true })).toBeVisible();
  await nav(page, 'Monitoring');
  const monitoring = page.locator('#tab-monitoring');
  await expect(monitoring.getByRole('combobox')).toHaveCount(1);
  await monitoring.locator('button.kpi', { hasText: 'Đã che rồi gửi' }).click();  // KPI kết quả: mở Traces kèm bộ lọc
  await expect(traces.getByRole('combobox', { name: 'Kết quả', exact: true })).toContainText('Đã lọc');
  await traces.getByRole('button', { name: 'Bỏ lọc', exact: true }).click();
  await expect(traces.getByRole('combobox', { name: 'Kết quả', exact: true })).toContainText('Mọi kết quả');
  await expect(traces.locator('.active-filter')).toHaveCount(0);
  await expect(fields.locator('.field-filter')).toHaveCount(6);
});

test('dashboard Material có sidebar và menu chọn bằng bàn phím', async ({ page }, testInfo) => {
  await login(page);
  const sidebar = page.getByRole('navigation', { name: 'Điều hướng chính' });
  await expect(sidebar).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  expect(await page.evaluate(() => document.fonts.check('14px \"Roboto Variable\"'))).toBe(true);
  await expect(sidebar.getByRole('button', { name: 'Endpoint', exact: true })).toHaveAttribute('aria-current', 'page');
  await expect(sidebar.locator('a[href]')).toHaveCount(0);
  await expect(page.locator('.topbar')).toHaveCSS('backdrop-filter', 'none');
  await expect(page.getByRole('button', { name: 'Thêm endpoint', exact: true })).toHaveCSS('background-image', 'none');
  await sidebar.getByRole('button', { name: 'Traces', exact: true }).click();
  const result = page.getByRole('combobox', { name: 'Kết quả', exact: true });
  await expect(page.locator('#tab-traces select')).toHaveCount(0);
  await result.focus();
  await page.keyboard.press('ArrowDown');
  await expect(page.getByRole('listbox')).toBeVisible();
  await page.getByRole('option', { name: 'Chặn', exact: true }).click();
  await expect(result).toContainText('Chặn');
  await expect(result).toBeFocused();
  await page.screenshot({ path: testInfo.outputPath('material-traces.png'), animations: 'disabled', fullPage: true });
});

test('đăng nhập dùng bố cục Material trên desktop và mobile', async ({ page }, testInfo) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Đăng nhập tài khoản' })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('material-login.png'), animations: 'disabled', fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await expect(page.getByRole('button', { name: 'Đăng nhập', exact: true })).toBeVisible();
});

test('card Parser: thêm, sửa, gán cho sub-endpoint, không xoá được parser đang dùng', async ({ page }, testInfo) => {
  const posts = await fakeWrites(page, '**/api/endpoints');
  await login(page);
  const parsers = page.getByRole('table', { name: 'Parser', exact: true });
  const dialog = page.getByRole('dialog');
  await expect(parsers.locator('th')).toHaveText(['STT', 'ID', 'Tên', 'Prompt', 'Bỏ qua', 'Dùng ở', 'Thao tác']);
  await expect(parsers.locator('tbody tr')).toHaveCount(3);
  const claude = parsers.getByRole('row').filter({ hasText: 'anthropic_messages' });
  await expect(claude).toContainText('messages[role=user].content[type=text|image]');
  await expect(claude).toContainText('POST /v1/messages');  // Dùng ở
  // Parser đang dùng: không xoá, báo các dòng đang dùng.
  await action(page, 'Thao tác parser 3', 'Xoá parser 3');
  await expect(page.getByRole('alert')).toContainText('đang được dùng ở POST /v1/messages');
  expect(posts).toHaveLength(0);
  // Thêm parser mới; ID trùng bị từ chối trước khi gửi.
  await press(page, 'Thêm parser');
  await dialog.getByRole('textbox', { name: 'ID', exact: true }).fill('openai_chat');
  await dialog.getByRole('textbox', { name: 'Prompt', exact: true }).fill('a');
  await expect(dialog).toContainText('Đã có parser openai_chat.');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(dialog).toBeVisible();
  expect(posts).toHaveLength(0);
  await dialog.getByRole('textbox', { name: 'ID', exact: true }).fill('ChatGPT_Web');
  await expect(dialog.getByRole('textbox', { name: 'ID', exact: true })).toHaveValue('chatgpt_web');
  await dialog.getByRole('textbox', { name: 'Tên', exact: true }).fill('ChatGPT web');
  await dialog.getByRole('textbox', { name: 'Bắt buộc có', exact: true }).fill('messages\n');
  await dialog.getByRole('textbox', { name: 'Prompt', exact: true }).fill(' messages[].content.parts[] \n\n');
  await dialog.getByRole('textbox', { name: 'Bỏ qua phần bắt đầu bằng', exact: true }).fill('<ctx>');
  await page.screenshot({ path: testInfo.outputPath('parser-editor.png'), animations: 'disabled' });
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Đã thêm parser chatgpt_web');
  expect(posts[0].endpoints.parsers.at(-1)).toEqual({ id: 'chatgpt_web', name: 'ChatGPT web', requires: ['messages'],
    prompts: ['messages[].content.parts[]'], skip_prefixes: ['<ctx>'] });
  await expect(parsers.locator('tbody tr')).toHaveCount(4);
  // Sửa: ID không đổi được.
  await action(page, 'Thao tác parser 4', 'Sửa parser 4');
  await expect(dialog.getByRole('textbox', { name: 'ID', exact: true })).toBeDisabled();
  await dialog.getByRole('textbox', { name: 'Bỏ qua phần bắt đầu bằng', exact: true }).fill('');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Đã sửa parser chatgpt_web');
  expect(posts[1].endpoints.parsers.at(-1)).not.toHaveProperty('skip_prefixes');
  // Gán thêm parser cho sub-endpoint Che PII: gộp nhiều parser trên một dòng.
  await action(page, 'Thao tác sub-endpoint 1', 'Sửa sub-endpoint 1');
  await dialog.getByRole('combobox', { name: 'Parser', exact: true }).click();
  await page.getByRole('listbox').getByRole('option', { name: /chatgpt_web/ }).click();
  await page.keyboard.press('Escape');
  await expect(dialog.getByRole('combobox', { name: 'Parser', exact: true }).locator('.chip')).toHaveText(['anthropic_messages', 'chatgpt_web']);
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Đã sửa sub-endpoint');
  expect(posts[2].endpoints.endpoints[0].parsers).toEqual(['anthropic_messages', 'chatgpt_web']);
  await expect(page.getByRole('treegrid', { name: 'Endpoint', exact: true }).locator('tbody tr').nth(1).locator('.chip'))
    .toHaveText(['anthropic_messages', 'chatgpt_web']);
  // Đổi sang Cho qua: bỏ parser của dòng.
  await action(page, 'Thao tác sub-endpoint 1', 'Sửa sub-endpoint 1');
  await choose(page, 'Hành động', 'Cho qua');
  await expect(dialog.getByRole('combobox', { name: 'Parser', exact: true })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Đã sửa sub-endpoint');
  expect(posts[3].endpoints.endpoints[0]).not.toHaveProperty('parsers');
  // Không còn dòng nào dùng: xoá được.
  page.once('dialog', d => d.accept());
  await action(page, 'Thao tác parser 3', 'Xoá parser 3');
  await expect(page.getByRole('alert')).toContainText('Đã xoá parser anthropic_messages');
  await page.screenshot({ path: testInfo.outputPath('parsers.png'), fullPage: true, animations: 'disabled' });
});

test('viewer xem card Parser, không sửa được', async ({ page }) => {
  await login(page, 'viewer');
  const parsers = page.getByRole('table', { name: 'Parser', exact: true });
  await expect(parsers.locator('tbody tr')).toHaveCount(3);
  await expect(parsers.locator('th')).toHaveText(['STT', 'ID', 'Tên', 'Prompt', 'Bỏ qua', 'Dùng ở']);
  await expect(page.getByRole('button', { name: 'Thêm parser', exact: true })).toHaveCount(0);
});
