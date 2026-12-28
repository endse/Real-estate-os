import type { Page, WebSocketRoute } from "@playwright/test";
import { doneSummary, id, image } from "./fixtures";
import { expect, type MockApi, test } from "./mock";

// Chromium's own pretend microphone, already allowed.
test.use({
  launchOptions: { args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"] },
  permissions: ["microphone"],
});

const GREEN = `/properties/${id(4, 1)}`;
const PALM = `/properties/${id(4, 2)}`;

const body = (mock: MockApi, method: string, path: RegExp, n = 0) =>
  JSON.parse(mock.requests(method, path)[n].body!);

const overflow = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

const png = (name: string, bytes = 100) => ({ name, mimeType: "image/png", buffer: Buffer.alloc(bytes) });

test.describe("properties", () => {
  test("cards show the front image, badges, and a placeholder without one", async ({ page }) => {
    await page.goto("/properties");
    const cards = page.getByRole("list", { name: "Properties" }).getByRole("listitem");
    await expect(cards).toHaveCount(4);
    const first = cards.nth(0).getByRole("img");
    await expect(first).toHaveAttribute("src", `/api/property-images/${id(9, 1)}?size=thumb`);
    await expect(first).toHaveAttribute("loading", "lazy");
    await expect(first).toHaveAttribute("width", "480");
    await expect(first).toHaveAttribute("alt", "Drawing, photo of Green Valley Residency");
    await expect(cards.nth(0).getByText("Demo", { exact: true })).toBeVisible();
    await expect(cards.nth(0).getByText("Drawing", { exact: true })).toBeVisible();
    await expect(cards.nth(1).getByText("Demo", { exact: true })).toHaveCount(0);
    await expect(cards.nth(3).getByRole("img", { name: "No image of Lake View Towers" })).toBeVisible();
    await cards.nth(1).click({ position: { x: 20, y: 20 } });
    await expect(page).toHaveURL(PALM);
    await expect(page.getByRole("heading", { level: 1, name: "Palm Heights" })).toBeVisible();
  });

  test("adding: price in words, checks, server message, then the new page", async ({ page, mock }) => {
    await page.goto("/properties");
    await page.getByRole("button", { name: "Add property" }).click();
    const dialog = page.getByRole("dialog", { name: "Add property" });
    await dialog.getByRole("button", { name: "Save property" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("Enter a reference.");
    await dialog.getByLabel("Reference").fill("AH-200");
    await dialog.getByLabel("Name").fill("Sun Court");
    await dialog.getByLabel("City").fill("Noida");
    await dialog.getByLabel("Locality").fill("Sector 150");
    await dialog.getByLabel("Price").fill("9000000");
    await expect(dialog.getByText("That is ₹90 lakh")).toBeVisible();
    mock.propertyError = "That reference is already used.";
    await dialog.getByRole("button", { name: "Save property" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("That reference is already used.");
    mock.propertyError = "";
    await dialog.getByRole("button", { name: "Save property" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Sun Court" })).toBeVisible();
    expect(body(mock, "POST", /^\/properties$/, 1)).toEqual({
      external_ref: "AH-200",
      name: "Sun Court",
      city: "Noida",
      locality: "Sector 150",
      property_type: "apartment",
      price_inr: 9_000_000,
      purposes: ["live_in", "investment"],
    });
  });

  test("editing sends only what changed and warns about a new price", async ({ page, mock }) => {
    await page.goto(GREEN);
    await page.getByRole("button", { name: "Edit details" }).click();
    const dialog = page.getByRole("dialog", { name: "Edit property" });
    await expect(dialog.getByRole("note")).toHaveCount(0);
    await dialog.getByLabel("Price").fill("1.2 crore");
    await expect(dialog.getByText("That is ₹1.2 crore")).toBeVisible();
    await expect(dialog.getByRole("note")).toContainText("must be verified again");
    await dialog.getByLabel("Possession").fill("");
    mock.propertyError = "locality: String should have at most 80 characters";
    await dialog.getByRole("button", { name: "Save changes" }).click();
    await expect(dialog.getByRole("alert")).toContainText("locality: String should have");
    mock.propertyError = "";
    await dialog.getByRole("button", { name: "Save changes" }).click();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByText("Price never verified")).toBeVisible();
    expect(body(mock, "PATCH", /details/, 1)).toEqual({ price_inr: 12_000_000, possession: null });
  });

  test("unpublishing and selling out ask first", async ({ page, mock }) => {
    await page.goto(GREEN);
    await page.getByRole("button", { name: /^Mark sold out/ }).click();
    expect(mock.requests("PATCH", /properties/)).toHaveLength(0);
    await page.getByRole("button", { name: "Yes, it is sold out" }).click();
    await expect(page.getByRole("button", { name: /^Mark available/ })).toBeVisible();
    await page.getByRole("button", { name: /^Unpublish/ }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Close" }).click();
    expect(mock.requests("PATCH", /properties/)).toHaveLength(1);
  });

  test("one failed file does not stop the others, and bad files are not sent", async ({ page, mock }) => {
    mock.badUploads = ["broken.png"];
    await page.goto(PALM);
    await page.getByLabel("Image files").setInputFiles([
      png("a.png"),
      png("broken.png"),
      { name: "notes.gif", mimeType: "image/gif", buffer: Buffer.alloc(10) },
      png("huge.png", 8 * 1024 * 1024 + 1),
      png("b.png"),
    ]);
    await page.getByLabel("Kind").selectOption("floor_plan");
    await page.getByLabel("Caption (optional)").fill("Ground floor");
    await page.getByRole("button", { name: "Upload", exact: true }).click();
    const results = page.getByRole("list", { name: "Upload results" }).getByRole("listitem");
    await expect(results).toHaveText([
      "a.png: Added",
      "broken.png: Failed. That file is not an image.",
      "notes.gif: Failed. Not a JPEG, PNG or WebP image.",
      "huge.png: Failed. Larger than 8 MB.",
      "b.png: Added",
    ]);
    const sent = mock.requests("POST", /images/);
    expect(sent).toHaveLength(3);
    expect(sent[0].body).toContain('name="kind"\r\n\r\nfloor_plan');
    expect(sent[0].body).toContain('name="caption"\r\n\r\nGround floor');
    await expect(page.getByRole("list", { name: "Images in order" }).getByRole("listitem")).toHaveCount(3);
  });

  test("ordering by keyboard keeps focus, and delete asks first", async ({ page, mock }) => {
    mock.properties[1].images = [image(1, { caption: "One" }), image(2, { caption: "Two" }), image(3, { caption: "Three" })];
    await page.goto(PALM);
    const rows = page.getByRole("list", { name: "Images in order" }).getByRole("listitem");
    const later = rows.nth(0).getByRole("button", { name: /^Move later/ });
    await later.focus();
    await page.keyboard.press("Enter");
    await expect(rows.nth(1)).toContainText("One");
    await expect(rows.nth(1).getByRole("button", { name: /^Move later/ })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(rows.nth(2)).toContainText("One");
    await expect(rows.nth(2).getByRole("button", { name: /^Move later/ })).toBeFocused();
    await page.keyboard.press("Enter");
    expect(mock.requests("PATCH", /images/)).toHaveLength(2);
    expect(body(mock, "PATCH", /images/, 1)).toEqual({ order: [id(9, 2), id(9, 3), id(9, 1)] });

    await rows.nth(0).getByRole("button", { name: /^Delete/ }).click();
    expect(mock.requests("DELETE", /property-images/)).toHaveLength(0);
    await page.getByRole("button", { name: "Yes, delete" }).click();
    await expect(rows).toHaveCount(2);
    expect(mock.requests("DELETE", /property-images/)[0].path).toBe(`/property-images/${id(9, 2)}`);
  });

  test("the gallery works by buttons, arrow keys, thumbnails and swipe", async ({ page, mock }) => {
    mock.properties[1].images = [
      image(1, { caption: "Front" }),
      image(2, { caption: "Lobby" }),
      image(3, { caption: "Garden" }),
      image(4, { kind: "floor_plan" }),
    ];
    await page.goto(PALM);
    const gallery = page.getByRole("group", { name: "Photos of Palm Heights" });
    const frame = page.getByTestId("gallery-frame");
    const shown = frame.getByRole("img");
    await expect(shown).toHaveAttribute("alt", "Photo of Palm Heights: Front");
    await gallery.getByRole("button", { name: "Next photo" }).click();
    await expect(shown).toHaveAttribute("alt", /Lobby/);
    await frame.focus();
    await page.keyboard.press("ArrowRight");
    await expect(shown).toHaveAttribute("alt", /Garden/);
    await page.keyboard.press("ArrowRight");
    await expect(shown).toHaveAttribute("alt", /Front/);
    await gallery.getByRole("button", { name: "Show photo 3" }).click();
    await expect(gallery.getByText("3 of 3")).toBeVisible();
    const at = (await frame.boundingBox())!;
    await page.mouse.move(at.x + 50, at.y + 50);
    await page.mouse.down();
    await page.mouse.move(at.x + 250, at.y + 55);
    await page.mouse.up();
    await expect(shown).toHaveAttribute("alt", /Lobby/);
    await expect(page.getByRole("region", { name: "Floor plan" }).getByRole("img")).toHaveAttribute(
      "src",
      `/api/property-images/${id(9, 4)}?size=full`,
    );
  });

  test("sales users see a property but no admin actions", async ({ page, mock }) => {
    mock.role = "sales";
    await page.goto("/properties");
    await expect(page.getByRole("heading", { name: "Palm Heights" })).toBeVisible();
    await expect(page.getByRole("button", { name: /Add property|Publish|Verify|Mark / })).toHaveCount(0);
    await page.goto(GREEN);
    await expect(page.getByRole("region", { name: "Details" })).toContainText("AH-101");
    await expect(page.getByRole("button", { name: /Edit|Publish|Verify|Mark |Delete|Move|Upload/ })).toHaveCount(0);
    await expect(page.getByLabel("Image files")).toHaveCount(0);
  });

  test("lead page: matching properties show the image and link to the property", async ({ page }) => {
    await page.goto(`/leads/${id(2, 1)}`);
    const matches = page.getByRole("region", { name: "Matching properties" });
    await expect(matches.getByRole("img").first()).toHaveAttribute("src", /size=thumb/);
    await matches.getByRole("link", { name: "Palm Heights, Sohna Road" }).click();
    await expect(page).toHaveURL(PALM);
  });
});

test.describe("settings and passwords", () => {
  test("four sections, and the agent saves only what changed", async ({ page, mock }) => {
    await page.goto("/settings");
    const nav = page.getByRole("navigation", { name: "Settings sections" });
    await expect(nav.getByRole("link")).toHaveText(["Agent", "Callbacks", "Enquiry forms", "Staff"]);
    await nav.getByRole("link", { name: "Staff" }).click();
    await expect(page.getByRole("region", { name: "Staff" })).toBeInViewport();
    const agent = page.getByRole("region", { name: "Agent", exact: true });
    await agent.getByLabel("Agent name").fill("Asha <1>");
    await agent.getByRole("button", { name: "Save agent" }).click();
    await expect(agent.getByRole("alert")).toContainText("1 to 40 letters");
    await agent.getByLabel("Agent name").fill("आशा");
    await agent.getByLabel("Visit length (minutes)").fill("10");
    await agent.getByRole("button", { name: "Save agent" }).click();
    await expect(agent.getByRole("alert")).toContainText("from 15 to 240");
    await agent.getByLabel("Visit length (minutes)").fill("45");
    await agent.getByRole("button", { name: "Save agent" }).click();
    await expect(agent.getByText("It applies from the next call.")).toBeVisible();
    expect(body(mock, "PATCH", /org-settings/)).toEqual({ agent_name: "आशा", visit_minutes: 45 });
  });

  test("staff: add, deactivate with confirmation, reset; never yourself", async ({ page, mock }) => {
    await page.goto("/settings");
    const staff = page.getByRole("region", { name: "Staff" });
    const rows = staff.getByRole("list", { name: "Staff" }).getByRole("listitem");
    await expect(rows.filter({ hasText: "Meera Kapoor" }).getByRole("button")).toHaveCount(0);

    await staff.getByLabel("Name").fill("Kabir Das");
    await staff.getByLabel("Email").fill("kabir@example.test");
    await staff.getByLabel("Password").fill("short");
    await staff.getByRole("button", { name: "Add person" }).click();
    await expect(staff.getByRole("alert")).toHaveText("At least 12 characters.");
    await staff.getByLabel("Password").fill("a long enough secret");
    await staff.getByLabel("Takes visits").uncheck();
    await staff.getByRole("button", { name: "Add person" }).click();
    await expect(rows.filter({ hasText: "Kabir Das" })).toBeVisible();
    await expect(staff.getByLabel("Password")).toHaveValue("");
    expect(body(mock, "POST", /^\/users$/)).toEqual({
      full_name: "Kabir Das",
      email: "kabir@example.test",
      role: "sales",
      password: "a long enough secret",
      takes_visits: false,
    });

    await staff.getByRole("button", { name: /Deactivate ?: Rohit Sharma/ }).click();
    expect(mock.requests("PATCH", /users/)).toHaveLength(0);
    await page.getByRole("button", { name: "Yes, deactivate" }).click();
    await expect(rows.filter({ hasText: "Rohit Sharma" })).toContainText("Deactivated");

    await staff.getByRole("button", { name: /Reset password ?: Rohit Sharma/ }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("New password").fill("another long secret");
    await dialog.getByRole("button", { name: "Set password" }).click();
    await expect(dialog.getByRole("status")).toContainText("signed out everywhere");
    await expect(dialog.locator("input")).toHaveCount(0);
    expect(body(mock, "POST", /password/)).toEqual({ password: "another long secret" });
  });

  test("anyone can change their password; a wrong current one stays signed in", async ({ page, mock }) => {
    mock.role = "sales";
    await page.goto("/leads");
    const account = page.getByRole("button", { name: /^Account:/ });
    await account.click();
    await page.getByRole("button", { name: "Change password" }).click();
    const dialog = page.getByRole("dialog", { name: "Change password" });
    await dialog.getByLabel("Current password").fill("nope");
    await dialog.getByLabel("New password", { exact: true }).fill("a long enough secret");
    await dialog.getByLabel("New password again").fill("something else 123");
    await dialog.getByRole("button", { name: "Save password" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("The two new passwords differ.");
    await dialog.getByLabel("New password again").fill("a long enough secret");
    await dialog.getByRole("button", { name: "Save password" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("The current password is wrong.");
    await expect(page).toHaveURL("/leads");
    await dialog.getByLabel("Current password").fill("correct-password");
    await dialog.getByRole("button", { name: "Save password" }).click();
    await expect(dialog.getByRole("status")).toContainText("Password changed.");
    await expect(dialog.locator("input")).toHaveCount(0);
    await dialog.getByRole("button", { name: "Close" }).click();
    await expect(account).toBeFocused();
  });
});

const LIVE = {
  id: id(5, 7),
  lead_id: id(2, 1),
  lead_name: "Anita Verma",
  direction: "inbound" as const,
  is_test: true,
  started_at: "2026-12-28T10:58:55+05:30",
};

test.describe("on a call now", () => {
  for (const path of ["/", "/calls"]) {
    test(`strip on ${path}: running time, and a call that leaves refreshes the data`, async ({ page, mock }) => {
      await page.clock.install({ time: new Date("2026-12-28T11:00:00+05:30") });
      mock.live = [LIVE, { ...LIVE, id: id(5, 8), lead_id: null, lead_name: null, is_test: false }];
      await page.goto(path);
      const strip = page.getByRole("region", { name: "On a call now" });
      await expect(strip.getByRole("listitem")).toHaveCount(2);
      await expect(strip.getByRole("link", { name: "Anita Verma" })).toHaveAttribute("href", `/calls/${id(5, 7)}`);
      await expect(strip.getByRole("link", { name: "Unknown caller" })).toBeVisible();
      await expect(strip.getByRole("listitem").first().getByText("Test", { exact: true })).toBeVisible();
      const time = strip.getByRole("timer").first();
      const before = await time.textContent();
      await page.clock.runFor(2000);
      await expect(time).not.toHaveText(before!);

      const reads = () => mock.requests("GET", path === "/" ? /^\/dashboard$/ : /^\/calls$/).length;
      const start = reads();
      mock.live = [LIVE];
      await page.clock.runFor(5000);
      await expect(strip.getByRole("listitem")).toHaveCount(1);
      await expect.poll(reads).toBeGreaterThan(start);
    });
  }

  test("is not checked while the page is hidden", async ({ page, mock }) => {
    await page.clock.install({ time: new Date("2026-12-28T11:00:00+05:30") });
    await page.goto("/calls");
    const checks = () => mock.requests("GET", /calls\/live/).length;
    await expect.poll(checks).toBe(1);
    await page.evaluate(() => {
      Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
      window.dispatchEvent(new Event("visibilitychange"));
    });
    await page.clock.runFor(16_000);
    expect(checks()).toBe(1);
  });

  test("a failed check hides the strip and leaves the page working", async ({ page, mock }) => {
    await page.clock.install({ time: new Date("2026-12-28T11:00:00+05:30") });
    mock.live = [LIVE];
    await page.goto("/calls");
    const strip = page.getByRole("region", { name: "On a call now" });
    await expect(strip).toBeVisible();
    mock.liveFails = true;
    await page.clock.runFor(5500);
    await expect(strip).toHaveCount(0);
    await expect(page.getByRole("main").getByRole("alert")).toHaveCount(0);
    await expect(page.getByRole("link", { name: /27 Dec, 6:32/ })).toBeVisible();
  });
});

test("test calls carry a badge on the lists, the lead and the call page", async ({ page, mock }) => {
  mock.calls[0].is_test = true;
  mock.calls[0].summary = doneSummary();
  const badge = () => page.getByRole("main").getByText("Test", { exact: true }).first();
  for (const path of ["/", "/calls", `/calls/${id(5, 1)}`, `/leads/${id(2, 1)}`]) {
    await page.goto(path);
    await expect(badge(), path).toBeVisible();
  }
});

interface Line {
  messages: { event: string; [key: string]: unknown }[];
  urls: string[];
  closed: boolean;
  socket?: WebSocketRoute;
}

/** A pretend voice gateway. */
async function gateway(page: Page, refuse = false): Promise<Line> {
  const line: Line = { messages: [], urls: [], closed: false };
  await page.routeWebSocket(/\/ws\/browser/, (ws) => {
    line.socket = ws;
    line.urls.push(ws.url());
    ws.onMessage((data) => {
      const message = JSON.parse(String(data));
      line.messages.push(message);
      if (message.event !== "start") return;
      if (refuse) return void ws.close({ code: 1008, reason: "call refused" });
      ws.send(JSON.stringify({ event: "call", call_id: id(5, 1) }));
    });
    ws.onClose(() => {
      line.closed = true;
    });
  });
  return line;
}

/** Records every microphone track and audio context the page makes. */
async function watchAudio(page: Page, delay = 0) {
  await page.addInitScript((wait) => {
    const seen = { tracks: [] as MediaStreamTrack[], contexts: [] as AudioContext[] };
    Object.assign(window, { seen });
    const ask = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = async (constraints) => {
      await new Promise((done) => setTimeout(done, wait));
      const stream = await ask(constraints);
      seen.tracks.push(...stream.getTracks());
      return stream;
    };
    window.AudioContext = class extends AudioContext {
      constructor() {
        super();
        seen.contexts.push(this);
      }
    };
  }, delay);
}

const audio = (page: Page) =>
  page.evaluate(() => {
    const { seen } = window as unknown as {
      seen: { tracks: MediaStreamTrack[]; contexts: AudioContext[] };
    };
    return {
      tracks: seen.tracks.map((t) => t.readyState),
      contexts: seen.contexts.map((c) => c.state),
    };
  });

const RELEASED = { tracks: ["ended"], contexts: ["closed"] };

async function openPhone(page: Page, mock: MockApi) {
  mock.orgSettings.browser_calls = true;
  await page.goto("/calls");
  await page.getByRole("button", { name: "Talk to the agent" }).click();
  return page.getByRole("dialog", { name: "Talk to the agent" });
}

test.describe("talk to the agent", () => {
  test("offered only to admins of a server that takes browser calls", async ({ page, mock }) => {
    await page.goto("/calls");
    await expect(page.getByRole("link", { name: /27 Dec, 6:32/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "Talk to the agent" })).toHaveCount(0);
    mock.orgSettings.browser_calls = true;
    mock.role = "sales";
    await page.goto("/calls");
    await expect(page.getByRole("link", { name: /27 Dec, 6:32/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "Talk to the agent" })).toHaveCount(0);
  });

  test("a call: token in the start message only, audio frames, marks, hang up", async ({ page, mock }) => {
    await watchAudio(page);
    const line = await gateway(page);
    const dialog = await openPhone(page, mock);
    await dialog.getByLabel("Phone number (optional)").fill("98000 00101");
    await dialog.getByRole("button", { name: "Start call" }).click();
    await expect(dialog.getByRole("status")).toContainText("In call");
    await expect(dialog.getByRole("timer")).toBeVisible();
    await expect.poll(() => line.messages.filter((m) => m.event === "media").length).toBeGreaterThan(5);
    expect(line.urls).toEqual(["ws://localhost:8090/ws/browser"]);
    expect(line.messages.slice(0, 2).map((m) => m.event)).toEqual(["connected", "start"]);
    expect(line.messages[1]).toMatchObject({ start: { custom_parameters: { bc: "test-token-1" } } });
    const frame = line.messages.find((m) => m.event === "media") as unknown as { media: { payload: string } };
    expect(Buffer.from(frame.media.payload, "base64")).toHaveLength(320);
    expect(body(mock, "POST", /browser-calls/)).toEqual({ phone: "98000 00101" });
    await expect.poll(() => dialog.locator("meter").evaluate((m: HTMLMeterElement) => m.value)).toBeGreaterThan(0);

    line.socket!.send(JSON.stringify({ event: "media", media: { payload: Buffer.alloc(320).toString("base64") } }));
    line.socket!.send(JSON.stringify({ event: "mark", mark: { name: "said-1" } }));
    await expect.poll(() => line.messages.find((m) => m.event === "mark")).toMatchObject({ mark: { name: "said-1" } });

    await dialog.getByRole("button", { name: "Hang up" }).click();
    await expect.poll(() => line.closed).toBe(true);
    expect(line.messages.some((m) => m.event === "stop")).toBe(true);
    await expect.poll(() => audio(page)).toEqual(RELEASED);
    await expect(dialog.getByRole("link", { name: "Open this call" })).toHaveAttribute("href", `/calls/${id(5, 1)}`);
  });

  for (const [how, leave] of [
    ["closing the dialog", (page: Page) => page.getByRole("dialog").getByRole("button", { name: "Close" }).click()],
    ["pressing Escape", (page: Page) => page.keyboard.press("Escape")],
    ["going back", (page: Page) => page.goBack()],
  ] as const) {
    test(`${how} releases the microphone and the socket`, async ({ page, mock }) => {
      await watchAudio(page);
      const line = await gateway(page);
      mock.orgSettings.browser_calls = true;
      await page.goto("/leads");
      await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Calls" }).click();
      await page.getByRole("button", { name: "Talk to the agent" }).click();
      await page.getByRole("button", { name: "Start call" }).click();
      await expect.poll(() => line.messages.length).toBeGreaterThan(2);
      await leave(page);
      await expect(page.getByRole("dialog")).toHaveCount(0);
      await expect.poll(() => line.closed).toBe(true);
      await expect.poll(() => audio(page)).toEqual(RELEASED);
    });
  }

  test("closed while still starting: no token, no socket, microphone released", async ({ page, mock }) => {
    await watchAudio(page, 800);
    const line = await gateway(page);
    const dialog = await openPhone(page, mock);
    await dialog.getByRole("button", { name: "Start call" }).click();
    await expect(dialog.getByRole("status")).toContainText("Asking for the microphone");
    await dialog.getByRole("button", { name: "Close" }).click();
    await expect.poll(() => audio(page)).toEqual(RELEASED);
    expect(mock.requests("POST", /browser-calls/)).toHaveLength(0);
    expect(line.urls).toHaveLength(0);
  });

  test("a refused token and a lost connection are said plainly, and release everything", async ({ page, mock }) => {
    await watchAudio(page);
    await gateway(page, true);
    const dialog = await openPhone(page, mock);
    await dialog.getByRole("button", { name: "Start call" }).click();
    await expect(dialog.getByRole("alert")).toHaveText("The server refused this call. Please try again.");
    await expect.poll(() => audio(page)).toEqual(RELEASED);

    const line = await gateway(page);
    await dialog.getByRole("button", { name: "Call again" }).click();
    await expect(dialog.getByRole("status")).toContainText("In call");
    await expect.poll(() => line.messages.length).toBeGreaterThan(2);
    await line.socket!.close({ code: 1011, reason: "" });
    await expect(dialog.getByRole("alert")).toHaveText("The connection was lost, so the call ended.");
    await expect.poll(async () => (await audio(page)).tracks).toEqual(["ended", "ended"]);
  });

  test("the daily limit is said plainly", async ({ page, mock }) => {
    await watchAudio(page);
    mock.browserCallError = { status: 429, code: "rate_limited", message: "Too many." };
    const dialog = await openPhone(page, mock);
    await dialog.getByRole("button", { name: "Start call" }).click();
    await expect(dialog.getByRole("alert")).toContainText("daily limit");
    await expect.poll(() => audio(page)).toEqual(RELEASED);
  });

  for (const [name, message, script] of [
    ["blocked", "Microphone access was blocked", "NotAllowedError"],
    ["missing", "No microphone was found", "NotFoundError"],
  ] as const) {
    test(`a ${name} microphone asks for no token`, async ({ page, mock }) => {
      await page.addInitScript((error) => {
        navigator.mediaDevices.getUserMedia = () => Promise.reject(new DOMException("no", error));
      }, script);
      const dialog = await openPhone(page, mock);
      await dialog.getByRole("button", { name: "Start call" }).click();
      await expect(dialog.getByRole("alert")).toContainText(message);
      expect(mock.requests("POST", /browser-calls/)).toHaveLength(0);
    });
  }

  test("a page that is not secure says so", async ({ page, mock }) => {
    await page.addInitScript(() => Object.defineProperty(window, "isSecureContext", { get: () => false }));
    const dialog = await openPhone(page, mock);
    await dialog.getByRole("button", { name: "Start call" }).click();
    await expect(dialog.getByRole("alert")).toContainText("This page is not secure");
    expect(mock.requests("POST", /browser-calls/)).toHaveLength(0);
  });
});

const SHOTS = process.env.SHOTS;

for (const width of [375, 768, 1440]) {
  test(`new screens at ${width}px: no sideways scrolling, 44px targets on phones`, async ({ page, mock }) => {
    const long = "Venkatanarasimharajuvaripeta".repeat(3);
    if (!SHOTS) {
      mock.properties[0].name = long;
      mock.properties[0].images[0].caption = long;
      mock.users[1].full_name = long;
      mock.users[1].email = `${long}@example.test`;
    }
    mock.properties[0].images.push(image(31, { caption: "Lobby" }), image(32));
    mock.live = [{ ...LIVE, lead_name: SHOTS ? "Anita Verma" : long }];
    mock.orgSettings.browser_calls = true;
    await gateway(page);
    await page.setViewportSize({ width, height: width === 375 ? 760 : 900 });
    const check = async (name: string, dialog = false) => {
      await page.waitForLoadState("networkidle");
      expect(await overflow(page), name).toBeLessThanOrEqual(0);
      if (dialog) {
        const wide = await page.getByRole("dialog").evaluate((n) => n.scrollWidth - n.clientWidth);
        expect(wide, name).toBeLessThanOrEqual(0);
      }
      if (width === 375) {
        const small = await page.evaluate((inDialog) =>
          [...document.querySelectorAll<HTMLElement>(`${inDialog ? "dialog" : "main"} :is(button, select, input:not([type=checkbox]), a[class*="rounded-full"])`)]
            .filter((n) => n.offsetParent && n.getBoundingClientRect().height < 43.5)
            .map((n) => n.outerHTML.slice(0, 80)), dialog);
        expect(small, name).toEqual([]);
      }
      if (SHOTS) {
        // Lazy images outside the window would be blank in a full-page picture.
        await page.evaluate(() => document.querySelectorAll("img").forEach((i) => (i.loading = "eager")));
        await page.waitForLoadState("networkidle");
        await page.screenshot({ path: `${SHOTS}/${name}-${width}.png`, fullPage: !dialog });
      }
    };
    await page.goto("/properties");
    await expect(page.getByRole("list", { name: "Properties" })).toBeVisible();
    await check("properties");
    await page.getByRole("button", { name: "Add property" }).click();
    await check("property-form", true);
    await page.goto(GREEN);
    await expect(page.getByRole("region", { name: "Manage images" })).toBeVisible();
    await check("property");
    await page.goto("/settings");
    await expect(page.getByRole("list", { name: "Staff" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Callback rules" })).toBeVisible();
    await check("settings");
    await page.goto("/calls");
    await expect(page.getByRole("region", { name: "On a call now" })).toBeVisible();
    await check("calls");
    await page.getByRole("button", { name: "Talk to the agent" }).click();
    await check("talk-idle", true);
    await page.getByRole("button", { name: "Start call" }).click();
    await expect(page.getByRole("dialog").getByRole("status")).toContainText("In call");
    await check("talk-live", true);
    await page.getByRole("button", { name: "Hang up" }).click();
    await check("talk-ended", true);
    await page.goto(`/leads/${id(2, 1)}`);
    await expect(page.getByRole("region", { name: "Matching properties" })).toBeVisible();
    await check("lead");
  });
}
