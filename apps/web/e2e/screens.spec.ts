import { callback, FORM_KEY, id } from "./fixtures";
import { expect, test } from "./mock";

const SCREENS = [
  ["login", "/login", "Sign in"],
  ["dashboard", "/", "Monday, 28 December"],
  ["leads", "/leads", "Leads"],
  ["lead", `/leads/${id(2, 1)}`, "Anita Verma"],
  ["calls", "/calls", "Calls"],
  ["call", `/calls/${id(5, 1)}`, "Call with Anita Verma"],
  ["call-warning", `/calls/${id(5, 2)}`, "Call with प्रिया सिंह"],
  ["properties", "/properties", "Properties"],
  ["visits", "/visits", "Visits"],
  ["enquire", `/enquire/${FORM_KEY}`, "Aravalli Homes"],
  ["settings", "/settings", "Settings"],
] as const;

for (const width of [1440, 375]) {
  for (const [name, path, heading] of SCREENS) {
    test(`${name} at ${width}px has no horizontal scroll`, async ({ page, mock }) => {
      mock.callbacks = [callback()];
      await page.setViewportSize({ width, height: width === 375 ? 760 : 900 });
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
      await page.waitForLoadState("networkidle");
      await expect(page.getByRole("status").filter({ hasText: /^Loading/ })).toHaveCount(0);
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
      );
      expect(overflow).toBeLessThanOrEqual(0);
      await page.screenshot({ path: `e2e/screenshots/${name}-${width}.png`, fullPage: true });
    });
  }

  test(`booking dialog at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: width === 375 ? 760 : 900 });
    await page.goto(`/leads/${id(2, 1)}`);
    await page.getByRole("button", { name: "Book visit", exact: true }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", { name: /28 Dec, 3:00/ }).click();
    const overflow = await dialog.evaluate((node) => node.scrollWidth - node.clientWidth);
    expect(overflow).toBeLessThanOrEqual(0);
    await page.screenshot({ path: `e2e/screenshots/booking-${width}.png` });
  });
}
