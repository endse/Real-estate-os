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

// Set to keep the follow-up screenshots somewhere else.
const SHOTS = process.env.SHOTS_DIR || "e2e/screenshots";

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

  test(`follow-up form, dialog and AI rows at ${width}px`, async ({ page, mock }) => {
    mock.followups[0] = {
      ...mock.followups[0],
      handler: "ai",
      overdue: false,
      reason: "The home they booked is no longer available. Offer similar ones.",
      due_at: "2026-12-28T17:00:00+05:30",
      ai_call: { callback_id: id(8, 1), status: "queued", reason: null, next_attempt_at: "2026-12-28T18:10:00+05:30", attempts: 1, call_id: id(5, 1) },
    };
    mock.followups.push({ ...mock.followups[1], id: id(7, 3), lead_id: id(2, 1), kind: "callback", reason: "Explain the payment plan." });
    mock.callbacks = [callback({ enquired_at: null, followup_id: id(7, 1), purpose: mock.followups[0].reason })];
    await page.setViewportSize({ width, height: width === 375 ? 760 : 900 });
    const shot = (name: string) => `${SHOTS}/${name}-${width}.png`;
    const wide = () =>
      page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    for (const [name, path, ready] of [
      ["dashboard", "/", "Recent calls"],
      ["lead", `/leads/${id(2, 1)}`, "Matching properties"],
    ]) {
      await page.goto(path);
      await expect(page.getByRole("region", { name: ready })).toBeVisible();
      await page.waitForLoadState("networkidle");
      expect(await wide(), path).toBeLessThanOrEqual(0);
      await page.screenshot({ path: shot(name), fullPage: true });
    }
    await page.getByText("Add a follow-up").click();
    const form = page.locator("details");
    await form.getByRole("radio", { name: "The AI agent" }).check();
    expect(await wide()).toBeLessThanOrEqual(0);
    await form.screenshot({ path: shot("form") });
    await page.getByRole("button", { name: /^Let the AI call/ }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("checkbox")).not.toBeChecked();
    // Every control has a name, and the dialog is named by its heading.
    await expect(dialog).toHaveAccessibleName("Let the AI call");
    for (const control of await dialog.locator("input, textarea, button").all()) {
      await expect(control).toHaveAccessibleName(/\S/);
    }
    expect(await dialog.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0);
    await page.screenshot({ path: shot("dialog") });
  });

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
