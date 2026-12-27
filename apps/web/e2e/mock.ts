import { expect, type Page, type Route, test as base } from "@playwright/test";
import type { Callback } from "../src/lib/types";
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
  signedIn = true;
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
      return json(fx.me(this.role));
    }
    if (!this.signedIn) return fail(401, "bad_credentials", "Please sign in.");
    if (path === "/auth/me") return json(fx.me(this.role));
    if (path === "/auth/logout") {
      this.signedIn = false;
      return route.fulfill({ status: 204 });
    }
    if (path === "/users") {
      return this.role === "admin" ? json(fx.users) : fail(403, "forbidden", "Only an admin can do that.");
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
        today: { calls: 4, new_leads: 2, visits_booked: 1 },
        last_7_days: { calls: 31, new_leads: 17, visits_booked: 6 },
        open_followups: this.followups.length,
        overdue_followups: this.followups.filter((f) => f.overdue).length,
        leads_by_status: { new: 6, contacted: 4, qualified: 3, visit_scheduled: 2, lost: 1 },
        upcoming_visits: this.visits.filter((v) => v.starts_at > fx.NOW),
        recent_calls: this.calls.map((c) => ({ ...c, transcript: undefined })),
      });
    }
    if (area === "followups") {
      if (second === "complete") {
        this.followups = this.followups.filter((f) => f.id !== first);
        return json({});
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
      if (first) return json(this.properties[0]);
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
