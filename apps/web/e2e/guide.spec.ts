import type { Locator, Page } from "@playwright/test";
import type { CallDetail } from "../src/lib/types";
import { calls, id, sampleCall } from "./fixtures";
import { expect, type MockApi, test } from "./mock";

const PHONE = { width: 375, height: 812 };
const OFF = "Phone calls are switched off on this system.";
const NO_RECORDING = "Sample conversation, written for this demo. There is no recording.";

/** The bar at the top; a page heading is a header element too. */
const appHeader = (page: Page) => page.locator("header").first();
const account = (page: Page) => page.getByRole("button", { name: /^Account:/ });
const step = (page: Page, title: string) =>
  page.getByRole("listitem").filter({ has: page.getByRole("heading", { name: title }) });
const talk = (page: Page) => step(page, "Talk to the agent");
const wrote = (page: Page) => step(page, "See what it wrote down");
const phone = (page: Page) => step(page, "Get a call on your phone");
const back = (page: Page) => step(page, "Ask it to call back");
const team = (page: Page) => step(page, "Look at the team's side");
const actions = (locator: Locator) => locator.getByRole("link").or(locator.getByRole("button"));
const box = async (locator: Locator) => (await locator.boundingBox())!;
const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

/** A demo company as it is handed over: only the sample call. */
function demo(mock: MockApi) {
  mock.demo = true;
  mock.calls = [sampleCall()];
  mock.orgSettings.browser_calls = true;
}

/** A call the reviewer made: newer than the sample, on their own lead. */
const realCall = (over: Partial<CallDetail> = {}): CallDetail => ({
  ...calls()[0],
  id: id(5, 70),
  lead_id: id(2, 4),
  ...over,
});

test.describe("not a demo company", () => {
  test("no link in the header or menu, no dashboard line, and the page is not found", async ({
    page,
    mock,
  }) => {
    await page.goto("/");
    await expect(page.getByRole("region", { name: "Recent calls" })).toBeVisible();
    await expect(page.getByRole("link", { name: /demo guide/i })).toHaveCount(0);
    await expect(page.getByText("Demo company with sample data")).toHaveCount(0);
    await account(page).click();
    await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
    await expect(page.getByRole("link", { name: /demo guide/i })).toHaveCount(0);

    await page.goto("/guide");
    await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Demo guide" })).toHaveCount(0);
    expect(mock.requests("GET", /demo-guide/)).toHaveLength(0);
  });

  test("a demo company whose guide the server does not have: not found", async ({ page, mock }) => {
    demo(mock);
    mock.demoGuideError = { status: 404, code: "not_found", message: "Not found." };
    await page.goto("/guide");
    await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  });
});

test.describe("demo company", () => {
  test.beforeEach(({ mock }) => demo(mock));

  test("the guide is linked from the header, the account menu and the dashboard", async ({ page }) => {
    await page.goto("/");
    await expect(page.getByText("Demo company with sample data")).toBeVisible();
    await expect(appHeader(page).getByRole("link", { name: "Demo guide", exact: true })).toHaveAttribute("href", "/guide");
    await page.getByRole("link", { name: "Open the demo guide" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Demo guide" })).toBeVisible();

    await page.setViewportSize(PHONE);
    await page.goto("/");
    await expect(appHeader(page).getByRole("link", { name: "Demo guide", exact: true })).toBeHidden();
    const dashboard = await box(page.getByRole("link", { name: "Open the demo guide" }));
    expect(dashboard.height).toBeGreaterThanOrEqual(44);
    await account(page).click();
    const item = appHeader(page).getByRole("link", { name: "Demo guide", exact: true });
    expect((await box(item)).height).toBeGreaterThanOrEqual(44);
    await item.click();
    await expect(page).toHaveURL(/\/guide$/);
    await expect(item).toBeHidden();
  });

  test("with AI calls: five steps, one button each, and what is real", async ({ page }) => {
    await page.goto("/guide");
    await expect(page.getByRole("heading", { level: 2 })).toHaveText([
      "Talk to the agent",
      "See what it wrote down",
      "Get a call on your phone",
      "Ask it to call back",
      "Look at the team's side",
      "What is real here",
    ]);
    await expect(talk(page)).toContainText("Ask for a 2 BHK in Noida under ₹90 lakh. Interrupt it. Book a visit.");
    await expect(talk(page)).toContainText("microphone");
    await expect(wrote(page).getByRole("link", { name: "Open the call" })).toHaveAttribute("href", `/calls/${id(5, 90)}`);
    await expect(wrote(page)).toContainText("sample call");
    await expect(phone(page)).toContainText("It rings only phones the host has added to the test list.");
    const form = phone(page).getByRole("link", { name: /Open the form/ });
    await expect(form).toHaveAttribute("href", "/enquire/frm_test_0001");
    await expect(form).toHaveAttribute("target", "_blank");
    // Only the sample lead exists: say what to do first, and offer no button.
    await expect(back(page)).toContainText("First do step 1 (with your phone number) or step 3.");
    await expect(actions(back(page))).toHaveCount(0);
    await expect(team(page).getByRole("link", { name: "Open the dashboard" })).toHaveAttribute("href", "/");
    await expect(page.getByRole("region", { name: "What is real here" })).toContainText(
      "seen by everyone with a login to this company",
    );
    for (const one of [talk(page), wrote(page), phone(page), team(page)]) {
      await expect(actions(one)).toHaveCount(1);
    }

    await talk(page).getByRole("button", { name: "Talk to the agent" }).click();
    await expect(page.getByRole("dialog", { name: "Talk to the agent" })).toBeVisible();
  });

  test("without AI calls: steps 3 and 4 say so and have no button", async ({ page, mock }) => {
    mock.aiCalls = false;
    mock.calls = [realCall(), sampleCall()];
    await page.goto("/guide");
    for (const one of [phone(page), back(page)]) {
      await expect(one).toContainText(OFF);
      await expect(actions(one)).toHaveCount(0);
    }
    await expect(phone(page)).not.toContainText("test list");
    await expect(talk(page).getByRole("button", { name: "Talk to the agent" })).toBeVisible();
    await expect(wrote(page).getByRole("link", { name: "Open the call" })).toHaveAttribute("href", `/calls/${id(5, 70)}`);
    await expect(team(page).getByRole("link")).toHaveCount(1);
  });

  test("the newest finished real call wins over the sample, and step 4 opens its lead", async ({
    page,
    mock,
  }) => {
    mock.calls = [
      realCall({ id: id(5, 71), lead_id: id(2, 2), status: "in_progress", ended_at: null }),
      sampleCall(),
      realCall(),
      realCall({ id: id(5, 72), lead_id: id(2, 3) }),
    ];
    await page.goto("/guide");
    await expect(wrote(page)).toContainText("your newest call");
    await expect(wrote(page).getByRole("link", { name: "Open the call" })).toHaveAttribute("href", `/calls/${id(5, 70)}`);
    await expect(back(page).getByRole("link", { name: "Open the lead" })).toHaveAttribute("href", `/leads/${id(2, 4)}`);
    await expect(back(page)).not.toContainText("First do step");
  });

  test("a real call with no lead: no button on step 4", async ({ page, mock }) => {
    mock.calls = [realCall({ lead_id: null }), sampleCall()];
    await page.goto("/guide");
    await expect(wrote(page)).toContainText("your newest call");
    await expect(back(page)).toContainText("First do step 1");
    await expect(actions(back(page))).toHaveCount(0);
  });

  test("null ids: no form, call or lead button", async ({ page, mock }) => {
    mock.calls = [];
    mock.demoGuide = { enquiry_key: null, call_id: null };
    await page.goto("/guide");
    await expect(wrote(page)).toContainText("There is no call to show yet. Do step 1 first.");
    await expect(phone(page)).toContainText("There is no enquiry form to open yet.");
    await expect(back(page)).toContainText("First do step 1");
    for (const one of [wrote(page), phone(page), back(page)]) await expect(actions(one)).toHaveCount(0);
  });

  test("step 1 says why it cannot be used: not an admin, or switched off", async ({ page, mock }) => {
    mock.orgSettings.browser_calls = false;
    await page.goto("/guide");
    await expect(talk(page)).toContainText("switched off on this system");
    await expect(actions(talk(page))).toHaveCount(0);

    mock.role = "sales";
    await page.reload();
    await expect(talk(page)).toContainText("Sign in with the admin login");
    await expect(actions(talk(page))).toHaveCount(0);
  });

  test("loading, then an error with a way to try again", async ({ page, mock }) => {
    let release = () => {};
    mock.demoGuideHold = new Promise<void>((resolve) => (release = resolve));
    mock.demoGuideError = { status: 400, code: "invalid", message: "The guide could not be read." };
    await page.goto("/guide");
    await expect(page.getByText("Loading the guide…")).toBeVisible();
    release();
    await expect(page.getByRole("alert").filter({ hasText: "could not be read" })).toBeVisible();
    await expect(wrote(page)).toHaveCount(0);
    mock.demoGuideError = null;
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(wrote(page).getByRole("link", { name: "Open the call" })).toBeVisible();
  });

  test("the calls cannot be read: the sample is offered, with the error", async ({ page }) => {
    await page.route("**/api/calls", (route) =>
      route.fulfill({ status: 400, json: { error: { code: "invalid", message: "No calls just now." } } }),
    );
    await page.goto("/guide");
    await expect(wrote(page).getByRole("alert")).toContainText("No calls just now.");
    await expect(wrote(page).getByRole("link", { name: "Open the call" })).toHaveAttribute("href", `/calls/${id(5, 90)}`);
  });

  for (const width of [375, 768, 1024, 1440]) {
    test(`fits at ${width}px`, async ({ page, mock }) => {
      mock.calls = [realCall(), sampleCall()];
      await page.setViewportSize({ width, height: 900 });
      for (const path of ["/guide", "/", `/calls/${id(5, 90)}`]) {
        await page.goto(path);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        await page.waitForLoadState("networkidle");
        expect(await overflow(page), path).toBeLessThanOrEqual(0);
      }
      await page.goto("/guide");
      await expect(back(page).getByRole("link")).toBeVisible();
      if (width < 768) {
        for (const one of [talk(page), wrote(page), phone(page), back(page), team(page)]) {
          expect((await box(actions(one))).height).toBeGreaterThanOrEqual(44);
        }
        return;
      }
      // Tabs, guide link and account button in one row, left to right, nothing on anything.
      const header = appHeader(page);
      const items = [...(await header.getByRole("navigation").getByRole("link").all())];
      expect(items).toHaveLength(6);
      const link = header.getByRole("link", { name: "Demo guide" });
      if (width >= 1024) items.push(link);
      else await expect(link).toBeHidden();
      items.push(account(page));
      const all = await Promise.all(items.map(box));
      for (const [n, one] of all.entries()) {
        expect(one.height).toBeLessThan(45);
        expect(one.x + one.width).toBeLessThanOrEqual(width);
        expect(Math.abs(one.y + one.height / 2 - (all[0].y + all[0].height / 2))).toBeLessThan(2);
        if (n) expect(one.x).toBeGreaterThanOrEqual(all[n - 1].x + all[n - 1].width);
      }
      for (const item of items) {
        const cut = await item.evaluate((node) => node.scrollWidth - node.clientWidth);
        expect(cut).toBeLessThanOrEqual(0);
      }
    });
  }
});

test.describe("sample calls", () => {
  test.beforeEach(({ mock }) => {
    mock.demo = true;
    mock.calls = [sampleCall(), realCall({ lead_id: id(2, 1) })];
  });

  test("badged on the dashboard and in the call list, real calls are not", async ({ page }) => {
    await page.goto("/");
    const recent = page.getByRole("region", { name: "Recent calls" }).getByRole("listitem");
    await expect(recent.nth(0).getByText("Sample", { exact: true })).toBeVisible();
    await expect(recent.nth(1).getByText("Sample", { exact: true })).toHaveCount(0);

    await page.goto("/calls");
    const rows = page.getByRole("main").getByRole("listitem");
    await expect(rows.nth(0).getByText("Sample", { exact: true })).toBeVisible();
    await expect(rows.nth(1).getByText("Sample", { exact: true })).toHaveCount(0);
  });

  test("badged on a lead, both as the latest call and in the older ones", async ({ page, mock }) => {
    await page.goto(`/leads/${id(2, 1)}`);
    const region = page.getByRole("region", { name: "Calls", exact: true });
    const latest = page.getByRole("article", { name: "Latest call" });
    await expect(region.getByText("Sample", { exact: true })).toHaveCount(1);

    mock.calls = [
      sampleCall(),
      { ...sampleCall(), id: id(5, 91), started_at: "2026-12-25T10:00:00+05:30" },
    ];
    await page.reload();
    await expect(latest.getByText("Sample", { exact: true })).toBeVisible();
    await expect(region.getByRole("listitem").getByText("Sample", { exact: true })).toBeVisible();
  });

  test("its own page: the badge, the note in place of the player, and no recording request", async ({
    page,
    mock,
  }) => {
    // Even if a server claimed a recording, a sample call offers none.
    mock.calls = [{ ...sampleCall(), has_recording: true }];
    await page.setViewportSize(PHONE);
    await page.goto(`/calls/${id(5, 90)}`);
    await expect(page.getByRole("main").getByText("Sample", { exact: true })).toBeVisible();
    await expect(page.getByRole("region", { name: "Recording" })).toContainText(NO_RECORDING);
    await expect(page.getByRole("button", { name: /Play/ })).toHaveCount(0);
    await expect(page.getByText(/Written by AI/)).toHaveCount(0);
    expect(mock.requests("GET", /recording/)).toHaveLength(0);
  });
});
