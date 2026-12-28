import type { Locator, Page } from "@playwright/test";
import { PRODUCT_NAME } from "../src/lib/brand";
import type { Visit } from "../src/lib/types";
import { doneSummary, FORM_KEY, id } from "./fixtures";
import { expect, type MockApi, test } from "./mock";

const ANITA = `/leads/${id(2, 1)}`;
const PHONE = { width: 375, height: 812 };
const DESKTOP = { width: 1440, height: 900 };

const overflow = (page: Page) =>
  page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );

const account = (page: Page) => page.getByRole("button", { name: /^Account:/ });
const today = (page: Page) => page.getByRole("region", { name: "Today" });
const late = (page: Page) => page.getByRole("region", { name: "Overdue follow-up" });
const cards = (page: Page) => today(page).getByTestId("day-card");
const box = async (locator: Locator) => (await locator.boundingBox())!;
const centre = async (locator: Locator) => {
  const b = await box(locator);
  return b.x + b.width / 2;
};

const at = (clock: string) => `2026-12-28T${clock}:00+05:30`;

function visitAt(mock: MockApi, n: number, start: string, end: string, leadId = id(2, 2)) {
  const visit: Visit = {
    ...mock.visits[0],
    id: id(6, 40 + n),
    lead_id: leadId,
    reference: `V-90${n}`,
    starts_at: at(start),
    ends_at: at(end),
  };
  mock.visits.push(visit);
}

function followupAt(mock: MockApi, n: number, due: string, overdue = false, leadId = id(2, 3)) {
  mock.followups.push({
    ...mock.followups[1],
    id: id(7, 40 + n),
    lead_id: leadId,
    due_at: due,
    overdue,
    reason: `Reason ${n}`,
    customer_name: mock.leads.find((l) => l.id === leadId)!.name,
    customer_phone: mock.leads.find((l) => l.id === leadId)!.phone_e164,
  });
}

/** Where a clock time belongs on the line, as an x coordinate. */
async function pointOf(page: Page, hour: number, from = 9, to = 19) {
  const axis = await box(page.getByTestId("day-axis"));
  return axis.x + ((hour - from) / (to - from)) * axis.width;
}

test.describe("day panel", () => {
  test("late card: the oldest overdue follow-up, how many more, and Complete", async ({ page, mock }) => {
    followupAt(mock, 1, "2026-12-26T10:00:00+05:30", true);
    followupAt(mock, 2, "2026-12-28T09:00:00+05:30", true);
    await page.goto("/");
    await expect(late(page)).toContainText("प्रिया सिंह");
    await expect(late(page)).toContainText("26 Dec, 10 am");
    await expect(late(page)).toContainText("Reason 1");
    await expect(late(page).getByRole("link", { name: "2 more overdue" })).toHaveAttribute("href", "#follow-ups");
    await expect(late(page).getByRole("link", { name: "Call", exact: false })).toHaveAttribute("href", "tel:+919800000103");

    await late(page).getByRole("button", { name: /^Complete/ }).click();
    await expect(late(page)).toContainText("Anita Verma");
    await expect(late(page)).toContainText("Yesterday, 6 pm");
    await expect(late(page)).toContainText("3 BHK apartment in Sector 65, Gurugram");
    await expect(late(page).getByRole("link", { name: "1 more overdue" })).toBeVisible();
    await expect(late(page).getByRole("link", { name: "Call Anita" })).toHaveAttribute("href", "tel:+919800000101");
    await late(page).getByRole("button", { name: "Book visit" }).click();
    await expect(page.getByRole("dialog", { name: "Book a visit" })).toBeVisible();
    expect(mock.requests("POST", /\/followups\/.+\/complete/)).toHaveLength(1);
  });

  test("nothing overdue: no late card, and the line takes the full width", async ({ page, mock }) => {
    mock.followups = mock.followups.filter((f) => !f.overdue);
    await page.goto("/");
    await expect(page.getByText("0 visits and 0 follow-ups.")).toBeVisible();
    await expect(late(page)).toHaveCount(0);
    const panel = await box(today(page));
    const axis = await box(page.getByTestId("day-axis"));
    expect(axis.width).toBeGreaterThan(panel.width - 60);
  });

  test("dots and the marker sit at the true time, in the organisation's timezone", async ({ page, mock }) => {
    // The browser is in New York (see the config); the organisation is in India.
    mock.followups[1].due_at = at("12:00");
    visitAt(mock, 1, "14:30", "15:30");
    await page.goto("/");
    await expect(page.getByText("1 visit and 2 follow-ups. 1 is overdue.")).toBeVisible();
    await expect(page.getByTestId("day-dot")).toHaveCount(2);
    for (const [n, hour] of [12, 14.5].entries()) {
      expect(Math.abs((await centre(page.getByTestId("day-dot").nth(n))) - (await pointOf(page, hour)))).toBeLessThan(1.5);
    }
    const marker = page.getByTestId("now").locator("span").last();
    expect(Math.abs((await centre(marker)) - (await pointOf(page, 11)))).toBeLessThan(1.5);
    await expect(page.getByTestId("now")).toContainText("11:00");
    await expect(cards(page).first()).toContainText("12:00 pm");
    await expect(cards(page).nth(1)).toContainText("2:30 pm");
  });

  test("the marker moves as the minutes pass", async ({ page }) => {
    await page.clock.install({ time: new Date(at("11:00")) });
    await page.goto("/");
    await expect(page.getByTestId("now")).toContainText("11:00");
    await page.clock.fastForward("02:00");
    await expect(page.getByTestId("now")).toContainText("11:02");
  });

  for (const width of [1280, 1440]) {
    test(`same-minute and close items do not overlap at ${width}px`, async ({ page, mock }) => {
      mock.followups[1].due_at = at("12:00");
      visitAt(mock, 1, "12:00", "13:00");
      visitAt(mock, 2, "12:10", "13:00", id(2, 1));
      visitAt(mock, 3, "18:55", "19:00");
      await page.setViewportSize({ width, height: 900 });
      await page.goto("/");
      await expect(cards(page)).toHaveCount(4);
      const panel = await box(today(page));
      const all = await Promise.all([0, 1, 2, 3].map((n) => box(cards(page).nth(n))));
      for (const [n, card] of all.entries()) {
        expect(card.x).toBeGreaterThanOrEqual(panel.x);
        expect(card.x + card.width).toBeLessThanOrEqual(panel.x + panel.width);
        expect(card.y + card.height).toBeLessThanOrEqual(panel.y + panel.height);
        if (n) expect(card.x).toBeGreaterThanOrEqual(all[n - 1].x + all[n - 1].width);
        // Nothing inside a card is cut off.
        const clipped = await cards(page).nth(n).evaluate((node) => node.scrollHeight - node.clientHeight);
        expect(clipped).toBeLessThanOrEqual(0);
      }
      await expect(page.getByTestId("day-dot")).toHaveCount(4);
    });
  }

  test("five or more items: three cards and the rest behind a link", async ({ page, mock }) => {
    for (const [n, clock] of ["12:00", "13:00", "14:00", "15:00", "16:00"].entries()) {
      visitAt(mock, n, clock, "17:00");
    }
    await page.goto("/");
    await expect(cards(page)).toHaveCount(3);
    await expect(page.getByTestId("day-dot")).toHaveCount(5);
    await expect(today(page).getByRole("link", { name: "2 more today" })).toHaveAttribute("href", "#lists");

    await page.setViewportSize(PHONE);
    await expect(today(page).getByRole("list", { name: "Coming up" }).getByRole("listitem")).toHaveCount(4);
    await expect(today(page).getByRole("link", { name: "1 more today" })).toBeVisible();
  });

  test("a visit under way says so, and an unknown name has no made-up initials", async ({ page, mock }) => {
    mock.leads.find((l) => l.id === id(2, 2))!.name = null;
    visitAt(mock, 1, "11:00", "12:00");
    visitAt(mock, 2, "15:00", "16:00");
    await page.goto("/");
    await expect(cards(page).nth(0)).toContainText("Site visit, started");
    await expect(cards(page).filter({ hasText: "3:00 pm" })).toContainText(/Site visit(?!, started)/);
    await expect(cards(page).nth(0)).toContainText("Name not known");
    await expect(cards(page).nth(0).getByText("?", { exact: true })).toBeVisible();
  });

  test("an 8 pm visit widens the hours", async ({ page, mock }) => {
    await page.goto("/");
    await expect(today(page).getByText("7 pm", { exact: true })).toBeVisible();
    await expect(today(page).getByText("8 pm", { exact: true })).toHaveCount(0);
    visitAt(mock, 1, "20:00", "21:00");
    await page.reload();
    await expect(today(page).getByText("8 pm", { exact: true })).toBeVisible();
    await expect(page.getByTestId("day-dot")).toHaveCount(1);
    expect(Math.abs((await centre(page.getByTestId("day-dot"))) - (await pointOf(page, 20, 9, 20)))).toBeLessThan(1.5);
  });

  /** A late follow-up for Anita and one due later today for प्रिया. */
  function bothKinds(mock: MockApi) {
    mock.followups[1].due_at = at("12:00");
  }

  async function noContact(page: Page) {
    await expect(late(page).getByRole("link", { name: "Open lead" })).toHaveAttribute("href", ANITA);
    await expect(cards(page).getByRole("link", { name: /^Open lead/ })).toHaveAttribute("href", `/leads/${id(2, 3)}`);
    await expect(today(page).locator('a[href^="tel:"]')).toHaveCount(0);
    await expect(today(page).getByRole("button", { name: /Book visit/ })).toHaveCount(0);
  }

  for (const size of [PHONE, DESKTOP]) {
    test(`do-not-contact leads get no Call or Book visit at ${size.width}px`, async ({ page, mock }) => {
      bothKinds(mock);
      mock.leads[0].do_not_contact_at = at("09:00");
      mock.leads[2].status = "do_not_contact";
      await page.setViewportSize(size);
      await page.goto("/");
      await page.waitForLoadState("networkidle");
      const open = today(page).getByRole("link", { name: /^Open lead/ });
      await expect(open).toHaveCount(2);
      await expect(today(page).locator('a[href^="tel:"]')).toHaveCount(0);
      await expect(today(page).getByRole("button", { name: /Book visit/ })).toHaveCount(0);
    });
  }

  test("no Call or Book visit while the lead is loading", async ({ page, mock }) => {
    bothKinds(mock);
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route(/\/api\/leads\/[^/?]+$/, async (route) => {
      await held;
      await mock.handle(route);
    });
    await page.goto("/");
    await noContact(page);
    release();
    await expect(late(page).getByRole("link", { name: "Call Anita" })).toBeVisible();
    await expect(cards(page).locator('a[href^="tel:"]')).toHaveCount(1);
  });

  for (const status of [404, 500]) {
    test(`no Call or Book visit when the lead request fails with ${status}`, async ({ page, mock }) => {
      bothKinds(mock);
      await page.route(/\/api\/leads\/[^/?]+$/, (route) =>
        route.fulfill({ status, json: { error: { code: "x", message: "No." } } }),
      );
      await page.goto("/");
      await page.waitForLoadState("networkidle");
      // Past the one retry a server error gets.
      await page.waitForTimeout(status === 500 ? 2000 : 0);
      await noContact(page);
    });
  }

  test("no Call or Book visit when reading the lead again fails", async ({ page, mock }) => {
    bothKinds(mock);
    followupAt(mock, 1, "2026-12-28T09:00:00+05:30", true);
    await page.goto("/");
    await expect(late(page).getByRole("link", { name: "Call Anita" })).toBeVisible();
    await page.route(/\/api\/leads\/[^/?]+$/, (route) =>
      route.fulfill({ status: 404, json: { error: { code: "x", message: "No." } } }),
    );
    // Completing reads everything again.
    await page.getByRole("region", { name: "Follow-ups to do" }).getByRole("button", { name: /Reason 1|प्रिया/ }).first().click();
    await expect(late(page).getByRole("link", { name: "Open lead" })).toBeVisible();
    await expect(today(page).locator('a[href^="tel:"]')).toHaveCount(0);
  });

  for (const size of [PHONE, DESKTOP]) {
    test(`nothing left today at ${size.width}px`, async ({ page }) => {
      await page.setViewportSize(size);
      await page.goto("/");
      await expect(today(page).getByText("Nothing else planned today.").filter({ visible: true })).toHaveCount(1);
      await expect(cards(page)).toHaveCount(0);
    });
  }

  test("today's calls sit on the line, with a count of the earlier ones", async ({ page, mock }) => {
    mock.today.calls = 9;
    mock.calls = ["09:12", "09:45", "10:20", "10:21", "10:58"].map((clock, n) => ({
      ...mock.calls[0],
      id: id(5, 20 + n),
      started_at: at(clock),
      ended_at: at(clock),
    }));
    await page.goto("/");
    const marks = today(page).getByRole("link", { name: /^Call with/ });
    await expect(marks).toHaveCount(5);
    await expect(marks.first()).toHaveAttribute("href", `/calls/${id(5, 20)}`);
    const earlier = today(page).getByRole("link", { name: "+4 earlier" });
    let edge = (await box(earlier)).x + (await box(earlier)).width;
    for (let n = 0; n < 5; n += 1) {
      const mark = await box(marks.nth(n));
      expect(mark.x).toBeGreaterThanOrEqual(edge);
      edge = mark.x + mark.width;
    }
    // Listed below instead on narrower screens.
    await page.setViewportSize(PHONE);
    await expect(marks).toHaveCount(0);
  });
});

test.describe("trend", () => {
  const week = (page: Page) => page.getByRole("region", { name: "This week" });

  test("switches between the three, with the same numbers in a hidden table", async ({ page }) => {
    await page.goto("/");
    const choice = (name: RegExp) => week(page).getByRole("button", { name, pressed: true });
    await expect(choice(/^Calls 31 4 today$/)).toBeVisible();
    await expect(week(page).getByTestId("curve-value")).toHaveText(["4", "7"]);
    await week(page).getByRole("button", { name: /^New leads/ }).click();
    await expect(choice(/^New leads 17 2 today$/)).toBeVisible();
    await expect(week(page).getByTestId("curve-value")).toHaveText(["2", "4"]);
    await week(page).getByRole("button", { name: /^Visits booked/ }).press("Enter");
    await expect(choice(/^Visits booked 6 1 today$/)).toBeVisible();
    await expect(week(page).getByTestId("curve-value")).toHaveText(["1", "2"]);

    await week(page).getByRole("button", { name: /23 December: 0 visits booked/ }).focus();
    await expect(week(page).getByTestId("curve-value")).toHaveCount(3);

    const rows = week(page).getByRole("table").getByRole("row");
    await expect(rows).toHaveCount(8);
    await expect(rows.nth(1)).toHaveText(/Tue 22 Dec\s*3\s*3\s*1/);
    await expect(rows.nth(7)).toHaveText(/Mon 28 Dec\s*4\s*2\s*1/);
  });

  test("a week of nothing draws a flat line", async ({ page, mock }) => {
    mock.today = mock.week = { calls: 0, new_leads: 0, visits_booked: 0 };
    mock.daily = mock.daily!.map((d) => ({ ...d, calls: 0, new_leads: 0, visits_booked: 0 }));
    await page.goto("/");
    await expect(week(page).getByTestId("curve")).toBeVisible();
    await expect(week(page).getByTestId("curve-value")).toHaveText(["0"]);
    expect(await week(page).innerHTML()).not.toContain("NaN");
  });

  test("a server without the daily numbers keeps the totals and hides the curve", async ({ page, mock }) => {
    mock.daily = undefined;
    await page.goto("/");
    await expect(week(page).getByRole("listitem")).toHaveText([
      /Calls\s*31\s*4 today/,
      /New leads\s*17\s*2 today/,
      /Visits booked\s*6\s*1 today/,
    ]);
    await expect(week(page).getByTestId("curve")).toHaveCount(0);
    await expect(week(page).getByRole("button")).toHaveCount(0);
    await expect(week(page).getByRole("table")).toHaveCount(0);
  });
});

for (const size of [PHONE, DESKTOP]) {
  test(`stages link to their lists with counts at ${size.width}px`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.goto("/");
    const links = page.getByRole("list", { name: "Lead stages" }).getByRole("link");
    const stages = [
      ["New", "new", 6],
      ["Contacted", "contacted", 4],
      ["Qualified", "qualified", 3],
      ["Visit scheduled", "visit_scheduled", 2],
      ["Nurturing", "nurturing", 0],
      ["Converted", "converted", 0],
    ] as const;
    await expect(links).toHaveCount(stages.length);
    const boxes = [];
    for (const [n, [label, status, count]] of stages.entries()) {
      await expect(links.nth(n)).toHaveAccessibleName(new RegExp(`^${label}\\s*${count}$`));
      await expect(links.nth(n)).toHaveAttribute("href", `/leads?status=${status}`);
      boxes.push(await box(links.nth(n)));
    }
    for (let n = 1; n < 6; n += 1) {
      if (size === PHONE) expect(boxes[n].y).toBeGreaterThan(boxes[n - 1].y);
      else expect(boxes[n].x).toBeGreaterThan(boxes[n - 1].x);
    }
    if (size === DESKTOP) {
      // A zero stage is still a thin line.
      const zero = await box(links.nth(5).getByTestId("band"));
      expect(zero.height).toBeGreaterThan(0);
      expect(zero.height).toBeLessThan(4);
      expect((await box(links.first().getByTestId("band"))).height).toBeGreaterThan(100);
    }
    const other = page.getByRole("list", { name: "Other leads" });
    await expect(other.getByRole("link", { name: "Lost: 1" })).toHaveAttribute("href", "/leads?status=lost");
    await expect(other.getByRole("link", { name: "Do not contact: 0" })).toHaveAttribute(
      "href",
      "/leads?status=do_not_contact",
    );
  });
}

const LONG = "Venkatanarasimharajuvaripeta";
const HINDI = "श्रीमती लक्ष्मीनारायणप्रसादचतुर्वेदीउपाध्याय";

for (const width of [320, 375, 768, 1024, 1280, 1440]) {
  test(`no sideways scrolling and no wrapping tabs at ${width}px`, async ({ page, mock }) => {
    mock.leads[0].name = LONG;
    mock.leads[0].notes = HINDI;
    mock.leads[2].name = HINDI;
    mock.followups[0].customer_name = LONG;
    mock.followups[0].reason = HINDI;
    mock.followups[1].due_at = at("12:00");
    mock.followups[1].customer_name = HINDI;
    // AI rows carry the most: a long status, a call link and three buttons.
    mock.followups.push({
      ...mock.followups[0],
      id: id(7, 9),
      handler: "ai",
      overdue: false,
      due_at: "2026-12-30T17:00:00+05:30",
      ai_call: { callback_id: id(8, 9), status: "queued", reason: null, next_attempt_at: null, attempts: 1, call_id: id(5, 1) },
    });
    mock.calls[0].customer_name = LONG;
    mock.calls[0].started_at = at("10:00");
    visitAt(mock, 1, "14:00", "15:00", id(2, 1));
    await page.setViewportSize({ width, height: 900 });
    for (const [path, ready] of [
      ["/", "Recent calls"],
      [ANITA, "Matching properties"],
    ]) {
      await page.goto(path);
      await expect(page.getByRole("region", { name: ready })).toBeVisible();
      await page.waitForLoadState("networkidle");
      expect(await overflow(page), path).toBeLessThanOrEqual(0);
      const widest = await page.evaluate(() =>
        Math.max(...[...document.querySelectorAll("main *:not(.sr-only)")].map((n) => n.getBoundingClientRect().right)),
      );
      expect(widest, path).toBeLessThanOrEqual(width);
    }
    if (width < 768) return;
    const tabs = page.getByRole("navigation", { name: "Main" }).getByRole("link");
    await expect(tabs).toHaveCount(6);
    const all = await Promise.all([0, 1, 2, 3, 4, 5].map((n) => box(tabs.nth(n))));
    for (let n = 0; n < 6; n += 1) {
      expect(all[n].y).toBe(all[0].y);
      expect(all[n].height).toBeLessThan(45);
      if (n) expect(all[n].x).toBeGreaterThanOrEqual(all[n - 1].x + all[n - 1].width);
    }
    const menu = await box(account(page));
    expect(all[5].x + all[5].width).toBeLessThan(menu.x);
    expect(menu.x + menu.width).toBeLessThanOrEqual(width);
  });
}

test.describe("initials menu", () => {
  test("opens by keyboard, closes on Escape and returns focus", async ({ page }) => {
    await page.goto("/");
    await account(page).focus();
    await page.keyboard.press("Enter");
    await expect(account(page)).toHaveAttribute("aria-expanded", "true");
    await expect(page.getByText("Meera Kapoor")).toBeVisible();
    await page.keyboard.press("Tab");
    await expect(page.getByRole("button", { name: "Sign out" })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("button", { name: "Sign out" })).toHaveCount(0);
    await expect(account(page)).toBeFocused();
  });

  test("opens by mouse, closes on an outside click, and Sign out works", async ({ page, mock }) => {
    await page.goto("/");
    await account(page).click();
    await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
    await page.getByRole("heading", { level: 1 }).click();
    await expect(page.getByRole("button", { name: "Sign out" })).toHaveCount(0);
    await account(page).click();
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL("/login");
    expect(mock.requests("POST", /^\/auth\/logout$/)).toHaveLength(1);
  });
});

test("no animation with reduced motion", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.goto("/");
  await expect(page.getByTestId("curve")).toBeVisible();
  const moving = await page.evaluate(
    () =>
      [...document.querySelectorAll("*")].filter((node) => {
        const style = getComputedStyle(node);
        return style.animationName !== "none" || parseFloat(style.transitionDuration) > 0;
      }).length,
  );
  expect(moving).toBe(0);
});

test("dashboard: date in the organisation's timezone and follow-up counts by their heading", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByText("Monday, 28 December")).toBeVisible();
  await expect(page.getByRole("region", { name: "Follow-ups to do" })).toContainText("2 open, 1 overdue");
});

test("phone: to-dos start within the first one and a half screens", async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto("/");
  const row = page
    .getByRole("region", { name: "Overdue follow-up" })
    .getByRole("button", { name: /Complete ?: Call back Anita Verma/ });
  await expect(row).toBeVisible();
  expect((await row.boundingBox())!.y).toBeLessThan(PHONE.height * 1.5);
});

for (const [name, size] of [
  ["phone bottom bar", PHONE],
  ["top tabs", DESKTOP],
] as const) {
  test(`${name} at ${size.width}px marks the current page`, async ({ page }) => {
    await page.setViewportSize(size);
    await page.goto("/leads");
    const nav = page.getByRole("navigation", { name: "Main" });
    await expect(nav).toHaveCount(1);
    await expect(nav.getByRole("link", { name: "Leads" })).toHaveAttribute("aria-current", "page");
    await expect(nav.locator("[aria-current]")).toHaveCount(1);
    for (const label of ["Dashboard", "Leads", "Calls", "Properties", "Visits"]) {
      const box = (await nav.getByRole("link", { name: label }).boundingBox())!;
      if (size === PHONE) {
        expect(box.height).toBeGreaterThanOrEqual(48);
        expect(box.y + box.height).toBeCloseTo(size.height, 0);
      } else {
        expect(box.y + box.height).toBeLessThanOrEqual(80);
      }
    }
    await nav.getByRole("link", { name: "Visits" }).click();
    await expect(nav.getByRole("link", { name: "Visits" })).toHaveAttribute("aria-current", "page");
  });

  for (const role of ["admin", "sales"] as const) {
    test(`Settings for ${role} at ${size.width}px`, async ({ page, mock }) => {
      mock.role = role;
      await page.setViewportSize(size);
      await page.goto("/");
      await expect(page.getByRole("heading", { level: 1, name: "Monday, 28 December" })).toBeVisible();
      // On a phone Settings is in the initials menu.
      if (size === PHONE) await account(page).click();
      const link = page.getByRole("link", { name: "Settings" });
      if (role === "sales") return expect(link).toHaveCount(0);
      await link.click();
      await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
      if (size === PHONE) await account(page).click();
      await expect(page.getByRole("link", { name: "Settings" })).toHaveAttribute("aria-current", "page");
    });
  }
}

test("the public form never shows the product name", async ({ page }) => {
  await page.goto(`/enquire/${FORM_KEY}`);
  await expect(page.getByRole("heading", { level: 1, name: "Aravalli Homes" })).toBeVisible();
  await expect(page.locator("body")).not.toContainText(PRODUCT_NAME);
  await expect(page).not.toHaveTitle(new RegExp(PRODUCT_NAME));
});

test("lead header: what they want, and Call dials the lead", async ({ page }) => {
  await page.goto(ANITA);
  await expect(
    page.getByText("3 BHK apartment in Sector 65, Gurugram, ₹90 lakh to ₹1.25 crore"),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Call", exact: true })).toHaveAttribute("href", "tel:+919800000101");
  await expect(page.getByRole("button", { name: "Book visit", exact: true })).toBeVisible();
});

for (const size of [PHONE, DESKTOP]) {
  test(`do-not-contact offers no call or booking at ${size.width}px`, async ({ page, mock }) => {
    mock.leads[0].status = "do_not_contact";
    mock.leads[0].do_not_contact_at = "2026-12-28T09:00:00+05:30";
    await page.setViewportSize(size);
    await page.goto(ANITA);
    await expect(page.getByRole("note")).toContainText("asked not to be contacted");
    await expect(page.getByRole("heading", { name: "Palm Heights, Sohna Road" })).toHaveCount(0);
    await expect(page.getByText("Palm Heights, Sohna Road")).toBeVisible();
    await expect(page.getByRole("link", { name: "Call", exact: true })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /Book visit/ })).toHaveCount(0);
    await expect(page.locator('a[href^="tel:"]')).toHaveCount(0);
  });
}

test("what they want: known fields, then what is still to find out", async ({ page, mock }) => {
  Object.assign(mock.leads[0], { locality: null, purpose: null, timeline: null });
  await page.goto(ANITA);
  const wants = page.getByRole("region", { name: "What they want" });
  await expect(wants.getByText("Still to find out: locality, purpose, timeline")).toBeVisible();
  await expect(wants.getByRole("term").filter({ hasText: "Locality" })).toHaveCount(0);
  await expect(wants.getByRole("term").filter({ hasText: "City" })).toHaveCount(1);
});

test("what they want: nothing known lists everything to ask", async ({ page }) => {
  await page.goto(`/leads/${id(2, 4)}`);
  await expect(
    page.getByText("Still to find out: city, locality, property type, BHK, budget, purpose, timeline"),
  ).toBeVisible();
});

/** Adds a newer call for Anita, with the given summary. */
function newerCall(mock: MockApi, summary: (typeof mock.calls)[number]["summary"]) {
  mock.calls.push({ ...mock.calls[0], id: id(5, 9), started_at: "2026-12-28T09:00:00+05:30", summary });
}

const latest = (page: Page) => page.getByRole("article", { name: "Latest call" });

test("the newest call is shown open, older ones as rows", async ({ page, mock }) => {
  newerCall(mock, { ...doneSummary(), text: "Newest words.", next_step: "Send the floor plan.", interest: "warm" });
  await page.goto(ANITA);
  await expect(latest(page)).toContainText("Newest words.");
  await expect(latest(page)).toContainText("Next step: Send the floor plan.");
  await expect(latest(page)).toContainText("Warm");
  await expect(latest(page).getByRole("link")).toHaveAttribute("href", `/calls/${id(5, 9)}`);
  const calls = page.getByRole("region", { name: "Calls", exact: true });
  await expect(calls.getByRole("listitem")).toHaveCount(1);
  await expect(calls.getByRole("listitem")).toContainText("Anita is looking for");
});

for (const [status, shown] of [
  ["pending", "Summary is being written…"],
  ["failed", "Summary failed. Open the call to retry."],
  ["skipped", "No summary for this call"],
  ["missing", "No summary"],
] as const) {
  test(`the newest call is shown open when its summary is ${status}`, async ({ page, mock }) => {
    newerCall(
      mock,
      status === "missing"
        ? null
        : { ...doneSummary(), status, text: null, interest: null, next_step: null },
    );
    await page.goto(ANITA);
    await expect(latest(page)).toContainText(shown);
    await expect(latest(page)).not.toContainText("Next step");
    await expect(latest(page).getByRole("link")).toHaveAttribute("href", `/calls/${id(5, 9)}`);
  });
}

test("long names and Hindi text do not overflow at 375px", async ({ page, mock }) => {
  const long = "Venkatanarasimharajuvaripeta".repeat(3);
  const hindi = "श्रीमती लक्ष्मीनारायणप्रसादचतुर्वेदीउपाध्यायबाजपेयीत्रिपाठीमिश्राशुक्लाद्विवेदी";
  Object.assign(mock.leads[0], { name: long, locality: long, timeline: hindi, notes: hindi + long });
  mock.calls[0].customer_name = long;
  mock.calls[0].summary = { ...doneSummary(), text: hindi + long, next_step: long };
  mock.calls.push({ ...mock.calls[0], id: id(5, 9), started_at: "2026-12-20T09:00:00+05:30" });
  mock.followups[0].customer_name = hindi;
  mock.followups[0].reason = long;
  mock.visits[0].property_name = long;
  mock.visits[1].property_name = long;
  mock.properties[0].name = long;
  await page.setViewportSize(PHONE);
  for (const [path, ready] of [
    ["/", "Upcoming visits"],
    [ANITA, "Matching properties"],
  ]) {
    await page.goto(path);
    await expect(page.getByRole("region", { name: ready })).toContainText(long);
    await page.waitForLoadState("networkidle");
    expect(await overflow(page), path).toBeLessThanOrEqual(0);
    // Wide content must not be hidden by clipping either.
    const widest = await page.evaluate(() =>
      Math.max(...[...document.querySelectorAll("main *:not(.sr-only)")].map((n) => n.getBoundingClientRect().right)),
    );
    expect(widest, path).toBeLessThanOrEqual(PHONE.width);
  }
});

test("phone: the bars never cover a focused control or the end of the page", async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto(ANITA);
  await expect(page.getByText("Palm Heights, Sohna Road")).toBeVisible();
  await page.waitForLoadState("networkidle");
  const actions = page.locator("[data-actionbar]");
  const bar = (await actions.boundingBox())!;
  const tabs = (await page.getByRole("navigation", { name: "Main" }).boundingBox())!;
  expect(bar.y + bar.height).toBeCloseTo(tabs.y, 0);

  let covered = 0;
  for (let step = 0; step < 60; step += 1) {
    await page.keyboard.press("Tab");
    covered += await page.evaluate((limit) => {
      const node = document.activeElement!;
      if (node === document.body || node.closest("[data-actionbar], [data-tabbar]")) return 0;
      return node.getBoundingClientRect().bottom > limit + 1 ? 1 : 0;
    }, bar.y);
  }
  expect(covered).toBe(0);

  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  const end = await page.getByRole("region", { name: "Timeline" }).boundingBox();
  expect(end!.y + end!.height).toBeLessThanOrEqual(bar.y);
});
