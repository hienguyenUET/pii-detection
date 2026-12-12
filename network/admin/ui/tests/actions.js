export async function action(page, trigger, item) {
  await page.getByRole('button', { name: trigger, exact: true }).click();
  await page.getByRole('menuitem', { name: item, exact: true }).click();
}

// Action đứng một mình hiện thẳng thành nút, không qua menu.
export async function press(page, name) {
  await page.getByRole('button', { name, exact: true }).click();
}

// Ghi bảng endpoint / rule chỉ giả trên trình duyệt: mỗi thao tác sửa gửi ngay, mà server test dùng chung giữa các test
// chạy song song. Trả danh sách body đã gửi; GET vẫn đi tiếp (route trước đó hoặc server).
export async function fakeWrites(page, path, delay = 0) {
  const posts = [];
  let revision = 100;
  await page.route(path, async (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    posts.push(route.request().postDataJSON());
    if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
    return route.fulfill({ json: { revision: ++revision } });
  });
  return posts;
}
