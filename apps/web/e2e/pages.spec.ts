import type { Locator, Page } from "@playwright/test";
import { PRODUCT_NAME } from "../src/lib/brand";
import { FORM_KEY, id } from "./fixtures";
import { expect, type MockApi, test } from "./mock";

const CALL = `/calls/${id(5, 1)}`;
const PALM = `/properties/${id(4, 2)}`;
const PHONE = { width: 375, height: 812 };
const DESKTOP = { width: 1440, height: 900 };

const box = async (locator: Locator) => (await locator.boundingBox())!;
const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const settled = async (page: Page) => {
  await page.waitForLoadState("networkidle");
  await expect(page.getByRole("status").filter({ hasText: /^Loading/ })).toHaveCount(0);
};

/** A click near the far bottom corner of a row, well away from its link's own words. */
async function clickCorner(row: Locator) {
  const { width, height } = await box(row);
  await row.click({ position: { x: width - 8, y: height - 8 } });
}

test.describe("leads", () => {
  const rows = (page: Page) => page.getByRole("list", { name: "Leads" }).getByRole("listitem");
  const stage = (page: Page, name: string) =>
    page.getByRole("group", { name: "Stage" }).getByRole("button", { name, exact: true });

  test("the stage filter shows every status and starts from the address", async ({ page, mock }) => {
    await page.goto("/leads?status=visit_scheduled");
    await expect(rows(page)).toHaveCount(1);
    await expect(rows(page)).toContainText("Sanjay Malhotra");
    await expect(page.getByRole("group", { name: "Stage" }).getByRole("button")).toHaveText([
      "All stages",
      "New",
      "Contacted",
      "Qualified",
      "Visit scheduled",
      "Nurturing",
      "Converted",
      "Lost",
      "Do not contact",
    ]);
    await expect(stage(page, "Visit scheduled")).toHaveAttribute("aria-pressed", "true");
    expect(mock.requests("GET", /^\/leads$/)[0].search.get("status")).toBe("visit_scheduled");

    await stage(page, "All stages").click();
    await expect(rows(page)).toHaveCount(4);
    await stage(page, "Lost").click();
    await expect(page.getByText("No leads match.")).toBeVisible();
  });

  test("an unknown status in the address is ignored", async ({ page }) => {
    await page.goto("/leads?status=nonsense");
    await expect(rows(page)).toHaveCount(4);
    await expect(stage(page, "All stages")).toHaveAttribute("aria-pressed", "true");
  });

  test("a row says who, what, where they stand, whose and when", async ({ page }) => {
    await page.goto("/leads");
    const anita = rows(page).filter({ hasText: "Anita Verma" });
    await expect(anita).toContainText("+919800000101");
    await expect(anita).toContainText("3 BHK apartment in Sector 65, Gurugram, ₹90 lakh to ₹1.25 crore");
    await expect(anita).toContainText("Qualified");
    await expect(anita).toContainText("Hot");
    await expect(anita).toContainText("Owner: Rohit Sharma");
    // Her last call, 27 Dec 6:32 pm, is older than the lead's last change at 6:40.
    await expect(anita).toContainText("Last activity: Yesterday, 6:40 pm");
    await expect(rows(page).filter({ hasText: "+919800000104" })).toContainText("Requirement not known yet");
    // Nothing to click inside the row but its one link.
    await expect(anita.getByRole("link")).toHaveCount(1);
    await expect(anita.locator("a a, a button")).toHaveCount(0);
  });

  test("the whole row opens the lead", async ({ page }) => {
    await page.goto("/leads");
    await expect(rows(page)).toHaveCount(4);
    await clickCorner(rows(page).first());
    await expect(page).toHaveURL(`/leads/${id(2, 1)}`);
  });
});

test.describe("calls", () => {
  const day = (page: Page, name: string) => page.getByRole("region", { name });

  test("calls sit under the day they were made on the organisation's clock", async ({ page, mock }) => {
    // 00:30 in India is still the 27th in New York, where this browser is.
    mock.calls[0].started_at = "2026-12-27T19:00:00Z";
    mock.calls[0].ended_at = "2026-12-27T19:07:00Z";
    await page.goto("/calls");
    await expect(page.getByRole("heading", { level: 2 })).toHaveText([
      "Monday, 28 December",
      "Sunday, 27 December",
      "Saturday, 26 December",
    ]);
    const today = day(page, "Monday, 28 December");
    await expect(today.getByText("Today", { exact: true })).toBeVisible();
    await expect(today.getByRole("listitem")).toContainText("12:30 am · Inbound · 7 min");
    await expect(today.getByRole("listitem")).toContainText("Hot");
    await expect(day(page, "Sunday, 27 December").getByText("Yesterday", { exact: true })).toBeVisible();
    await expect(day(page, "Sunday, 27 December").getByRole("listitem")).toContainText("प्रिया सिंह");
  });

  test("the whole row opens the call", async ({ page }) => {
    await page.goto("/calls");
    const row = day(page, "Saturday, 26 December").getByRole("listitem");
    await expect(row.getByRole("link")).toHaveCount(1);
    await clickCorner(row);
    await expect(page).toHaveURL(`/calls/${id(5, 3)}`);
  });
});

test.describe("call page", () => {
  /** Ten seconds of silence, long enough to have places to jump to. */
  function longWav(): Buffer {
    const data = 160_000;
    const buffer = Buffer.alloc(44 + data);
    buffer.write("RIFF", 0);
    buffer.writeUInt32LE(36 + data, 4);
    buffer.write("WAVEfmt ", 8);
    buffer.writeUInt32LE(16, 16);
    buffer.writeUInt16LE(1, 20);
    buffer.writeUInt16LE(1, 22);
    buffer.writeUInt32LE(8000, 24);
    buffer.writeUInt32LE(16000, 28);
    buffer.writeUInt16LE(2, 32);
    buffer.writeUInt16LE(16, 34);
    buffer.write("data", 36);
    buffer.writeUInt32LE(data, 40);
    return buffer;
  }

  test("a timestamp moves the playing recording", async ({ page, mock }) => {
    // Seeking needs byte ranges, which the real server answers.
    await page.route(/\/recording$/, (route) => {
      const body = longWav();
      const from = Number(/bytes=(\d+)-/.exec(route.request().headers().range ?? "")?.[1] ?? 0);
      return route.fulfill({
        status: 206,
        contentType: "audio/wav",
        headers: {
          "Accept-Ranges": "bytes",
          "Content-Range": `bytes ${from}-${body.length - 1}/${body.length}`,
        },
        body: body.subarray(from),
      });
    });
    mock.calls[0].transcript = mock.calls[0].transcript.map((turn, n) => ({ ...turn, start_ms: n * 1000 }));
    await page.goto(CALL);
    await page.getByRole("button", { name: "Play recording" }).click();
    const player = page.getByLabel("Call recording");
    const position = () => player.evaluate((a: HTMLAudioElement) => a.currentTime);
    await expect.poll(() => player.evaluate((a: HTMLAudioElement) => a.readyState)).toBeGreaterThan(0);
    await page.getByRole("button", { name: "Play from 00:07" }).click();
    await expect.poll(position).toBeGreaterThanOrEqual(7);
    await page.getByRole("button", { name: "Play from 00:02" }).click();
    await expect.poll(position).toBeLessThan(5);
  });

  test("the two speakers are named and sit on different sides", async ({ page }) => {
    await page.goto(CALL);
    const agent = page.locator("#turn-0");
    const caller = page.locator("#turn-1");
    await expect(agent).toContainText("AI agent");
    await expect(caller).toContainText("Anita Verma");
    expect((await box(agent)).x).toBeGreaterThan((await box(caller)).x);
    await expect(page.getByRole("link", { name: "Open lead" })).toHaveAttribute("href", `/leads/${id(2, 1)}`);
  });

  test("a lost connection is said plainly; technical detail is folded", async ({ page, mock }) => {
    Object.assign(mock.calls[2], { end_reason: "lost", metrics: { errors: ["provider closed"], turns: 3 } });
    await page.goto(`/calls/${id(5, 3)}`);
    await expect(page.getByRole("note")).toHaveText("The connection to the server was lost during this call.");
    await expect(page.locator("main header").getByText("Failed", { exact: true })).toBeVisible();
    await expect(page.getByText("This call has no recording.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Retry" })).toBeVisible();
    await expect(page.getByText("provider closed")).toBeHidden();
    await page.getByText("Technical details").click();
    await expect(page.getByText("provider closed")).toBeVisible();
  });

  test("any other end has no such note, and a call in progress says so", async ({ page, mock }) => {
    Object.assign(mock.calls[0], { status: "in_progress", end_reason: null, ended_at: null, has_recording: false });
    await page.goto(CALL);
    await expect(page.getByText("In progress").first()).toBeVisible();
    await expect(page.getByRole("note")).toHaveCount(0);
  });

  for (const size of [PHONE, { width: 900, height: 800 }, DESKTOP]) {
    test(`the player stays in reach at the end of the transcript at ${size.width}px`, async ({ page }) => {
      await page.setViewportSize(size);
      await page.goto(CALL);
      await settled(page);
      await page.locator("#turn-7").evaluate((n) => n.scrollIntoView({ block: "center" }));
      const play = page.getByRole("button", { name: "Play recording" });
      await expect(play).toBeInViewport({ ratio: 1 });
      await play.click();
      await expect(page.getByLabel("Call recording")).toBeInViewport({ ratio: 1 });
    });
  }
});

test.describe("visits", () => {
  const tiles = (page: Page) => page.getByRole("list", { name: "Seven days" }).getByRole("listitem");

  test("seven day tiles with their counts, today marked", async ({ page, mock }) => {
    // 00:30 on the 30th in India; still the 29th by UTC.
    mock.visits.push({ ...mock.visits[0], id: id(6, 9), reference: "V-4891", starts_at: "2026-12-29T19:00:00Z", ends_at: "2026-12-29T20:00:00Z" });
    mock.visits.push({ ...mock.visits[1], id: id(6, 8), reference: "V-4881", status: "cancelled" });
    await page.goto("/visits");
    await expect(tiles(page)).toHaveText([
      /^Today.*28 Dec1\s*visit$/,
      /^Tue.*29 Dec1\s*visit$/,
      /^Wed.*30 Dec1\s*visit$/,
      /^Thu.*31 Dec1\s*visit$/,
      /^Fri.*1 Jan0\s*visits$/,
      /^Sat.*2 Jan0\s*visits$/,
      /^Sun.*3 Jan0\s*visits$/,
    ]);
    await expect(page.getByRole("heading", { level: 2 })).toHaveText([
      "Monday, 28 December",
      "Tuesday, 29 December",
      "Wednesday, 30 December",
      "Thursday, 31 December",
    ]);
    await expect(tiles(page).nth(1).getByRole("link")).toHaveAttribute("href", "#day-2026-12-29");
    await expect(tiles(page).nth(4).getByRole("link")).toHaveCount(0);
  });

  test("a visit shows its time, who, where, with whom and its state", async ({ page }) => {
    await page.goto("/visits");
    const row = page.locator("#day-2026-12-29").getByRole("listitem");
    await expect(row).toContainText("11:00 am");
    await expect(row.getByRole("link", { name: "Sanjay Malhotra" })).toHaveAttribute("href", `/leads/${id(2, 2)}`);
    await expect(row).toContainText("Palm Heights");
    await expect(row).toContainText("With Rohit Sharma · V-4811");
    await expect(row).toContainText("Booked");
  });
});

test.describe("properties", () => {
  test("import opens in a dialog from its own button", async ({ page }) => {
    await page.goto("/properties");
    await expect(page.getByLabel("CSV file")).toHaveCount(0);
    await page.getByRole("button", { name: "Import CSV" }).click();
    const dialog = page.getByRole("dialog", { name: "Import from CSV" });
    await expect(dialog.getByLabel("CSV file")).toBeVisible();
    await dialog.getByRole("button", { name: "Close" }).click();
    await expect(dialog).toHaveCount(0);
  });

  test("phone: the two filters share a row", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await page.goto("/properties");
    const [a, b] = [await box(page.getByLabel("Published")), await box(page.getByLabel("Availability"))];
    expect(a.y).toBe(b.y);
    expect(b.x).toBeGreaterThan(a.x + a.width);
  });

  test("the whole card opens the property, and the reference stays on one line", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await page.goto("/properties");
    const card = page.getByRole("list", { name: "Properties" }).getByRole("listitem").nth(1);
    const ref = card.getByText("AH-102", { exact: true });
    expect(await ref.evaluate((n) => n.getClientRects().length)).toBe(1);
    expect((await box(ref)).height).toBeLessThan(24);
    await expect(card.getByRole("button")).toHaveCount(0);
    await clickCorner(card);
    await expect(page).toHaveURL(PALM);
  });

  test("the drawing label is top left", async ({ page }) => {
    await page.goto("/properties");
    const card = page.getByRole("list", { name: "Properties" }).getByRole("listitem").first();
    const picture = await box(card.getByRole("img"));
    const label = await box(card.getByText("Drawing", { exact: true }));
    expect(label.x - picture.x).toBeLessThan(16);
    expect(label.y - picture.y).toBeLessThan(16);
  });

  const region = (page: Page, name: string) => page.getByRole("region", { name, exact: true });

  test("phone: photos, then details, floor plan and managing", async ({ page }) => {
    await page.setViewportSize(PHONE);
    await page.goto(`/properties/${id(4, 1)}`);
    await settled(page);
    let last = 0;
    for (const name of ["Photos", "Details", "Floor plan", "Manage listing", "Manage images"]) {
      const { y } = await box(region(page, name));
      expect(y, name).toBeGreaterThan(last);
      last = y;
    }
  });

  test("desktop: the gallery fills its card at 4:3, details beside it", async ({ page }) => {
    await page.setViewportSize(DESKTOP);
    await page.goto(PALM);
    await settled(page);
    const card = await box(region(page, "Photos"));
    const frame = await box(page.getByTestId("gallery-frame"));
    expect(card.width - frame.width).toBeLessThan(50);
    expect(frame.width / frame.height).toBeCloseTo(4 / 3, 1);
    expect((await box(region(page, "Details"))).x).toBeGreaterThan(card.x + card.width);
  });
});

test.describe("settings", () => {
  const nav = (page: Page) => page.getByRole("navigation", { name: "Settings sections" });

  for (const width of [1024, 1440]) {
    test(`a sticky side column and two columns of sections at ${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 800 });
      await page.goto("/settings");
      await expect(page.getByRole("list", { name: "Staff" })).toBeVisible();
      await settled(page);
      const side = await box(nav(page));
      const agent = await box(page.getByRole("region", { name: "Agent", exact: true }));
      const staff = await box(page.getByRole("region", { name: "Staff" }));
      expect(agent.x).toBeGreaterThan(side.x + side.width);
      // The sections reach the right edge: no empty half.
      expect(staff.x).toBeGreaterThan(agent.x + agent.width);
      expect(width - (staff.x + staff.width)).toBeLessThan(60);
      await page.evaluate(() => window.scrollTo(0, 600));
      await expect(nav(page)).toBeInViewport({ ratio: 1 });
    });
  }

  test("below 1024px the links are one row above the sections", async ({ page }) => {
    await page.setViewportSize({ width: 768, height: 900 });
    await page.goto("/settings");
    const links = await Promise.all([0, 1, 2, 3].map((n) => box(nav(page).getByRole("link").nth(n))));
    expect(new Set(links.map((l) => l.y)).size).toBe(1);
  });
});

test.describe("login, enquiry and not found", () => {
  test("login: two parts side by side, one column on phones", async ({ page, mock }) => {
    mock.signedIn = false;
    await page.setViewportSize(DESKTOP);
    await page.goto("/login");
    const line = page.getByText("Your calls, leads and site visits, in one place.");
    const heading = page.getByRole("heading", { level: 1, name: "Sign in" });
    expect((await box(heading)).x).toBeGreaterThan((await box(line)).x + (await box(line)).width);
    await page.setViewportSize(PHONE);
    expect((await box(heading)).y).toBeGreaterThan((await box(line)).y);
    expect(await overflow(page)).toBeLessThanOrEqual(0);
  });

  test("not found offers the way back and names no product", async ({ page }) => {
    await page.goto(`/enquire/${FORM_KEY}/nothing`);
    await expect(page.getByRole("heading", { level: 1, name: "Page not found" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Go to the start page" })).toHaveAttribute("href", "/");
    await expect(page.locator("body")).not.toContainText(PRODUCT_NAME);
  });
});

const LONG = "Venkatanarasimharajuvaripeta".repeat(3);
const HINDI = "श्रीमती लक्ष्मीनारायणप्रसादचतुर्वेदीउपाध्याय";

function stretch(mock: MockApi) {
  mock.leads[0].name = LONG;
  mock.leads[2].name = HINDI;
  mock.leads[0].locality = HINDI;
  mock.calls[0].customer_name = LONG;
  mock.calls[1].customer_name = HINDI;
  mock.calls[0].transcript[1].text = LONG;
  mock.visits[0].property_name = LONG;
  mock.visits[0].assigned_user_name = HINDI;
  mock.properties[0].name = LONG;
  mock.properties[0].external_ref = LONG;
  mock.settings.forms[0].name = LONG;
}

for (const width of [375, 768, 1440]) {
  test(`long names and Hindi fit on every screen at ${width}px`, async ({ page, mock }) => {
    stretch(mock);
    await page.setViewportSize({ width, height: 900 });
    for (const path of [
      "/leads",
      "/calls",
      CALL,
      "/visits",
      "/properties",
      `/properties/${id(4, 1)}`,
      "/settings",
      "/login",
      `/enquire/${FORM_KEY}`,
      "/nowhere",
    ]) {
      await page.goto(path);
      await settled(page);
      expect(await overflow(page), path).toBeLessThanOrEqual(0);
      const widest = await page.evaluate(() =>
        Math.max(...[...document.querySelectorAll("main *:not(.sr-only):not([data-scrolls] *)")].map((n) => n.getBoundingClientRect().right)),
      );
      expect(widest, path).toBeLessThanOrEqual(width);
    }
  });
}

for (const [path, list] of [
  ["/leads", "Leads"],
  ["/properties", "Properties"],
]) {
  test(`keyboard focus rings the whole row on ${path}, and Enter opens it`, async ({ page }) => {
    await page.goto(path);
    const link = page.getByRole("list", { name: list }).getByRole("listitem").first().getByRole("link");
    await expect(link).toBeVisible();
    for (let n = 0; n < 30 && !(await link.evaluate((a) => a === document.activeElement)); n += 1) {
      await page.keyboard.press("Tab");
    }
    await expect(link).toBeFocused();
    expect(await link.evaluate((a) => getComputedStyle(a, "::after").outlineStyle)).toBe("solid");
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(new RegExp(`${path}/`));
  });
}
