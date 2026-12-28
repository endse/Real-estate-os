import type { Lead, LeadStatus, Property, Requirements } from "./types";

const LAKH = 100_000;
const CRORE = 10_000_000;

/** "₹85 lakh", "₹1.2 crore". Exact rupees when a short form would round. */
export function money(rupees: number): string {
  for (const [unit, word] of [
    [CRORE, "crore"],
    [LAKH, "lakh"],
  ] as const) {
    if (rupees >= unit && rupees % (unit / 100) === 0) return `₹${rupees / unit} ${word}`;
  }
  return `₹${rupees.toLocaleString("en-IN")}`;
}

/** Reads "85 lakh", "1.2 cr", "85,00,000". Null when empty; undefined when not understood. */
export function parseMoney(input: string): number | null | undefined {
  const text = input.trim().replace(/^₹\s*/, "");
  if (!text) return null;
  const unit = /^(\d+(?:\.\d+)?)\s*(lakhs?|lacs?|l|crores?|cr)$/i.exec(text);
  if (unit) {
    const value = Number(unit[1]) * (unit[2].toLowerCase().startsWith("c") ? CRORE : LAKH);
    return Math.abs(value - Math.round(value)) < 1e-6 ? Math.round(value) : undefined;
  }
  if (!/^\d[\d,]*$/.test(text)) return undefined;
  const value = Number(text.replaceAll(",", ""));
  // A small bare number almost certainly meant lakh or crore.
  return value === 0 || value >= LAKH ? value : undefined;
}

/** For an input's starting value, in the same words parseMoney reads. */
export function moneyInput(rupees: number | null): string {
  return rupees === null ? "" : money(rupees).replace("₹", "");
}

function formatter(zone: string, options: Intl.DateTimeFormatOptions) {
  return new Intl.DateTimeFormat("en-IN", { timeZone: zone, ...options });
}

export function dateTime(iso: string, zone: string): string {
  return formatter(zone, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  }).format(new Date(iso));
}

export function date(iso: string, zone: string): string {
  return formatter(zone, { day: "numeric", month: "short", year: "numeric" }).format(new Date(iso));
}

export function time(iso: string, zone: string): string {
  return formatter(zone, { hour: "numeric", minute: "2-digit" }).format(new Date(iso));
}

/** "6 pm", or "6:30 pm" off the hour. */
export function shortTime(iso: string, zone: string): string {
  return time(iso, zone).replace(":00", "");
}

/** Minutes since midnight on the organisation's clock. */
export function minuteOfDay(value: Date | string | number, zone: string): number {
  const [hour, minute] = new Intl.DateTimeFormat("en-GB", {
    timeZone: zone,
    hourCycle: "h23",
    hour: "2-digit",
    minute: "2-digit",
  })
    .format(new Date(value))
    .split(":")
    .map(Number);
  return hour * 60 + minute;
}

/** "Today, 9 am", "Yesterday, 6 pm", "26 Dec, 6 pm". `today` is a day from dayOf. */
export function dueLabel(iso: string, zone: string, today: string): string {
  const day = dayOf(iso, zone);
  const when =
    day === today
      ? "Today"
      : day === addDays(today, -1)
        ? "Yesterday"
        : formatter(zone, { day: "numeric", month: "short" }).format(new Date(iso));
  return `${when}, ${shortTime(iso, zone)}`;
}

export function shortDay(day: string): string {
  return formatter("UTC", { weekday: "short" }).format(new Date(`${day}T00:00:00Z`));
}

export function shortDate(day: string): string {
  return formatter("UTC", { day: "numeric", month: "short" }).format(new Date(`${day}T00:00:00Z`));
}

/** A call's length in a few characters: "45 s", "3 min". */
export function shortDuration(start: string, end: string | null): string {
  if (!end) return "In progress";
  const seconds = Math.max(0, Math.round((Date.parse(end) - Date.parse(start)) / 1000));
  return seconds < 60 ? `${seconds} s` : `${Math.round(seconds / 60)} min`;
}

/** The calendar day (YYYY-MM-DD) of an instant in the organisation's timezone. */
export function dayOf(value: Date | string, zone: string): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: zone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date(value));
}

export function addDays(day: string, count: number): string {
  const value = new Date(`${day}T00:00:00Z`);
  value.setUTCDate(value.getUTCDate() + count);
  return value.toISOString().slice(0, 10);
}

export function dayLabel(day: string): string {
  return formatter("UTC", { weekday: "long", day: "numeric", month: "long" }).format(
    new Date(`${day}T00:00:00Z`),
  );
}

/** A wall-clock time in the organisation's timezone as ISO 8601 with its offset. */
export function zonedIso(day: string, clock: string, zone: string): string {
  const wall = Date.parse(`${day}T${clock}:00Z`);
  const offsetAt = (instant: number) => {
    const parts = Object.fromEntries(
      new Intl.DateTimeFormat("en-US", {
        timeZone: zone,
        hourCycle: "h23",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
      })
        .formatToParts(new Date(instant))
        .map((part) => [part.type, part.value]),
    );
    const shown = `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}:${parts.second}Z`;
    return Math.round((Date.parse(shown) - instant) / 60_000);
  };
  const offset = offsetAt(wall - offsetAt(wall) * 60_000);
  const pad = (value: number) => String(value).padStart(2, "0");
  const abs = Math.abs(offset);
  return `${day}T${clock}:00${offset < 0 ? "-" : "+"}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
}

export function duration(start: string, end: string | null): string {
  if (!end) return "In progress";
  const seconds = Math.max(0, Math.round((Date.parse(end) - Date.parse(start)) / 1000));
  return `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
}

export function clock(ms: number): string {
  const seconds = Math.floor(ms / 1000);
  return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
}

export function words(value: string): string {
  const text = value.replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export const statusLabel = (status: LeadStatus) => words(status);

export const FIELD_LABELS: Record<keyof Requirements, string> = {
  city: "City",
  locality: "Locality",
  property_type: "Property type",
  bhk: "BHK",
  budget_min_inr: "Budget from",
  budget_max_inr: "Budget up to",
  purpose: "Purpose",
  timeline: "Timeline",
  notes: "Notes",
};

export function fieldValue(field: string, value: string | number | null): string {
  if (value === null || value === "") return "Not known";
  if (field.startsWith("budget") && Number.isFinite(Number(value))) return money(Number(value));
  if (field === "property_type" || field === "purpose") return words(String(value));
  return String(value);
}

/** One line saying what the lead wants. */
export function wants(lead: Lead): string {
  const what = [
    lead.bhk ? `${lead.bhk} BHK` : null,
    lead.property_type ? words(lead.property_type).toLowerCase() : null,
  ]
    .filter(Boolean)
    .join(" ");
  const where = [lead.locality, lead.city].filter(Boolean).join(", ");
  const budget = lead.budget_max_inr
    ? `up to ${money(lead.budget_max_inr)}`
    : lead.budget_min_inr
      ? `from ${money(lead.budget_min_inr)}`
      : "";
  return [what, where, budget].filter(Boolean).join(" · ") || "Not known yet";
}

/** What they want built, from the known fields: "2 BHK in Noida, up to ₹90 lakh". */
export function requirementLine(lead: Lead): string | null {
  const type = lead.property_type ? words(lead.property_type).toLowerCase() : null;
  const what = [lead.bhk ? `${lead.bhk} BHK` : null, type].filter(Boolean).join(" ");
  const where = [lead.locality, lead.city].filter(Boolean).join(", ");
  const { budget_min_inr: min, budget_max_inr: max } = lead;
  // An amount stays on one line: "₹90 lakh" never breaks after the number.
  const amount = (value: number) => money(value).replace(" ", "\u00a0");
  const budget =
    min && max
      ? `${amount(min)} to ${amount(max)}`
      : max
        ? `up to ${amount(max)}`
        : min
          ? `from ${amount(min)}`
          : "";
  const home = what && where ? `${what} in ${where}` : what || (where && `Looking in ${where}`);
  const line = [home || (budget && "Budget"), budget].filter(Boolean).join(home ? ", " : " ");
  return line ? line.charAt(0).toUpperCase() + line.slice(1) : null;
}

export const FOLLOWUP_KINDS = {
  callback: "Call back",
  confirm_details: "Confirm details",
  human_requested: "Asked for a person",
} as const;



/** "3 BHK · Apartment · 1150 sq ft · Ready to move". The reference is shown beside it. */
export function facts(property: Property): string {
  return [
    property.bhk ? `${property.bhk} BHK` : null,
    words(property.property_type),
    property.carpet_area_sqft ? `${property.carpet_area_sqft} sq ft` : null,
    property.possession,
  ]
    .filter(Boolean)
    .join(" · ");
}
