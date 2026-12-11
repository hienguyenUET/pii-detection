export async function action(page, trigger, item) {
  await page.getByRole('button', { name: trigger, exact: true }).click();
  await page.getByRole('menuitem', { name: item, exact: true }).click();
}

// Action đứng một mình hiện thẳng thành nút, không qua menu.
export async function press(page, name) {
  await page.getByRole('button', { name, exact: true }).click();
}
