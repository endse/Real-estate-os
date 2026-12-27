import { callback, CONSENT, FORM_KEY, id } from "./fixtures";
import { expect, type MockApi, test } from "./mock";

const ANITA = `/leads/${id(2, 1)}`;
const ENQUIRE = `/enquire/${FORM_KEY}`;
const posted = (mock: MockApi) => mock.requests("POST", /^\/public\/enquiries\//);

async function fill(page: import("@playwright/test").Page) {
  await page.getByLabel("Name").fill("Asha Rao");
  await page.getByLabel("Phone").fill("98000 00109");
}

test("enquiry: consent is needed, then exactly the contract's body is sent", async ({ page, mock }) => {
  mock.signedIn = false;
  await page.goto(`${ENQUIRE}?utm_source=ad#top`);
  await expect(page.getByRole("heading", { level: 1, name: "Aravalli Homes" })).toBeVisible();
  await expect(page.locator('meta[name="robots"]')).toHaveAttribute("content", /noindex/);
  await expect(page.getByRole("navigation")).toHaveCount(0);
  const consent = page.getByRole("checkbox", { name: CONSENT, exact: true });
  await expect(consent).not.toBeChecked();

  const trap = page.locator('input[name="website"]');
  await expect(trap).toHaveAttribute("tabindex", "-1");
  await expect(trap).toHaveAttribute("autocomplete", "off");
  await expect(trap).not.toBeInViewport();
  await expect(page.getByRole("textbox", { name: "Website" })).toHaveCount(0);

  await fill(page);
  await page.getByLabel("City").fill("Gurugram");
  await page.getByLabel("Size (BHK)").selectOption("3");
  await page.getByLabel("Budget up to").fill("85 lakh");
  await page.getByLabel("Message").fill("Near a school, please.");
  await page.getByRole("button", { name: "Send enquiry" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText("tick the consent box");
  expect(posted(mock)).toHaveLength(0);

  await consent.check();
  await page.getByRole("button", { name: "Send enquiry" }).click();
  await expect(page.getByText("Thank you. We have your enquiry.")).toBeVisible();
  await expect(page.getByText("You may get a call about it from an AI assistant.")).toBeVisible();
  expect(posted(mock)).toHaveLength(1);
  expect(posted(mock)[0].path).toBe(`/public/enquiries/${FORM_KEY}`);
  expect(posted(mock)[0].headers["x-requested-with"]).toBe("realestate-os");
  expect(JSON.parse(posted(mock)[0].body!)).toEqual({
    name: "Asha Rao",
    phone: "98000 00109",
    city: "Gurugram",
    bhk: 3,
    budget_max_inr: 8_500_000,
    message: "Near a school, please.",
    consent: true,
    page_url: `http://127.0.0.1:3101${ENQUIRE}`,
  });
  expect(mock.seen.filter((r) => !r.path.startsWith("/public/"))).toHaveLength(0);
});

test("enquiry: a filled trap field is passed on for the server to drop", async ({ page, mock }) => {
  await page.goto(ENQUIRE);
  await fill(page);
  await page.locator('input[name="website"]').evaluate((node: HTMLInputElement) => {
    node.value = "http://spam.example";
  });
  await page.getByRole("checkbox").check();
  await page.getByRole("button", { name: "Send enquiry" }).click();
  await expect(page.getByText("Thank you.")).toBeVisible();
  expect(JSON.parse(posted(mock)[0].body!).website).toBe("http://spam.example");
});

test("enquiry: an unknown form says it is not available", async ({ page, mock }) => {
  await page.goto("/enquire/nope");
  await expect(page.getByRole("main").getByRole("alert")).toHaveText(/This form is not available/);
  await expect(page.getByRole("button", { name: "Send enquiry" })).toHaveCount(0);
  expect(mock.seen.filter((r) => !r.path.startsWith("/public/"))).toHaveLength(0);
});

for (const [status, code, message, shown] of [
  [429, "rate_limited", "Slow down.", "Please wait a few minutes"],
  [422, "invalid", "That phone number is not valid.", "That phone number is not valid."],
  [404, "not_found", "Form not found.", "This form is not available"],
] as const) {
  test(`enquiry: a ${status} on sending keeps what was typed`, async ({ page, mock }) => {
    mock.enquiryErrors = [{ status, code, message }];
    await page.goto(ENQUIRE);
    await fill(page);
    await page.getByRole("checkbox").check();
    await page.getByRole("button", { name: "Send enquiry" }).click();
    await expect(page.getByRole("main").getByRole("alert")).toContainText(shown);
    await expect(page.getByLabel("Name")).toHaveValue("Asha Rao");
    await expect(page.getByLabel("Phone")).toHaveValue("98000 00109");
    await expect(page.getByRole("checkbox")).toBeChecked();
  });
}

const card = (page: import("@playwright/test").Page) =>
  page.getByRole("region", { name: "AI callback" });

test("lead without callbacks has no card", async ({ page, mock }) => {
  await page.goto(ANITA);
  await expect.poll(() => mock.requests("GET", /callbacks$/).length).toBe(1);
  await page.waitForLoadState("networkidle");
  await expect(card(page)).toHaveCount(0);
});

test("callback card: reasons for blocked and cancelled, unknown ones safe", async ({ page, mock }) => {
  mock.callbacks = [
    callback({ status: "blocked", reason: "consent_expired", attempts: [] }),
    callback({ id: id(8, 2), status: "blocked", reason: "something_new", attempts: [] }),
    callback({ id: id(8, 3), status: "cancelled", reason: "do_not_contact", attempts: [] }),
  ];
  await page.goto(ANITA);
  await expect(card(page)).toContainText("consent to an AI call ran out");
  await expect(card(page)).toContainText("The AI cannot make this call.");
  await expect(card(page)).toContainText("asked not to be contacted");
  await expect(card(page)).not.toContainText("something_new");
  await expect(card(page).getByRole("button", { name: "Cancel callback" })).toHaveCount(0);
});

test("callback card: times, attempts, and cancel after confirmation", async ({ page, mock }) => {
  mock.callbacks = [callback()];
  await page.goto(ANITA);
  await expect(card(page)).toContainText("Waiting to call");
  await expect(card(page)).toContainText(/Next attempt: Tue,? 29 Dec, 10:00/);
  await expect(card(page)).toContainText("No answer");
  await expect(card(page).getByRole("link", { name: "Open the call" })).toHaveAttribute(
    "href",
    `/calls/${id(5, 1)}`,
  );
  await card(page).getByRole("button", { name: "Cancel callback" }).click();
  expect(mock.requests("POST", /cancel/)).toHaveLength(0);
  await page.getByRole("button", { name: "Yes, cancel the callback" }).click();
  await expect(card(page)).toContainText("Cancelled");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(mock.requests("POST", /^\/callbacks\/.+\/cancel$/)).toHaveLength(1);
});

test("callback card: a 409 on cancel refreshes and explains", async ({ page, mock }) => {
  mock.callbacks = [callback()];
  mock.cancelConflict = true;
  await page.goto(ANITA);
  await card(page).getByRole("button", { name: "Cancel callback" }).click();
  await page.getByRole("button", { name: "Yes, cancel the callback" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(card(page).getByRole("alert")).toContainText("It was not cancelled");
  await expect(card(page)).toContainText("Calling now");
});

test("callback card: refreshes while open and stops when final", async ({ page, mock }) => {
  mock.callbacks = [callback({ status: "in_call" })];
  await page.goto(ANITA);
  await expect(card(page)).toContainText("On the call now");
  mock.callbacks = [callback({ status: "done" })];
  await expect(card(page)).toContainText("Spoke with the customer", { timeout: 12_000 });
  const reads = mock.requests("GET", /callbacks$/).length;
  await page.waitForTimeout(4000);
  expect(mock.requests("GET", /callbacks$/)).toHaveLength(reads);
});

test("callback card: a load failure stays inside the card", async ({ page, mock }) => {
  mock.callbacksFail = true;
  await page.goto(ANITA);
  await expect(card(page).getByRole("alert")).toContainText("could not be loaded");
  await expect(page.getByRole("heading", { level: 1, name: "Anita Verma" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Follow-ups" })).toBeVisible();
  mock.callbacksFail = false;
  mock.callbacks = [callback()];
  await card(page).getByRole("button", { name: "Try again" }).click();
  await expect(card(page)).toContainText("Waiting to call");
});

test("settings: enabling asks first, and only changes are saved", async ({ page, mock }) => {
  await page.goto("/");
  await page.getByRole("navigation").getByRole("link", { name: "Settings" }).click();
  await expect(page.getByText("Test. Real calls are made, but only to the listed")).toBeVisible();
  await expect(page.getByText(/valid until 31 Dec 2026, 11:00/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Save settings" })).toBeDisabled();
  await page.getByLabel("AI callbacks are on").check();
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByRole("dialog", { name: "Turn on AI callbacks?" })).toBeVisible();
  expect(mock.requests("PATCH", /callback-settings/)).toHaveLength(0);
  await page.getByRole("button", { name: "Yes, turn on" }).click();
  await expect(page.getByText("Settings saved.")).toBeVisible();

  await page.getByLabel("Calls until").fill("18:00");
  await page.getByLabel("Saturday").uncheck();
  await page.getByLabel("Attempts per enquiry").selectOption("2");
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByText("Settings saved.")).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(mock.requests("PATCH", /callback-settings/).map((r) => JSON.parse(r.body!))).toEqual([
    { enabled: true },
    { closes: "18:00", weekdays: [0, 1, 2, 3, 4], max_attempts: 2 },
  ]);
});

test("settings: without an approval it says calls cannot start", async ({ page, mock }) => {
  mock.settings.approval = null;
  mock.settings.mode = "off";
  await page.goto("/settings");
  await expect(page.getByText("Calls cannot start without one.")).toBeVisible();
  await expect(page.getByText("recorded from the command line")).toBeVisible();
  await expect(page.getByText("Off. This system makes no AI calls.")).toBeVisible();
});

test("settings: form link, switching off, and adding a form", async ({ page, mock, context }) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/settings");
  const link = `http://127.0.0.1:3101${ENQUIRE}`;
  await expect(page.getByRole("link", { name: link })).toHaveAttribute("href", link);
  await page.getByRole("button", { name: /Copy link ?: Website enquiry/ }).click();
  await expect(page.getByText("Link copied.")).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(link);

  await page.getByRole("button", { name: /Switch off ?: Website enquiry/ }).click();
  await expect(page.getByRole("button", { name: /Switch on ?: Website enquiry/ })).toBeVisible();
  expect(JSON.parse(mock.requests("PATCH", /enquiry-forms/)[0].body!)).toEqual({ active: false });

  await expect(page.getByLabel("Consent text")).toHaveValue("");
  await page.getByLabel("Form name").fill("Hoarding QR");
  await page.getByLabel("Consent text").fill("Wording for this test.");
  await page.getByRole("button", { name: "Add form" }).click();
  await expect(page.getByRole("button", { name: /Copy link ?: Hoarding QR/ })).toBeVisible();
  expect(JSON.parse(mock.requests("POST", /^\/enquiry-forms$/)[0].body!)).toEqual({
    name: "Hoarding QR",
    consent_text: "Wording for this test.",
  });
  await expect(page.getByLabel("Form name")).toHaveValue("");
});

test("settings: sales users get no link and no settings", async ({ page, mock }) => {
  mock.role = "sales";
  await page.goto("/settings");
  await expect(page.getByText("Only an admin can see or change these settings.")).toBeVisible();
  await expect(page.getByRole("navigation").getByRole("link", { name: "Settings" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Save|Add form/ })).toHaveCount(0);
  expect(mock.requests("GET", /callback-settings/)).toHaveLength(0);
});
