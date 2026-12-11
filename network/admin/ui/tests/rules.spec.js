import { test, expect } from '@playwright/test';
import { action, press } from './actions.js';

async function login(page, role = 'admin') {
  await page.goto('/#rules');
  await page.getByLabel('Tên đăng nhập').fill(role);
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Rule Configuration', exact: true })).toBeVisible();
}

test('sửa keyword riêng, regex dùng chung, rule tên và lưu một version', async ({ page }, testInfo) => {
  const errors = [], violations = [], posts = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    window.ruleCsp = [];
    document.addEventListener('securitypolicyviolation', e => window.ruleCsp.push(e.violatedDirective));
  });
  let saved;
  await page.route('**/api/rules', async route => {
    if (route.request().method() === 'GET') {
      if (!saved) saved = await (await route.fetch()).json();
      return route.fulfill({ json: saved });
    }
    const data = route.request().postDataJSON();
    posts.push(data);
    saved = { ...saved, rules: data.rules, detection: data.detection, version: saved.version + 1 };
    return route.fulfill({ json: { version: saved.version, created: true, activated: data.activate } });
  });
  await login(page);
  await press(page, 'Thêm keyword');
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByLabel('Tên rule')).toHaveCount(0);
  await expect(dialog.getByLabel('Nhãn')).toHaveCount(0);
  await expect(dialog.getByRole('checkbox', { name: 'Bật rule' })).toHaveCount(0);
  await dialog.getByLabel('Keyword (mỗi dòng một giá trị)').fill('Dự án Sao Mai\nProject Dawn\n');
  await expect(dialog.getByRole('combobox', { name: 'Hành động', exact: true })).toHaveText('Mask');
  await dialog.getByLabel('Mask value').fill('project_name');
  await dialog.getByRole('combobox', { name: 'Áp dụng', exact: true }).click();
  const scope = page.getByRole('listbox');
  await scope.getByRole('option', { name: 'NER', exact: true }).click();
  await expect(scope.getByRole('option', { name: 'Tất cả', exact: true }).getByRole('checkbox')).not.toBeChecked();
  await scope.getByRole('option', { name: 'Tất cả', exact: true }).click();
  await expect(scope.getByRole('option', { name: 'NER', exact: true }).getByRole('checkbox')).toBeChecked();
  await scope.getByRole('option', { name: 'NER', exact: true }).click();
  await scope.getByRole('option', { name: 'OCR', exact: true }).click();
  await scope.getByRole('option', { name: 'OCR', exact: true }).click();
  await page.screenshot({ path: testInfo.outputPath('rules-scope.png'), animations: 'disabled' });
  await page.keyboard.press('Escape');
  await expect(dialog.getByRole('combobox', { name: 'Áp dụng', exact: true })).toHaveText('OCR, VLM');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  const keywords = page.getByRole('table', { name: 'Rule Keyword', exact: true });
  await expect(keywords.getByRole('row').filter({ hasText: 'Project Dawn' })).toContainText('OCR, VLM');
  // Block / cho qua: không có ô mask value, bảng hiện "—"
  await press(page, 'Thêm keyword');
  await dialog.getByLabel('Keyword (mỗi dòng một giá trị)').fill('Mật danh Bắc Đẩu');
  await dialog.getByRole('combobox', { name: 'Hành động', exact: true }).click();
  await page.getByRole('listbox').getByRole('option', { name: 'Block', exact: true }).click();
  await expect(dialog.getByLabel('Mask value')).toHaveCount(0);
  await expect(dialog).toContainText('chặn cả request');
  await page.screenshot({ path: testInfo.outputPath('rules-keyword-block.png'), animations: 'disabled' });
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  const blockRow = keywords.getByRole('row').filter({ hasText: 'Mật danh Bắc Đẩu' });
  await expect(blockRow).toContainText('Block');
  await expect(blockRow).not.toContainText('_n]');
  await press(page, 'Thêm regex');
  await dialog.getByLabel('Tên rule').fill('employee_test');
  await dialog.getByLabel('Nhãn').fill('EMPLOYEE_ID');
  await dialog.getByLabel('Regex Python').fill('NV-\\d{4}');
  await dialog.getByRole('checkbox', { name: 'Không phân biệt hoa thường', exact: true }).check();
  await expect(dialog.getByRole('checkbox', { name: 'Bật rule' })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await press(page, 'Sửa rule tên');
  await dialog.getByLabel('honorifics', { exact: true }).fill('anh\nchị\nprofessor\n');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await page.getByLabel('Ngưỡng NER', { exact: true }).fill('0.75');
  await page.getByRole('navigation', { name: 'Điều hướng chính' }).getByRole('button', { name: 'Endpoint config', exact: true }).click();
  await action(page, 'Thao tác host 1', 'Sửa host 1');
  await dialog.getByLabel('Ghi chú', { exact: true }).fill('Giữ bản nháp endpoint');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await page.getByRole('navigation', { name: 'Điều hướng chính' }).getByRole('button', { name: 'Rule Configuration', exact: true }).click();
  await expect(keywords).toContainText('Project Dawn');
  await expect(keywords.getByRole('row').filter({ hasText: 'Project Dawn' })).toContainText('[PROJECT_NAME_n]');
  await expect(page.getByText('Rule chưa lưu', { exact: true })).toBeVisible();
  await action(page, 'Thao tác bản nháp rule', 'Lưu và kích hoạt rule');
  await expect(page.getByRole('alert')).toContainText('đã kích hoạt');
  expect(posts).toHaveLength(1);
  const data = posts[0];
  expect(data.activate).toBe(true);
  expect(data.rules.dictionary.terms.at(-2)).toMatchObject({ applies_to: ['ocr', 'vlm'], values: ['Dự án Sao Mai', 'Project Dawn'], label: 'PROJECT_NAME', action: 'mask', enabled: true });
  expect(data.rules.dictionary.terms.at(-2).rule).toMatch(/^keyword_\d+$/);
  expect(data.rules.dictionary.terms.at(-1)).toMatchObject({ values: ['Mật danh Bắc Đẩu'], label: 'KEYWORD', action: 'block' });
  expect(data.rules.dictionary.terms.at(-1).rule).not.toBe(data.rules.dictionary.terms.at(-2).rule);
  expect(data.rules.regex.patterns.at(-1)).toMatchObject({ pattern: 'NV-\\d{4}', ignore_case: true });
  expect(data.rules.names.honorifics.words).toEqual(['anh', 'chị', 'professor']);
  expect(data.detection.ner_min_score).toBe(0.75);
  await expect(page.getByText('Rule chưa lưu', { exact: true })).toHaveCount(0);
  await page.getByRole('navigation', { name: 'Điều hướng chính' }).getByRole('button', { name: 'Endpoint config', exact: true }).click();
  await expect(page.getByRole('table', { name: 'Host được kiểm tra HTTPS' })).toContainText('Giữ bản nháp endpoint');
  await expect(page.locator('#dirty')).toBeVisible();
  await action(page, 'Thao tác bản nháp endpoint', 'Huỷ thay đổi');
  await page.getByRole('navigation', { name: 'Điều hướng chính' }).getByRole('button', { name: 'Rule Configuration', exact: true }).click();
  await page.screenshot({ path: testInfo.outputPath('rules-desktop.png'), fullPage: true, animations: 'disabled' });
  await page.setViewportSize({ width: 390, height: 844 });
  await action(page, 'Thao tác Keyword 1', 'Sửa Keyword 1');
  await expect(dialog.getByRole('combobox', { name: 'Áp dụng', exact: true })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('rules-mobile-editor.png'), animations: 'disabled' });
  violations.push(...await page.evaluate(() => window.ruleCsp));
  expect(errors).toEqual([]);
  expect(violations).toEqual([]);
});

test('lỗi lưu giữ bản nháp và huỷ không gửi dữ liệu', async ({ page }) => {
  await page.route('**/api/rules', async route => {
    if (route.request().method() === 'POST') return route.fulfill({ status: 409, json: { error: 'Version đã đổi, tải lại.' } });
    return route.continue();
  });
  await login(page);
  await action(page, 'Thao tác Regex 1', 'Sửa Regex 1');
  await page.getByRole('dialog').getByLabel('Ghi chú rule', { exact: true }).fill('Bản nháp phải được giữ');
  await page.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await action(page, 'Thao tác bản nháp rule', 'Lưu version rule');
  await expect(page.getByRole('alert')).toContainText('Version đã đổi');
  await expect(page.getByText('Rule chưa lưu', { exact: true })).toBeVisible();
  await expect(page.getByRole('table', { name: 'Rule Regex', exact: true })).toContainText('Bản nháp phải được giữ');
  await action(page, 'Thao tác bản nháp rule', 'Huỷ sửa rule');
  await expect(page.getByText('Rule chưa lưu', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('table', { name: 'Rule Regex', exact: true })).not.toContainText('Bản nháp phải được giữ');
});

test('dropdown rule giữ bật tắt, không có đưa lên/xuống và xác nhận xoá', async ({ page }) => {
  await login(page);
  const rows = page.getByRole('table', { name: 'Rule Regex', exact: true }).locator('tbody tr');
  const first = await rows.first().locator('td code').first().textContent();
  const count = await rows.count();
  await expect(rows.first().getByRole('button')).toHaveCount(1);
  const chip = rows.first().locator('td:nth-child(4) .badge');
  await expect(chip).toHaveText('Bật');
  await expect(chip).toHaveClass(/\bon\b/);
  const width = (await chip.boundingBox()).width;
  await action(page, 'Thao tác Regex 1', 'Bật tắt Regex 1');
  await expect(chip).toHaveText('Tắt');
  await expect(chip).toHaveClass(/\boff\b/);
  await expect(rows.first().locator('td').first()).toHaveCSS('opacity', '1');
  expect((await chip.boundingBox()).width).toBe(width);
  await action(page, 'Thao tác Regex 1', 'Bật tắt Regex 1');
  await expect(chip).toHaveClass(/\bon\b/);
  await page.getByRole('button', { name: 'Thao tác Regex 1', exact: true }).click();
  await expect(page.getByRole('menuitem', { name: /Đưa/ })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(rows.first()).toContainText(first);
  await expect(chip).toHaveClass(/\bon\b/);
  page.once('dialog', dialog => dialog.dismiss());
  await action(page, 'Thao tác Regex 2', 'Xoá Regex 2');
  await expect(rows).toHaveCount(count);
  page.once('dialog', dialog => dialog.accept());
  await action(page, 'Thao tác Regex 2', 'Xoá Regex 2');
  await expect(rows).toHaveCount(count - 1);
  await expect(page.getByText('Rule chưa lưu', { exact: true })).toBeVisible();
});

test('viewer không tải keyword và đăng xuất xoá bản nháp', async ({ page }) => {
  await login(page);
  await action(page, 'Thao tác Regex 1', 'Sửa Regex 1');
  await page.getByRole('dialog').getByLabel('Ghi chú rule', { exact: true }).fill('Nội bộ');
  await page.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await page.getByRole('button', { name: 'Đăng xuất', exact: true }).click();
  const reads = [];
  page.on('request', request => { if (request.url().endsWith('/api/rules')) reads.push(request); });
  await login(page, 'viewer');
  await expect(page.getByText('Chỉ quản trị viên được xem và sửa rule vì keyword có thể chứa dữ liệu nội bộ.')).toBeVisible();
  await expect(page.getByRole('table', { name: 'Rule Regex', exact: true })).toHaveCount(0);
  expect(reads).toEqual([]);
});
