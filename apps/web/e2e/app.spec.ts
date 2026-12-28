import { id, SALES_ID } from "./fixtures";
import { expect, test } from "./mock";

const ANITA = `/leads/${id(2, 1)}`;
const CALL = `/calls/${id(5, 1)}`;

test("login shows the API's message, then returns to the page asked for", async ({ page, mock }) => {
  mock.signedIn = false;
  await page.goto(ANITA);
  await expect(page).toHaveURL(`/login?next=${encodeURIComponent(ANITA)}`);
  await page.getByLabel("Email").fill("admin@example.test");
  await page.getByLabel("Password").fill("wrong-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("Wrong email or password.");
  await page.getByLabel("Password").fill("correct-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(ANITA);
  await expect(page.getByRole("heading", { level: 1, name: "Anita Verma" })).toBeVisible();
});

for (const next of ["https://evil.example/x", "//evil.example/x", "/\\evil.example"]) {
  test(`login does not redirect off the site: ${next}`, async ({ page, mock }) => {
    mock.signedIn = false;
    await page.goto(`/login?next=${encodeURIComponent(next)}`);
    await page.getByLabel("Email").fill("admin@example.test");
    await page.getByLabel("Password").fill("correct-password");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Monday, 28 December" })).toBeVisible();
    expect(new URL(page.url()).pathname).toBe("/");
  });
}

test("a 401 in the middle of a session goes to login", async ({ page, mock }) => {
  await page.goto("/leads");
  await expect(page.getByRole("link", { name: "Anita Verma" })).toBeVisible();
  mock.signedIn = false;
  await page.getByRole("group", { name: "Stage" }).getByRole("button", { name: "New" }).click();
  await expect(page).toHaveURL("/login?next=%2Fleads");
});

test("security headers are set", async ({ request }) => {
  const headers = (await request.get("/login")).headers();
  expect(headers["content-security-policy"]).toContain("frame-ancestors 'none'");
  expect(headers["x-content-type-options"]).toBe("nosniff");
  expect(headers["referrer-policy"]).toBe("same-origin");
});

test("dashboard numbers, dates in the organisation's timezone, and completing", async ({ page, mock }) => {
  await page.goto("/");
  const figures = page.getByRole("region", { name: "This week" });
  await expect(figures.getByRole("button", { name: /^Calls/ })).toHaveText(/^Calls\s*31\s*4 today$/);
  await expect(page.getByText(/Tue,? 29 Dec, 11:00/).first()).toBeVisible();
  const list = page.getByRole("region", { name: "Follow-ups to do" });
  await list.getByRole("button", { name: /Complete ?: Call back Anita Verma/ }).click();
  await expect(page.getByRole("button", { name: /Complete ?: Call back Anita Verma/ })).toHaveCount(0);
  expect(mock.requests("POST", /\/followups\/.+\/complete/)).toHaveLength(1);
});

test("dashboard copes with a server that has no dashboard route", async ({ page, mock }) => {
  mock.dashboard = false;
  await page.goto("/");
  await expect(page.getByText("Daily numbers are not available")).toBeVisible();
  await expect(page.getByText("Palm Heights").first()).toBeVisible();
  await expect(page.getByRole("link", { name: /27 Dec, 6:32/ })).toBeVisible();
});

test("lead search by name and by number keeps numbers out of addresses", async ({ page, mock }) => {
  await page.goto("/leads");
  const search = page.getByLabel("Search by name or phone");
  await search.fill("anita");
  await expect(page.getByRole("link", { name: "Sanjay Malhotra" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Anita Verma" })).toBeVisible();
  await search.fill("98000 00102");
  await expect(page.getByRole("link", { name: "Sanjay Malhotra" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Anita Verma" })).toHaveCount(0);
  expect(mock.seen.filter((r) => /\d{3}/.test(r.search.get("search") ?? ""))).toHaveLength(0);
  expect(page.url()).not.toContain("98000");
  await search.fill("nobody");
  await expect(page.getByText("No leads match.")).toBeVisible();
});

test("lead filters are sent to the API", async ({ page, mock }) => {
  await page.goto("/leads");
  await page.getByLabel("Assigned to").selectOption(SALES_ID);
  await expect(page.getByRole("link", { name: "Sanjay Malhotra" })).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Anita Verma" })).toBeVisible();
  expect(mock.requests("GET", /^\/leads$/).at(-1)!.search.get("assigned_user_id")).toBe(SALES_ID);
});

test("adding a lead opens it", async ({ page, mock }) => {
  await page.goto("/leads");
  await page.getByRole("button", { name: "Add lead" }).click();
  await page.getByLabel("Phone number").fill("98000 00104");
  await page.getByRole("button", { name: "Save lead" }).click();
  await expect(page).toHaveURL(`/leads/${id(2, 4)}`);
  expect(JSON.parse(mock.requests("POST", /^\/leads$/)[0].body!)).toEqual({ phone: "98000 00104", name: null });
});

test("editing a lead sends only what changed", async ({ page, mock }) => {
  await page.goto(ANITA);
  await expect(page.getByRole("link", { name: "from AI call" }).first()).toBeVisible();
  await expect(page.getByRole("link", { name: "+919800000101" })).toHaveAttribute("href", "tel:+919800000101");
  await page.getByRole("button", { name: "Edit details" }).click();
  await page.getByLabel("Budget up to").fill("abc");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("write 85 lakh or 1.2 crore")).toBeVisible();
  await page.getByLabel("Budget up to").fill("1.4 crore");
  await page.getByRole("button", { name: "Save changes" }).click();
  const wants = page.getByRole("region", { name: "What they want" });
  await expect(wants.getByText("₹1.4 crore", { exact: true })).toBeVisible();
  expect(JSON.parse(mock.requests("PATCH", /^\/leads\//)[0].body!)).toEqual({
    requirements: { budget_max_inr: 14_000_000 },
  });
});

test("do not contact asks first", async ({ page, mock }) => {
  await page.goto(ANITA);
  await page.getByRole("button", { name: "Do not contact" }).click();
  expect(mock.requests("POST", /do-not-contact/)).toHaveLength(0);
  await page.getByRole("button", { name: "Yes, do not contact" }).click();
  await expect(page.getByRole("note")).toContainText("asked not to be contacted");
});

test("booking from a slot: a taken slot shows the message, then another works", async ({ page, mock }) => {
  mock.bookingErrors = [
    { status: 409, code: "slot_taken", message: "That time has just been taken. Please pick another." },
  ];
  await page.goto(ANITA);
  await page.getByRole("button", { name: "Book visit", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Book a visit" });
  await dialog.getByLabel("Property").selectOption(id(4, 1));
  await dialog.getByRole("button", { name: /28 Dec, 3:00/ }).click();
  await dialog.getByRole("button", { name: "Book visit" }).click();
  await expect(dialog.getByRole("alert")).toHaveText("That time has just been taken. Please pick another.");
  await expect(dialog.getByRole("button", { name: "Book visit" })).toBeDisabled();
  await dialog.getByRole("button", { name: /28 Dec, 4:00/ }).click();
  await dialog.getByRole("button", { name: "Book visit" }).click();
  await expect(dialog).toHaveCount(0);

  const [first, second] = mock.requests("POST", /^\/visits$/);
  expect(first.headers["idempotency-key"]).toBeTruthy();
  expect(second.headers["idempotency-key"]).not.toBe(first.headers["idempotency-key"]);
  expect(JSON.parse(second.body!)).toEqual({
    lead_id: id(2, 1),
    property_id: id(4, 1),
    starts_at: "2026-12-28T16:00:00+05:30",
  });
});

test("retrying the same booking reuses its key", async ({ page, mock }) => {
  mock.bookingErrors = [{ status: 500, code: "internal", message: "Something went wrong." }];
  await page.goto("/visits");
  await page.getByRole("button", { name: /Reschedule ?: V-4811/ }).click();
  const dialog = page.getByRole("dialog", { name: "Reschedule visit" });
  await dialog.getByRole("button", { name: /28 Dec, 4:00/ }).click();
  await dialog.getByRole("button", { name: "Move visit" }).click();
  await expect(dialog.getByRole("alert")).toHaveText("Something went wrong.");
  await dialog.getByRole("button", { name: "Move visit" }).click();
  await expect(dialog).toHaveCount(0);
  const [first, second] = mock.requests("POST", /reschedule/);
  expect(second.headers["idempotency-key"]).toBe(first.headers["idempotency-key"]);
});

test("visits: the days are asked for in the organisation's timezone; outcome and cancel", async ({ page, mock }) => {
  await page.goto("/visits");
  await expect(page.getByRole("heading", { name: "Tuesday, 29 December" })).toBeVisible();
  const asked = mock.requests("GET", /^\/visits$/)[0].search;
  expect(asked.get("from")).toBe("2026-12-28T00:00:00+05:30");
  expect(asked.get("to")).toBe("2027-01-04T00:00:00+05:30");
  await page.getByRole("button", { name: /Attended ?: V-4831/ }).click();
  await expect.poll(() => mock.requests("POST", /outcome/).length).toBe(1);
  await page.getByRole("button", { name: /Cancel visit ?: V-4811/ }).click();
  await page.getByRole("button", { name: "Yes, cancel the visit" }).click();
  await expect.poll(() => mock.requests("POST", /cancel/).length).toBe(1);
  await page.getByRole("button", { name: "Later 7 days" }).click();
  await expect(page.getByText("No visits in these 7 days.")).toBeVisible();
});

test("visits: on a Sunday, the coming days are shown", async ({ page, mock }) => {
  await page.clock.setFixedTime(new Date("2026-12-27T19:00:00+05:30"));
  await page.goto("/visits");
  await expect(page.getByRole("heading", { name: "Tuesday, 29 December" })).toBeVisible();
  expect(mock.requests("GET", /^\/visits$/)[0].search.get("from")).toBe("2026-12-27T00:00:00+05:30");
});

test("call detail: a quote jumps to its turn and no audio is fetched before play", async ({ page, mock }) => {
  const recordings = () => mock.requests("GET", /recording/).length;
  await page.goto(CALL);
  await expect(page.getByText("Call today evening with the payment plan")).toBeVisible();
  await page.getByRole("button", { name: /rate थोड़ा ज़्यादा लग रहा है/ }).click();
  const turn = page.locator("#turn-5");
  await expect(turn).toHaveAttribute("aria-current", "true");
  await expect(turn).toBeFocused();
  await expect(turn).toBeInViewport();
  await page.getByRole("button", { name: "Play from 00:36" }).click();
  await expect(page.getByText("Starts at 00:36.")).toBeVisible();
  await expect(page.locator("audio")).toHaveCount(0);
  expect(recordings()).toBe(0);
  await expect(page.getByRole("note")).toHaveCount(0);
  await page.getByRole("button", { name: "Play recording" }).click();
  await expect(page.getByLabel("Call recording")).toBeVisible();
  await expect.poll(recordings).toBeGreaterThan(0);
});

test("a pending summary is polled until done, then polling stops", async ({ page, mock }) => {
  mock.pendingReads = 2;
  await page.goto(`/calls/${id(5, 2)}`);
  await expect(page.getByText("The summary is being written.")).toBeVisible();
  await expect(page.getByText("Call today evening")).toBeVisible({ timeout: 12_000 });
  const reads = mock.requests("GET", /^\/calls\//).length;
  await page.waitForTimeout(4000);
  expect(mock.requests("GET", /^\/calls\//)).toHaveLength(reads);
});

test("words heard without sound are warned about", async ({ page }) => {
  await page.goto(`/calls/${id(5, 2)}`);
  await expect(page.getByRole("note")).toContainText("Some caller words may be wrong.");
});

test("a failed summary can be retried", async ({ page, mock }) => {
  await page.goto(`/calls/${id(5, 3)}`);
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByText("The summary is being written.")).toBeVisible();
  expect(mock.requests("POST", /summary\/retry/)).toHaveLength(1);
});

test("API text is shown as text, never as HTML", async ({ page, mock }) => {
  mock.calls[0].transcript[1].text = '<img src=x onerror="window.hacked=1">';
  await page.goto(CALL);
  await expect(page.locator("#turn-1")).toContainText("<img src=x");
  await expect(page.locator("#turn-1 img")).toHaveCount(0);
});

test("CSV import: errors from the dry run, then a clean check and the import", async ({ page, mock }) => {
  mock.importErrors = true;
  await page.goto("/properties");
  await page.getByRole("button", { name: "Import CSV" }).click();
  const file = { name: "list.csv", mimeType: "text/csv", buffer: Buffer.from("external_ref,name\n") };
  await page.getByLabel("CSV file").setInputFiles(file);
  await page.getByRole("button", { name: "Check file" }).click();
  await expect(page.getByRole("cell", { name: "Price not understood." })).toBeVisible();
  await expect(page.getByRole("button", { name: /^Import \d/ })).toHaveCount(0);

  mock.importErrors = false;
  await page.getByLabel("CSV file").setInputFiles({ ...file, name: "fixed.csv" });
  await page.getByRole("button", { name: "Check file" }).click();
  await expect(page.getByText("2 rows are ready")).toBeVisible();
  expect(mock.requests("POST", /import/).every((r) => r.search.get("dry_run") === "true")).toBe(true);
  await page.getByRole("button", { name: "Import 2 rows" }).click();
  await expect(page.getByText("Imported: 1 added, 1 updated.")).toBeVisible();
  expect(mock.requests("POST", /import/).at(-1)!.search.get("dry_run")).toBe("false");
});

test("admin property actions, on the property page only", async ({ page, mock }) => {
  await page.goto("/properties");
  await expect(page.getByRole("heading", { name: "Palm Heights" })).toBeVisible();
  await expect(page.getByRole("button", { name: /Publish|Verify price|Mark / })).toHaveCount(0);
  await page.goto(`/properties/${id(4, 3)}`);
  await page.getByRole("button", { name: /^Publish ?: Aravalli Greens Floors/ }).click();
  await expect.poll(() => mock.requests("PATCH", /properties/).length).toBe(1);
  await page.goto(`/properties/${id(4, 2)}`);
  await page.getByRole("button", { name: /Verify price ?: Palm Heights/ }).click();
  await page.getByRole("button", { name: "Yes, I have checked it" }).click();
  await expect.poll(() => mock.requests("POST", /verify-price/).length).toBe(1);
});

test("sales users see no admin controls", async ({ page, mock }) => {
  mock.role = "sales";
  await page.goto("/properties");
  await expect(page.getByRole("heading", { name: "Palm Heights" })).toBeVisible();
  await expect(page.getByText("Import from CSV")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Import CSV" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Publish|Verify price|Mark / })).toHaveCount(0);

  await page.goto(`/leads/${id(2, 3)}`);
  await expect(page.getByRole("button", { name: "Assign to me" })).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Assigned to" })).toHaveCount(0);
  expect(mock.requests("GET", /^\/users/)).toHaveLength(0);
});
