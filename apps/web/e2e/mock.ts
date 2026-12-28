import { expect, type Page, type Route, test as base } from "@playwright/test";
import type { Callback, Dashboard, DemoGuide, LiveCall, OrgSettings } from "../src/lib/types";
import * as fx from "./fixtures";

export interface Seen {
  method: string;
  path: string;
  search: URLSearchParams;
  headers: Record<string, string>;
  body: string | null;
}

export class MockApi {
  role: "admin" | "sales" = "admin";
  /** Whether AI calls can be chosen. */
  aiCalls = true;
  /** The next follow-up create, change or completion is refused with this. */
  followupError: { status: number; code: string; message: string } | null = null;
  signedIn = true;
  /** A demo company: the guide and its links are shown. */
  demo = false;
  demoGuide: DemoGuide = { enquiry_key: fx.FORM_KEY, call_id: fx.id(5, 90) };
  /** The guide answers with this instead. */
  demoGuideError: { status: number; code: string; message: string } | null = null;
  /** The guide's answer waits for this. */
  demoGuideHold: Promise<void> | null = null;
  /** False behaves like a server without the dashboard. */
  dashboard = true;
  leads = fx.leads();
  calls = fx.calls();
  visits = fx.visits();
  followups = fx.followups();
  properties = fx.properties();
  /** Errors the next booking requests answer with, in order. */
  bookingErrors: { status: number; code: string; message: string }[] = [];
  importErrors = false;
  /** How many reads of a pending summary happen before it is done. */
  pendingReads = 1000;
  /** Callbacks of every lead; none unless a test adds them. */
  callbacks: Callback[] = [];
  callbacksFail = false;
  cancelConflict = false;
  settings = fx.callbackSettings();
  /** Errors the next public enquiries answer with, in order. */
  enquiryErrors: { status: number; code: string; message: string }[] = [];
  seen: Seen[] = [];
  users = fx.users.map((user) => ({ ...user }));
  live: LiveCall[] = [];
  liveFails = false;
  orgSettings: OrgSettings = {
    agent_name: "Asha",
    visit_minutes: 60,
    price_fresh_days: 30,
    lines: ["+918000000000"],
    browser_calls: false,
  };
  /** The next browser call request is refused with this. */
  browserCallError: { status: number; code: string; message: string } | null = null;
  /** File names the image upload refuses. */
  badUploads: string[] = [];
  /** The next property create or edit answers with this message. */
  propertyError = "";
  uploaded = 0;
  today = { calls: 4, new_leads: 2, visits_booked: 1 };
  week = { calls: 31, new_leads: 17, visits_booked: 6 };
  /** Oldest first, today last; sums to `week`. Undefined behaves like an older server. */
  daily: Dashboard["daily"] = [
    [3, 3, 1],
    [5, 2, 0],
    [4, 4, 2],
    [6, 1, 1],
    [2, 3, 0],
    [7, 2, 1],
    [4, 2, 1],
  ].map(([calls, new_leads, visits_booked], n) => ({
    date: `2026-12-${22 + n}`,
    calls,
    new_leads,
    visits_booked,
  }));

  requests(method: string, path: RegExp) {
    return this.seen.filter((r) => r.method === method && path.test(r.path));
  }

  async handle(route: Route) {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace(/^\/api/, "");
    const method = request.method();
    const headers = request.headers();
    this.seen.push({ method, path, search: url.searchParams, headers, body: request.postData() });
    const json = (body: unknown, status = 200) => route.fulfill({ status, json: body });
    const me = () => ({ ...fx.me(this.role), ai_calls: this.aiCalls, demo: this.demo });
    const fail = (status: number, code: string, message: string) =>
      json({ error: { code, message } }, status);
    const body = () => request.postDataJSON();

    if (method !== "GET" && headers["x-requested-with"] !== "realestate-os") {
      return fail(403, "forbidden", "Missing X-Requested-With header.");
    }
    if (path.startsWith("/public/")) {
      const [, kind, key] = path.split("/").filter(Boolean);
      const form = this.settings.forms.find((f) => f.key === key && f.active);
      if (!form) return fail(404, "not_found", "Form not found.");
      if (kind === "enquiry-forms") {
        return json({ org_name: fx.me("admin").org_name, consent_text: form.consent_text });
      }
      const error = this.enquiryErrors.shift();
      if (error) return fail(error.status, error.code, error.message);
      return json({ received: true }, 202);
    }
    if (path === "/auth/login") {
      if (body().password !== "correct-password") {
        return fail(401, "bad_credentials", "Wrong email or password.");
      }
      this.signedIn = true;
      return json(me());
    }
    if (!this.signedIn) return fail(401, "bad_credentials", "Please sign in.");
    if (path === "/auth/me") return json(me());
    if (path === "/auth/logout") {
      this.signedIn = false;
      return route.fulfill({ status: 204 });
    }
    const admin = () => this.role === "admin";
    const forbidden = () => fail(403, "forbidden", "Only an admin can do that.");
    if (path === "/auth/password") {
      if (body().current_password !== "correct-password") {
        return fail(422, "wrong_password", "The current password is wrong.");
      }
      return route.fulfill({ status: 204 });
    }
    if (path === "/users" || path.startsWith("/users/")) {
      if (!admin()) return forbidden();
      const [, userId, action] = path.split("/").filter(Boolean);
      if (action === "password") return route.fulfill({ status: 204 });
      if (userId) {
        const user = this.users.find((u) => u.id === userId)!;
        user.active = body().active;
        return json(user);
      }
      if (method === "POST") {
        const { email, full_name, role, takes_visits } = body();
        const user = { id: fx.id(1, this.users.length + 1), email, full_name, role, takes_visits, active: true };
        this.users.push(user);
        return json(user, 201);
      }
      return json(this.users);
    }
    if (path === "/org-settings") {
      if (!admin()) return forbidden();
      if (method === "PATCH") Object.assign(this.orgSettings, body());
      return json(this.orgSettings);
    }
    if (path === "/demo-guide") {
      await this.demoGuideHold;
      const error = this.demoGuideError;
      if (error) return fail(error.status, error.code, error.message);
      return this.demo ? json(this.demoGuide) : fail(404, "not_found", "Not found.");
    }
    if (path === "/calls/live") {
      return this.liveFails ? fail(500, "internal", "Something went wrong.") : json({ items: this.live });
    }
    if (path === "/browser-calls") {
      if (!admin()) return forbidden();
      const error = this.browserCallError;
      if (error) return fail(error.status, error.code, error.message);
      return json({ url: "ws://localhost:8090/ws/browser", token: "test-token-1", expires_at: fx.NOW }, 201);
    }
    if (path.startsWith("/property-images/")) {
      const imageId = path.split("/")[2];
      if (method === "DELETE") {
        for (const p of this.properties) p.images = p.images.filter((i) => i.id !== imageId);
        return route.fulfill({ status: 204 });
      }
      return route.fulfill({ contentType: "image/svg+xml", body: drawing(imageId) });
    }

    const parts = path.split("/").filter(Boolean);
    const [area, first, second, third] = parts;
    const page = <T>(items: T[]) => json({ items, next_cursor: null });

    if (area === "callback-settings" || area === "enquiry-forms") {
      if (this.role !== "admin") return fail(403, "forbidden", "Only an admin can do that.");
      if (area === "callback-settings") {
        if (method === "PATCH") Object.assign(this.settings, body());
        return json(this.settings);
      }
      if (method === "POST") {
        const form = { key: `frm_test_000${this.settings.forms.length + 1}`, ...body(), active: true };
        this.settings.forms.push(form);
        return json(form, 201);
      }
      const form = this.settings.forms.find((f) => f.key === first)!;
      Object.assign(form, body());
      return json(form);
    }
    if (area === "callbacks" && second === "cancel") {
      const callback = this.callbacks.find((c) => c.id === first)!;
      if (this.cancelConflict) {
        callback.status = "dialing";
        return fail(409, "not_open", "This callback can no longer be cancelled.");
      }
      callback.status = "cancelled";
      return json(callback);
    }
    if (area === "leads" && second === "callbacks") {
      if (this.callbacksFail) return fail(500, "internal", "Something went wrong.");
      return json({ items: this.callbacks });
    }
    if (area === "dashboard") {
      if (!this.dashboard) return json({ detail: "Not Found" }, 404);
      return json({
        today: this.today,
        last_7_days: this.week,
        daily: this.daily,
        open_followups: this.followups.length,
        overdue_followups: this.followups.filter((f) => f.overdue).length,
        leads_by_status: { new: 6, contacted: 4, qualified: 3, visit_scheduled: 2, lost: 1 },
        upcoming_visits: this.visits.filter((v) => v.starts_at > fx.NOW),
        recent_calls: this.calls.map((c) => ({ ...c, transcript: undefined })),
      });
    }
    if (area === "followups") {
      const error = method === "GET" ? null : this.followupError;
      if (error) {
        this.followupError = null;
        return fail(error.status, error.code, error.message);
      }
      if (second === "complete") {
        this.followups = this.followups.filter((f) => f.id !== first);
        return json({});
      }
      if (method === "PATCH") {
        const followup = this.followups.find((f) => f.id === first)!;
        const { handler, reason, due_at } = body();
        Object.assign(followup, handler && { handler }, reason && { reason }, due_at && { due_at });
        if (due_at) followup.overdue = false;
        if (handler === "person") followup.ai_call = null;
        return json(followup);
      }
      return method === "POST" ? json({}, 201) : json({ items: this.followups });
    }
    if (area === "leads") {
      if (!first && method === "POST") {
        return json({ created: true, lead: this.leads[3] }, 201);
      }
      if (!first) {
        const term = url.searchParams.get("search")?.toLowerCase();
        const status = url.searchParams.get("status");
        const who = url.searchParams.get("assigned_user_id");
        return page(
          this.leads.filter(
            (l) =>
              (!term || (l.name ?? "").toLowerCase().includes(term)) &&
              (!status || l.status === status) &&
              (!who || l.assigned_user_id === (who === "me" ? fx.me(this.role).user.id : who)),
          ),
        );
      }
      const lead = this.leads.find((l) => l.id === first);
      if (!lead) return fail(404, "not_found", "Lead not found.");
      if (second === "matches") {
        const matches = this.properties.slice(0, 2).map((property) => ({
          property,
          price_verified: Boolean(property.price_verified_at),
          reasons: ["3 BHK as asked", `in ${property.locality}`],
        }));
        return json({ results: matches, closest: null });
      }
      if (second === "do-not-contact") {
        lead.status = "do_not_contact";
        lead.do_not_contact_at = fx.NOW;
        return json(lead);
      }
      if (method === "PATCH") {
        const { requirements, ...rest } = body();
        Object.assign(lead, rest, requirements);
        for (const key of Object.keys(requirements ?? {})) {
          lead.field_sources[key as "city"] = { source: "user", call_id: null, at: fx.NOW };
        }
        return json(lead);
      }
      return json({
        lead,
        timeline: fx.timeline,
        calls: this.calls.filter((c) => c.lead_id === lead.id),
        visits: this.visits.filter((v) => v.lead_id === lead.id),
        followups: this.followups.filter((f) => f.lead_id === lead.id),
      });
    }
    if (area === "calls") {
      if (second === "recording") return route.fulfill({ contentType: "audio/wav", body: wav() });
      const call = this.calls.find((c) => c.id === first);
      if (third === "retry" && call?.summary) {
        call.summary.status = "pending";
        return json(call);
      }
      if (call?.summary?.status === "pending" && this.pendingReads-- <= 0) {
        call.summary = fx.doneSummary();
      }
      if (first) return call ? json(call) : fail(404, "not_found", "Call not found.");
      const lead = url.searchParams.get("lead_id");
      return page(this.calls.filter((c) => !lead || c.lead_id === lead));
    }
    if (area === "visits") {
      if (first === "slots") {
        const day = url.searchParams.get("day")!;
        const items = ["10:00", "11:00", "15:00", "16:00"].map((clock) => ({
          starts_at: `${day}T${clock}:00+05:30`,
          ends_at: `${day}T${clock}:00+05:30`,
        }));
        return json({ items });
      }
      if (method === "POST") {
        const error = this.bookingErrors.shift();
        if (error) return fail(error.status, error.code, error.message);
        return json(this.visits[0], 201);
      }
      const from = Date.parse(url.searchParams.get("from")!);
      const to = Date.parse(url.searchParams.get("to")!);
      return json({
        items: this.visits.filter((v) => {
          const start = Date.parse(v.starts_at);
          return start >= from && start < to;
        }),
      });
    }
    if (area === "properties") {
      if (first === "import") {
        const dry = url.searchParams.get("dry_run") === "true";
        if (this.importErrors) {
          return json(
            {
              error: {
                code: "invalid_rows",
                message: "Fix the errors in the file. Nothing was imported.",
                rows: [{ row: 3, field: "price", message: "Price not understood." }],
              },
            },
            422,
          );
        }
        return json({ dry_run: dry, rows: 2, created: dry ? 0 : 1, updated: dry ? 0 : 1 });
      }
      if (method !== "GET" && !admin()) return forbidden();
      if (!first && method === "POST") {
        if (this.propertyError) return fail(409, "conflict", this.propertyError);
        const made = {
          ...fx.properties()[1],
          bhk: null,
          carpet_area_sqft: null,
          possession: null,
          amenities: [],
          images: [],
          price_verified_at: null,
          published: false,
          ...body(),
          id: fx.id(4, this.properties.length + 1),
        };
        this.properties.push(made);
        return json(made, 201);
      }
      if (first) {
        const property = this.properties.find((p) => p.id === first);
        if (!property) return fail(404, "not_found", "Property not found.");
        if (second === "images" && method === "POST") {
          const sent = request.postDataBuffer()!.toString("latin1");
          const name = /filename="([^"]*)"/.exec(sent)![1];
          if (this.badUploads.includes(name)) {
            return fail(422, "invalid_image", "That file is not an image.");
          }
          const added = fx.image(500 + this.uploaded++);
          property.images = [...property.images, added];
          return json(added, 201);
        }
        if (second === "images" && method === "PATCH") {
          property.images = (body().order as string[]).map((x) => property.images.find((i) => i.id === x)!);
          return json(property.images);
        }
        if (second === "details") {
          if (this.propertyError) return fail(422, "invalid", this.propertyError);
          const change = body();
          if ("price_inr" in change && change.price_inr !== property.price_inr) {
            property.price_verified_at = null;
          }
          Object.assign(property, change);
          return json(property);
        }
        if (second === "verify-price") property.price_verified_at = fx.NOW;
        else if (method === "PATCH") Object.assign(property, body());
        return json(property);
      }
      const published = url.searchParams.get("published");
      const available = url.searchParams.get("available");
      return page(
        this.properties.filter(
          (p) =>
            (!published || String(p.published) === published) &&
            (!available || String(p.available) === available),
        ),
      );
    }
    return fail(404, "not_found", "Not found.");
  }
}

/** A small flat drawing standing in for a property photo. */
function drawing(seed: string): string {
  const hue = (Number(seed.slice(-4)) * 47) % 360;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="360" viewBox="0 0 480 360">
<rect width="480" height="360" fill="hsl(${hue},60%,85%)"/><rect y="270" width="480" height="90" fill="hsl(${hue},30%,65%)"/>
<path d="M130 170 240 90l110 80v120H130z" fill="hsl(${hue},45%,40%)"/><rect x="215" y="220" width="50" height="70" fill="#fff"/></svg>`;
}

/** A tenth of a second of silence. */
function wav(): Buffer {
  const data = 1600;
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

export async function mockApi(page: Page, mock: MockApi) {
  await page.clock.setFixedTime(new Date(fx.NOW));
  await page.route("**/api/**", (route) => mock.handle(route));
}

export const test = base.extend<{ mock: MockApi }>({
  mock: [
    async ({ page }, use) => {
      const mock = new MockApi();
      await mockApi(page, mock);
      await use(mock);
    },
    { auto: true },
  ],
});

export { expect };
