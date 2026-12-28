import type { Page } from "@playwright/test";
import type { AiCall, Followup } from "../src/lib/types";
import { callback, id } from "./fixtures";
import { expect, type MockApi, test } from "./mock";

const ANITA = `/leads/${id(2, 1)}`;
const PHONE = { width: 375, height: 812 };
const DESKTOP = { width: 1440, height: 900 };
const AGREED = "The customer agreed to get this call.";
const TELL = "What should the agent tell them?";
const HINT = "Example: The home they booked is no longer available. Offer similar ones.";
const OFF = "AI calls are switched off. An admin can turn them on in Settings.";
const REASON = "The home they booked is no longer available.";

const at = (clock: string, day = 28) => `2026-12-${day}T${clock}:00+05:30`;
const list = (page: Page) => page.getByRole("region", { name: "Follow-ups" }).first();
const todo = (page: Page) => page.getByRole("region", { name: "Follow-ups to do" });
const today = (page: Page) => page.getByRole("region", { name: "Today" });
const dialog = (page: Page) => page.getByRole("dialog");
const sent = (mock: MockApi, method: string) =>
  mock.requests(method, /^\/followups/).map((r) => JSON.parse(r.body!));

const aiCall = (over: Partial<AiCall> = {}): AiCall => ({
  callback_id: id(8, 1),
  status: "queued",
  reason: null,
  next_attempt_at: at("17:00"),
  attempts: 0,
  call_id: null,
  ...over,
});

/** Anita's follow-up, due this afternoon and the AI's. */
function giveToAi(mock: MockApi, over: Partial<Followup> = {}) {
  Object.assign(mock.followups[0], {
    handler: "ai",
    reason: REASON,
    due_at: at("17:00"),
    overdue: false,
    ...over,
  });
}

async function openForm(page: Page) {
  await page.goto(ANITA);
  await list(page).getByText("Add a follow-up").click();
}

test("adding an AI follow-up: the tick is required, then the body is exactly the contract's", async ({ page, mock }) => {
  await openForm(page);
  const form = list(page).locator("details");
  await expect(form.getByRole("radio", { name: "A person" })).toBeChecked();
  await expect(form.getByRole("checkbox")).toHaveCount(0);
  await form.getByRole("radio", { name: "The AI agent" }).check();
  await expect(form.getByText(HINT)).toBeVisible();
  const tick = form.getByRole("checkbox", { name: AGREED });
  await expect(tick).not.toBeChecked();
  await form.getByLabel("When should it call?").fill("2026-12-28T17:00");
  await form.getByLabel(TELL).fill(REASON);
  await form.getByRole("button", { name: "Save follow-up" }).click();
  expect(await tick.evaluate((node: HTMLInputElement) => node.validity.valueMissing)).toBe(true);
  expect(mock.requests("POST", /^\/followups$/)).toHaveLength(0);

  await tick.check();
  // Changing who calls takes the tick away again.
  await form.getByRole("radio", { name: "A person" }).check();
  await form.getByRole("radio", { name: "The AI agent" }).check();
  await expect(tick).not.toBeChecked();
  await tick.check();
  await form.getByRole("button", { name: "Save follow-up" }).click();
  await expect(form.getByRole("radio", { name: "A person" })).toBeChecked();
  expect(sent(mock, "POST")).toEqual([
    {
      lead_id: id(2, 1),
      kind: "callback",
      reason: REASON,
      due_at: "2026-12-28T17:00:00+05:30",
      handler: "ai",
      customer_agreed: true,
    },
  ]);
});

test("adding for a person sends no AI fields, and only call backs can be the AI's", async ({ page, mock }) => {
  await openForm(page);
  const form = list(page).locator("details");
  await form.getByLabel("Type").selectOption("confirm_details");
  await expect(form.getByRole("radio")).toHaveCount(0);
  await form.getByLabel("Due").fill("2026-12-29T10:00");
  await form.getByLabel("What needs doing").fill("Check the budget.");
  await form.getByRole("button", { name: "Save follow-up" }).click();
  await expect.poll(() => sent(mock, "POST")).toEqual([
    { lead_id: id(2, 1), kind: "confirm_details", reason: "Check the budget.", due_at: "2026-12-29T10:00:00+05:30" },
  ]);
});

test("AI calls switched off: the choice is shown, disabled, and says why", async ({ page, mock }) => {
  mock.aiCalls = false;
  await openForm(page);
  const form = list(page).locator("details");
  await expect(form.getByRole("radio", { name: "The AI agent" })).toBeDisabled();
  await expect(form.getByText(OFF)).toBeVisible();
  const give = list(page).getByRole("button", { name: /^Let the AI call/ });
  await expect(give).toBeDisabled();
  await expect(give).toHaveAccessibleDescription(OFF);
});

test("switching to the AI asks for the time, reason and tick", async ({ page, mock }) => {
  await page.goto("/");
  const row = todo(page).getByRole("listitem").filter({ hasText: "Anita Verma" });
  await expect(row).toContainText("With your team");
  await row.getByRole("button", { name: /^Let the AI call/ }).click();
  const box = dialog(page);
  // The old time has passed, so it is not offered.
  await expect(box.getByLabel("When should it call?")).toHaveValue("");
  await expect(box.getByLabel(TELL)).toHaveValue(mock.followups[0].reason);
  await expect(box.getByText(HINT)).toBeVisible();
  const tick = box.getByRole("checkbox", { name: AGREED });
  await expect(tick).not.toBeChecked();
  await box.getByLabel("When should it call?").fill("2026-12-28T17:00");
  await box.getByLabel(TELL).fill(REASON);
  await box.getByRole("button", { name: "Set up the AI call" }).click();
  expect(await tick.evaluate((node: HTMLInputElement) => node.validity.valueMissing)).toBe(true);
  expect(mock.requests("PATCH", /followups/)).toHaveLength(0);
  await tick.check();
  await box.getByRole("button", { name: "Set up the AI call" }).click();
  await expect(box).toHaveCount(0);
  await expect(row).toContainText("AI calls at 5:00 pm");
  expect(mock.requests("PATCH", /followups/)[0].path).toBe(`/followups/${id(7, 1)}`);
  expect(sent(mock, "PATCH")).toEqual([
    { handler: "ai", customer_agreed: true, reason: REASON, due_at: "2026-12-28T17:00:00+05:30" },
  ]);
});

test("switching back to a person, and changing an AI call sends only what changed", async ({ page, mock }) => {
  giveToAi(mock);
  await page.goto(ANITA);
  await list(page).getByRole("button", { name: /^Change/ }).click();
  await expect(dialog(page).getByRole("checkbox")).toHaveCount(0);
  await expect(dialog(page).getByLabel("When should it call?")).toHaveValue("2026-12-28T17:00");
  await dialog(page).getByLabel("When should it call?").fill("2026-12-28T18:00");
  await dialog(page).getByRole("button", { name: "Save changes" }).click();
  await expect(list(page)).toContainText("AI calls at 6:00 pm");
  await list(page).getByRole("button", { name: /^Give to a person/ }).click();
  await expect(list(page)).toContainText("With your team");
  await expect(list(page).getByRole("button", { name: /^Let the AI call/ })).toBeVisible();
  expect(sent(mock, "PATCH")).toEqual([{ due_at: "2026-12-28T18:00:00+05:30" }, { handler: "person" }]);
});

for (const [name, over, words] of [
  ["not due yet", { ai_call: null }, "AI calls at 5:00 pm"],
  ["another day", { ai_call: null, due_at: at("10:00", 29) }, /AI calls Tue,? 29 Dec, 10:00 am/],
  ["waiting", { ai_call: aiCall({ next_attempt_at: at("17:05") }) }, "AI calls at 5:05 pm"],
  ["ringing", { ai_call: aiCall({ status: "dialing" }) }, "AI calling now"],
  ["answered", { ai_call: aiCall({ status: "in_call", call_id: id(5, 1) }) }, "On the call now"],
  ["second try after no answer", { ai_call: aiCall({ next_attempt_at: at("18:10"), attempts: 1 }) }, "Trying again at 6:10 pm"],
  ["handed back", { handler: "person", ai_call: aiCall({ status: "unreached", call_id: id(5, 1) }) }, "With your team"],
] as const) {
  test(`status in words: ${name}`, async ({ page, mock }) => {
    giveToAi(mock, over);
    await page.goto(ANITA);
    const row = list(page).getByRole("listitem");
    await expect(row.getByText(words)).toBeVisible();
    const link = row.getByRole("link", { name: /^Open the call/ });
    const call = "ai_call" in over ? over.ai_call?.call_id : null;
    if (call) await expect(link).toHaveAttribute("href", `/calls/${call}`);
    else await expect(link).toHaveCount(0);
  });
}

for (const size of [PHONE, DESKTOP]) {
  test(`day line: an AI call has no phone button at ${size.width}px`, async ({ page, mock }) => {
    giveToAi(mock, { ai_call: null });
    await page.setViewportSize(size);
    await page.goto("/");
    await page.waitForLoadState("networkidle");
    const item = today(page).getByRole("listitem").filter({ hasText: "AI calls", visible: true });
    await expect(item).toContainText("5:00 pm");
    await expect(item.getByRole("link", { name: /^Open lead/ })).toBeVisible();
    await expect(today(page).locator('a[href^="tel:"]')).toHaveCount(0);
  });
}

test("day panel: an AI call being retried is not shown as the team's late one", async ({ page, mock }) => {
  giveToAi(mock, { due_at: at("18:00", 27), overdue: true, ai_call: aiCall() });
  await page.goto("/");
  await expect(page.getByRole("region", { name: "Overdue follow-up" })).toHaveCount(0);
  await expect(today(page).getByTestId("day-card")).toContainText("AI calls");
  await expect(todo(page).getByRole("listitem").first()).not.toContainText("Overdue");
});

test("day panel: an AI follow-up stuck since yesterday is shown late, without a phone button", async ({ page, mock }) => {
  giveToAi(mock, { due_at: at("18:00", 27), overdue: true, ai_call: null });
  await page.goto("/");
  await page.waitForLoadState("networkidle");
  const late = page.getByRole("region", { name: "Overdue follow-up" });
  await expect(late).toContainText("No call has started.");
  await expect(late.getByRole("link", { name: "Open lead" })).toBeVisible();
  await expect(late.locator('a[href^="tel:"]')).toHaveCount(0);
});

for (const [code, message] of [
  ["due_too_late", "That is too long after they agreed."],
  ["do_not_contact", "This customer asked not to be contacted."],
  ["ai_calls_off", "AI calls are not available now."],
]) {
  test(`the server's ${code} message shows by the form`, async ({ page, mock }) => {
    mock.followupError = { status: code === "due_too_late" ? 422 : 409, code, message };
    await page.goto("/");
    await todo(page).getByRole("button", { name: /^Let the AI call/ }).click();
    await dialog(page).getByLabel("When should it call?").fill("2027-01-20T10:00");
    await dialog(page).getByRole("checkbox").check();
    await dialog(page).getByRole("button", { name: "Set up the AI call" }).click();
    await expect(dialog(page).getByRole("alert")).toHaveText(message);
    await expect(dialog(page).getByLabel("When should it call?")).toHaveValue("2027-01-20T10:00");
  });
}

test("a 409 on a row shows the message and reads the status again", async ({ page, mock }) => {
  giveToAi(mock, { ai_call: null });
  const message = "The call is under way. Try again when it ends.";
  mock.followupError = { status: 409, code: "call_under_way", message };
  await page.goto(ANITA);
  await expect(list(page)).toContainText("AI calls at 5:00 pm");
  mock.followups[0].ai_call = aiCall({ status: "in_call" });
  await list(page).getByRole("button", { name: /^Give to a person/ }).click();
  await expect(list(page).getByRole("alert")).toHaveText(message);
  await expect(list(page)).toContainText("On the call now");

  mock.followupError = { status: 409, code: "call_under_way", message };
  await list(page).getByRole("button", { name: /^Complete/ }).click();
  await expect(list(page).getByRole("alert")).toHaveText(message);
});

for (const path of ["/", ANITA]) {
  test(`${path}: a due AI follow-up is read again until it is handed back`, async ({ page, mock }) => {
    giveToAi(mock, { due_at: at("10:59"), ai_call: aiCall({ status: "dialing" }) });
    await page.goto(path);
    const area = path === "/" ? todo(page) : list(page);
    await expect(area).toContainText("AI calling now");
    Object.assign(mock.followups[0], {
      handler: "person",
      ai_call: aiCall({ status: "unreached" }),
    });
    await expect(area.getByRole("listitem").first()).toContainText("With your team", { timeout: 12_000 });
    const reads = () => mock.requests("GET", path === "/" ? /^\/followups$/ : /^\/leads\/[^/]+$/).length;
    await page.waitForLoadState("networkidle");
    const before = reads();
    await page.waitForTimeout(4000);
    expect(reads()).toBe(before);
  });
}

test("the AI calls card appears when a follow-up's call is handed back", async ({ page, mock }) => {
  giveToAi(mock, { due_at: at("10:59"), ai_call: null });
  await page.goto(ANITA);
  const card = page.getByRole("region", { name: "AI calls", exact: true });
  await expect(list(page)).toContainText("AI calls at 10:59 am");
  await expect(card).toHaveCount(0);
  mock.callbacks = [
    callback({ status: "blocked", reason: "consent_expired", enquired_at: null, followup_id: id(7, 1), purpose: REASON, attempts: [] }),
  ];
  Object.assign(mock.followups[0], { handler: "person", ai_call: aiCall({ status: "blocked" }) });
  await expect(card).toContainText("since they agreed to a call", { timeout: 12_000 });
});

test("AI calls card: purpose for a follow-up, enquiry date otherwise, and a null date", async ({ page, mock }) => {
  mock.callbacks = [
    callback({ enquired_at: null, followup_id: id(7, 1), purpose: REASON }),
    callback({ id: id(8, 2), status: "done" }),
  ];
  await page.goto(ANITA);
  const items = page.getByRole("region", { name: "AI calls", exact: true }).locator("li.rounded-md");
  await expect(items.first()).toContainText(`Purpose: ${REASON}`);
  await expect(items.first()).not.toContainText("Enquired");
  await expect(items.first()).not.toContainText(/1970|Invalid/);
  await expect(items.nth(1)).toContainText("Enquired");
  await items.first().getByRole("button", { name: "Cancel AI call" }).click();
  await expect(dialog(page)).toContainText("The follow-up stays with your team.");
  await dialog(page).getByRole("button", { name: "Yes, cancel the call" }).click();
  await expect(items.first()).toContainText("Cancelled");
});

test("do not contact: the lead page offers no AI call", async ({ page, mock }) => {
  mock.leads[0].do_not_contact_at = at("09:00");
  await openForm(page);
  await expect(list(page).getByRole("button", { name: /^Let the AI call/ })).toHaveCount(0);
  await expect(list(page).getByRole("radio", { name: "The AI agent" })).toBeDisabled();
});
