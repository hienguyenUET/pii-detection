import { test, expect } from '@playwright/test';

// Bộ lọc, sắp xếp, tìm nội dung và so sánh với request trước (docs/design/2026-12-12-trace-filters-capture.md).
test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => { window.cspViolations = []; document.addEventListener('securitypolicyviolation', (e) => window.cspViolations.push(e.violatedDirective)); });
});
test.afterEach(async ({ page }) => {
  expect(await page.evaluate(() => window.cspViolations)).toEqual([]);
});

async function openTraces(page, role = 'admin') {
  await page.goto('/');
  await page.getByLabel('Tên đăng nhập').fill(role);
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Endpoint', exact: true, level: 2 })).toBeVisible();
  if (page.viewportSize().width < 900) await page.getByRole('button', { name: 'Mở điều hướng', exact: true }).click();
  await page.getByRole('navigation', { name: 'Điều hướng chính' }).getByRole('button', { name: 'Traces', exact: true }).click();
  const traces = page.locator('#tab-traces');
  await expect(traces.locator('tbody tr').first()).toBeVisible();
  return traces;
}
const panel = (page) => page.getByRole('dialog', { name: 'Chi tiết trace', exact: true });

test('trường Model có sẵn: chọn từ gợi ý có số lượng, chip sửa / bỏ được, giữ kích thước', async ({ page }) => {
  const traces = await openTraces(page);
  const button = traces.getByRole('button', { name: 'Thêm bộ lọc', exact: true });
  const size = await button.boundingBox();
  const empty = traces.getByRole('button', { name: 'Model: Tất cả', exact: true });
  const chipSize = await empty.boundingBox();
  await button.click();
  await expect(page.getByRole('menuitem', { name: 'Host' })).toBeVisible();
  await expect(page.getByRole('menuitem', { name: 'Model' })).toHaveCount(0);  // trường ghim không lặp trong menu
  await page.keyboard.press('Escape');
  await empty.click();
  const input = page.getByRole('combobox', { name: 'Model', exact: true });
  await input.click();
  const option = page.getByRole('option', { name: /claude-x/ });
  await expect(option).toContainText(/\d/);  // số dòng của gợi ý
  await option.click();
  await page.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  const chip = traces.locator('.active-filter', { hasText: 'Model: claude-x' });
  await expect(chip).toBeVisible();
  expect(await button.boundingBox()).toEqual(size);  // nút giữ kích thước
  const filled = await chip.boundingBox();
  expect([filled.width, filled.height]).toEqual([chipSize.width, chipSize.height]);  // chip giữ kích thước
  await chip.click();  // bấm chip: mở lại ô sửa với giá trị hiện có
  await expect(page.getByRole('button', { name: 'claude-x' })).toBeVisible();
  await page.keyboard.press('Escape');
  await chip.locator('.MuiChip-deleteIcon').click();
  await expect(traces.locator('.active-filter')).toHaveCount(0);
  await expect(empty).toBeVisible();
});

test('bộ lọc Host: gợi ý chỉ từ trace, host chỉ đi tunnel không ra dòng nào; giá trị lạ chỉ hiện là chữ', async ({ page }) => {
  const traces = await openTraces(page);
  await traces.getByRole('button', { name: 'Thêm bộ lọc', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Host' }).click();
  const input = page.getByRole('combobox', { name: 'Host', exact: true });
  await input.click();
  await expect(page.getByRole('option', { name: /api\.anthropic\.com/ })).toBeVisible();
  await expect(page.getByRole('option', { name: /outside\.example/ })).toHaveCount(0);  // chỉ có ở Đã gặp
  await input.fill('outside.example');
  await input.press('Enter');
  await page.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(traces.locator('.active-filter', { hasText: 'Host: outside.example' })).toBeVisible();
  await expect(traces.locator('tbody tr')).toHaveCount(0);
  await expect(traces.locator('.empty')).toContainText('Endpoint › Đã gặp');
  await traces.getByRole('button', { name: 'Bỏ lọc', exact: true }).click();
  await traces.getByRole('button', { name: 'Thêm bộ lọc', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Host' }).click();
  const again = page.getByRole('combobox', { name: 'Host', exact: true });
  await again.fill('<img src=x onerror=alert(1)>');
  await again.press('Enter');
  await page.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(traces.locator('.active-filter', { hasText: '<img src=x onerror=alert(1)>' })).toBeVisible();
  expect(await page.evaluate(() => document.querySelectorAll('img[src="x"]').length)).toBe(0);
});

test('sắp xếp Chậm nhất; tìm cả nội dung chỉ admin có', async ({ page }) => {
  const traces = await openTraces(page);
  await traces.getByRole('combobox', { name: 'Sắp xếp', exact: true }).click();
  await page.getByRole('option', { name: 'Chậm nhất', exact: true }).click();
  await expect(traces.locator('tbody tr').first()).toBeVisible();
  await traces.getByRole('button', { name: 'Bỏ lọc', exact: true }).click();
  await traces.getByLabel('Tìm kiếm', { exact: true }).fill('onerror');
  await traces.getByLabel('Tìm cả nội dung').check();
  await expect(traces.locator('tbody tr.r-row-filtered').first()).toBeVisible();
  await page.getByRole('button', { name: 'Đăng xuất' }).click().catch(() => {});
});

test('viewer không có ô Tìm cả nội dung', async ({ page }) => {
  const traces = await openTraces(page, 'viewer');
  await expect(traces.getByLabel('Tìm cả nội dung')).toHaveCount(0);
  await expect(traces.getByRole('button', { name: 'Thêm bộ lọc', exact: true })).toBeVisible();
});

test('so sánh với request trước: chỉ khi có request trước, chữ được escape', async ({ page }) => {
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  const traces = await openTraces(page);
  await traces.locator('tbody tr.r-row-filtered').first().click();  // trace đầu tiên được ghi: không có request trước
  await expect(panel(page).getByRole('tab', { name: 'Tóm tắt' })).toBeVisible();
  await expect(panel(page).getByRole('tab', { name: 'So sánh', exact: true })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await traces.locator('tbody tr.r-row-filtered').nth(1).click();
  await panel(page).getByRole('tab', { name: 'So sánh', exact: true }).click();
  await expect(panel(page).getByText('So với request trước')).toBeVisible();
  await expect(panel(page).getByRole('region', { name: 'System prompt' })).toContainText('<script>alert(1)</script>');
  expect(await page.evaluate(() => document.querySelectorAll('.compare-view script').length)).toBe(0);
  await panel(page).getByRole('button', { name: 'Thao tác với trace' }).click();
  await expect(page.getByRole('menuitem', { name: 'Sao chép lệnh cURL' })).toBeVisible();
  await expect(page.getByRole('menuitem', { name: 'Sao chép request JSON' })).toBeVisible();
  expect(errors).toEqual([]);
});

test('các ô tìm kiếm của Traces cùng một kiểu: ô tìm chính, ô nhập của Bộ lọc, Tìm bước xử lý', async ({ page }) => {
  const traces = await openTraces(page);
  const look = (locator) => locator.evaluate((input) => {
    const root = input.closest('.MuiInputBase-root');
    const style = getComputedStyle(root);
    return { height: root.offsetHeight, font: getComputedStyle(input).fontSize, background: style.backgroundColor,
      placeholder: getComputedStyle(input, '::placeholder').color, icon: !!root.querySelector('.search-icon svg') };
  });
  const base = await look(traces.getByLabel('Tìm kiếm', { exact: true }));
  expect(base).toEqual({ height: 36, font: '13px', background: 'rgb(255, 255, 255)', placeholder: base.placeholder, icon: true });
  // Autocomplete (trường ghim), kể cả khi đã có chip giá trị
  await traces.getByRole('button', { name: 'Ứng dụng: Tất cả', exact: true }).click();
  const app = page.getByRole('combobox', { name: 'Ứng dụng', exact: true });
  expect(await look(app)).toEqual(base);
  await app.fill('claude-code');
  await page.keyboard.press('Enter');
  expect(await look(app)).toEqual(base);
  await page.keyboard.press('Escape');
  // trường chữ (Thêm bộ lọc)
  await traces.getByRole('button', { name: 'Thêm bộ lọc', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Hội thoại' }).click();
  expect(await look(page.getByRole('searchbox', { name: 'Hội thoại', exact: true }))).toEqual(base);
  await page.keyboard.press('Escape');
  // trường số: cùng khung, không icon tìm, đơn vị ở cuối
  await traces.getByRole('button', { name: 'Thêm bộ lọc', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Thời gian xử lý ≥' }).click();
  const number = page.getByRole('spinbutton', { name: 'Thời gian xử lý ≥', exact: true });
  expect(await look(number)).toEqual({ ...base, icon: false });
  await expect(page.locator('.filter-popover .MuiInputAdornment-positionEnd')).toHaveText('ms');
  await page.keyboard.press('Escape');
  // Tìm bước xử lý trong panel chi tiết
  await traces.locator('tbody tr').first().click();
  expect(await look(panel(page).getByRole('searchbox', { name: 'Lọc span theo tên', exact: true }))).toEqual(base);
});
