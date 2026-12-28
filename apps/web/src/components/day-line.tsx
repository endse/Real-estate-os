"use client";

import Link from "next/link";
import { useCallback, useRef, useState } from "react";
import { dayOf, dueLabel, FOLLOWUP_KINDS, minuteOfDay, requirementLine, time } from "@/lib/format";
import { type Contact, useContacts } from "@/lib/queries";
import { place } from "@/lib/place";
import { aiActive, nextTime } from "@/lib/refresh";
import type { CallItem, Followup, Visit } from "@/lib/types";
import { cn } from "@/lib/utils";
import { useComplete } from "./followups";
import { hasLongWord, Initials } from "./initials";
import { ClockIcon, PhoneIcon } from "./nav-icons";
import { Badge } from "./ui/badge";
import { Button, buttonVariants } from "./ui/button";
import { ErrorNote, Loading } from "./ui/states";
import { BookingDialog } from "./visits";

export type DayItem = { at: number; leadId: string } & (
  | { followup: Followup; visit?: undefined }
  | { visit: Visit; followup?: undefined }
);

/** Who is late, and what is still to come today. */
export function planDay(followups: Followup[], visits: Visit[], now: number, zone: string) {
  const today = dayOf(new Date(now), zone);
  // One that fell due after the list was read is late too. An AI call is not the team's to
  // make, unless its day has passed and no call ever started.
  const isLate = (f: Followup) => {
    if (f.handler !== "ai") return f.overdue || Date.parse(f.due_at) < now;
    return f.overdue && !aiActive(f) && dayOf(f.due_at, zone) < today;
  };
  const overdue = followups
    .filter(isLate)
    .sort((a, b) => Date.parse(a.due_at) - Date.parse(b.due_at));
  const items: DayItem[] = [
    ...followups
      .filter((f) => !isLate(f) && dayOf(nextTime(f), zone) === today)
      .map((f) => ({ at: Date.parse(nextTime(f)), leadId: f.lead_id, followup: f })),
    ...visits
      .filter(
        (v) =>
          v.status === "booked" &&
          Date.parse(v.ends_at) > now &&
          dayOf(v.starts_at, zone) === today,
      )
      .map((v) => ({ at: Date.parse(v.starts_at), leadId: v.lead_id, visit: v })),
  ].sort((a, b) => a.at - b.at);
  return { overdue, items };
}

const idOf = (item: DayItem) => (item.visit ? item.visit.id : item.followup.id);
const isoOf = (item: DayItem) => (item.visit ? item.visit.starts_at : nextTime(item.followup));
function followupKind(item: Followup): string {
  if (item.handler !== "ai") return FOLLOWUP_KINDS[item.kind];
  if (item.ai_call?.status === "dialing") return "AI calling now";
  if (item.ai_call?.status === "in_call") return "On the call now";
  return "AI calls";
}
const kindOf = (item: DayItem, now: number) =>
  item.visit
    ? `Site visit${item.at <= now ? ", started" : ""}`
    : followupKind(item.followup);
const aboutOf = (item: DayItem) => (item.visit ? item.visit.property_name : item.followup.reason);

const knownName = (item: DayItem, contact: Contact | undefined) =>
  item.followup ? item.followup.customer_name : contact?.lead?.name;

function nameOf(item: DayItem, contact: Contact | undefined): string {
  return knownName(item, contact) ?? (item.visit && !contact?.lead ? "Customer" : "Name not known");
}

/** Call, or the way to the lead when a call must not, or may not yet, be offered. */
function Action({
  item,
  contact,
  name,
  className,
}: {
  item: DayItem;
  contact: Contact | undefined;
  name: string;
  className?: string;
}) {
  const whose = <span className="sr-only">: {name}</span>;
  const href = `/leads/${item.leadId}`;
  if (item.followup && item.followup.handler !== "ai" && contact?.allowed) {
    return (
      <a
        href={`tel:${contact.lead!.phone_e164}`}
        className={cn(buttonVariants({ variant: "primary" }), className)}
      >
        <PhoneIcon />
        Call{whose}
      </a>
    );
  }
  return (
    <Link href={href} className={cn(buttonVariants(), className)}>
      {item.visit ? "Open visit" : "Open lead"}
      {whose}
    </Link>
  );
}

function LateCard({
  item,
  more,
  contact,
  zone,
  today,
}: {
  item: Followup;
  more: number;
  contact: Contact | undefined;
  zone: string;
  today: string;
}) {
  const complete = useComplete(item.id);
  const [booking, setBooking] = useState(false);
  const name = item.customer_name ?? "Name not known";
  const first = item.customer_name?.trim().split(/\s+/)[0];
  const want = contact?.lead && requirementLine(contact.lead);
  return (
    <section
      aria-label="Overdue follow-up"
      className="flex min-w-0 flex-col gap-2.5 self-stretch rounded-[1.375rem] bg-sheet p-[1.125rem] shadow-card"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Badge tone="bad">
          <ClockIcon />
          Overdue
        </Badge>
        <span className="text-[0.8125rem] text-sub">{dueLabel(item.due_at, zone, today)}</span>
      </div>
      <div className="flex items-center gap-3">
        <Initials name={item.customer_name} leadId={item.lead_id} size={48} />
        <div className="min-w-0 flex-1">
          <Link
            href={`/leads/${item.lead_id}`}
            className={cn(
              "block font-bold leading-tight underline-offset-2 [overflow-wrap:anywhere] hover:underline",
              hasLongWord(name) ? "text-[0.875rem]" : "text-[1.0625rem]",
            )}
          >
            {name}
          </Link>
          {want && <p className="text-[0.8125rem] text-sub [overflow-wrap:anywhere]">{want}</p>}
        </div>
      </div>
      <p className="[overflow-wrap:anywhere]">{item.reason}</p>
      {item.handler === "ai" && (
        <p className="text-[0.8125rem] font-semibold">Set for the AI agent. No call has started.</p>
      )}
      <div className="mt-auto grid gap-2 pt-1">
        {contact?.allowed && item.handler !== "ai" ? (
          <>
            <a
              href={`tel:${contact.lead!.phone_e164}`}
              className={cn(buttonVariants({ variant: "primary" }), "min-h-[2.625rem]")}
            >
              <PhoneIcon />
              Call{first && !hasLongWord(first) ? ` ${first}` : ""}
            </a>
            <Button className="min-h-[2.625rem]" onClick={() => setBooking(true)}>
              Book visit
            </Button>
          </>
        ) : (
          <Link href={`/leads/${item.lead_id}`} className={cn(buttonVariants(), "min-h-[2.625rem]")}>
            Open lead
          </Link>
        )}
        <Button
          className="border-stone-300 bg-sheet hover:bg-blush"
          disabled={complete.isPending}
          onClick={() => complete.mutate()}
        >
          {complete.isPending ? "Saving…" : "Complete"}
          <span className="sr-only">
            : {FOLLOWUP_KINDS[item.kind]} {name}
          </span>
        </Button>
      </div>
      <ErrorNote error={complete.error} />
      {more > 0 && (
        <a href="#follow-ups" className="link self-center text-[0.8125rem] font-semibold">
          {more} more overdue
        </a>
      )}
      {booking && !contact?.stopped && (
        <BookingDialog leadId={item.lead_id} onClose={() => setBooking(false)} />
      )}
    </section>
  );
}

function useWidth() {
  const [width, setWidth] = useState(0);
  const observer = useRef<ResizeObserver>(null);
  const ref = useCallback((node: HTMLElement | null) => {
    observer.current?.disconnect();
    if (!node) return;
    observer.current = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.current.observe(node);
  }, []);
  return [ref, width] as const;
}

const hourLabel = (hour: number) => `${hour % 12 || 12} ${hour % 24 < 12 ? "am" : "pm"}`;
const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), max);

// Heights within the drawn line, in pixels.
const AXIS = 82;
const CARDS = 134;
const CARD_HEIGHT = 200;

interface PlanProps {
  items: DayItem[];
  contacts: Map<string, Contact>;
  now: number;
  zone: string;
}

const MORE = "link inline-flex min-h-8 items-center font-semibold";

function Line({
  items,
  calls,
  earlier,
  contacts,
  now,
  zone,
  ready,
}: PlanProps & { calls: CallItem[]; earlier: number; ready: boolean }) {
  const [ref, width] = useWidth();
  const shown = items.length > 4 ? items.slice(0, 3) : items;
  const minuteNow = minuteOfDay(now, zone);
  const minutes = [
    minuteNow,
    ...items.map((item) => minuteOfDay(isoOf(item), zone)),
    ...calls.map((call) => minuteOfDay(call.started_at, zone)),
  ];
  const from = Math.min(9, Math.floor(Math.min(...minutes) / 60));
  const to = Math.max(19, Math.ceil(Math.max(...minutes) / 60));
  const share = (minute: number) => (minute - from * 60) / ((to - from) * 60);
  const percent = (minute: number) => `${share(minute) * 100}%`;
  const step = to - from > 18 ? 3 : to - from > 11 ? 2 : 1;
  const hours = Array.from({ length: to - from + 1 }, (_, n) => from + n).filter(
    (hour) => (hour - from) % step === 0,
  );

  const x = (iso: string) => share(minuteOfDay(iso, zone)) * width;
  const cardWidth = Math.min(216, (width - 3 * 14) / 4);
  const lefts = place(
    shown.map((item) => x(isoOf(item))),
    { size: cardWidth, offset: 22, gap: 14, min: 0, max: width },
  );
  // Calls happened before now, so they keep left of its marker when there is room.
  const start = earlier > 0 ? 76 : 0;
  const nowAt = share(minuteNow) * width;
  const room = calls.length * 50;
  const callLefts = place(
    calls.map((call) => x(call.started_at)),
    { size: 46, offset: 23, gap: 4, min: start, max: nowAt - 4 - start >= room ? nowAt - 4 : width },
  );

  return (
    <div className="hidden min-w-0 xl:block">
      <div ref={ref} className="relative" style={{ height: items.length ? CARDS + CARD_HEIGHT : 124 }}>
        <span
          data-testid="day-axis"
          aria-hidden="true"
          className="absolute inset-x-0 h-2 rounded-full bg-sheet"
          style={{ top: AXIS - 4 }}
        />
        <span
          aria-hidden="true"
          className="absolute left-0 h-2 rounded-full bg-rose"
          style={{ top: AXIS - 4, width: percent(minuteNow) }}
        />
        {hours.map((hour, n) => (
          <span
            key={hour}
            className={cn(
              "absolute whitespace-nowrap text-[0.8125rem] text-stone-700",
              n > 0 && (hour === to ? "-translate-x-full" : "-translate-x-1/2"),
            )}
            style={{ top: 94, left: percent(hour * 60) }}
          >
            {hourLabel(hour)}
          </span>
        ))}
        {earlier > 0 && (
          <Link href="/calls" className={cn(MORE, "absolute left-0 top-[1.6875rem] text-[0.8125rem]")}>
            +{earlier} earlier
          </Link>
        )}
        {width > 0 &&
          calls.map((call, n) => (
            <Link
              key={call.id}
              href={`/calls/${call.id}`}
              aria-label={`${call.is_test ? "Test call" : "Call"} with ${call.customer_name ?? "name not known"}, ${time(call.started_at, zone)}`}
              title={`${call.customer_name ?? "Name not known"}, ${time(call.started_at, zone)}${call.is_test ? " (test)" : ""}`}
              className="absolute top-[1.375rem] rounded-full border-[3px] border-sheet shadow-card"
              style={{ left: callLefts[n] }}
            >
              <Initials name={call.customer_name} leadId={call.lead_id} size={40} />
            </Link>
          ))}
        <div
          data-testid="now"
          className="pointer-events-none absolute top-0 flex w-0 flex-col items-center"
          style={{ left: percent(minuteNow) }}
        >
          <span className="whitespace-nowrap rounded-full bg-ink px-2.5 py-0.5 text-[0.8125rem] font-bold text-sheet">
            <span className="sr-only">Now, </span>
            {time(new Date(now).toISOString(), zone).replace(/\s?[ap]m$/i, "")}
          </span>
          <span className="absolute w-[3px] bg-ink" style={{ top: 22, height: AXIS - 22 }} />
          <span
            className="absolute size-[1.125rem] shrink-0 rounded-full border-4 border-sheet bg-ink"
            style={{ top: AXIS - 9 }}
          />
        </div>
        {items.map((item) => (
          <span
            key={idOf(item)}
            data-testid="day-dot"
            aria-hidden="true"
            className="absolute size-[1.125rem] -translate-x-1/2 rounded-full border-4 border-sheet bg-rose"
            style={{ top: AXIS - 9, left: percent(minuteOfDay(isoOf(item), zone)) }}
          />
        ))}
        {width > 0 && (
          <>
            <svg aria-hidden="true" className="pointer-events-none absolute inset-0 size-full overflow-visible">
              {shown.map((item, n) => {
                const at = x(isoOf(item));
                const end = clamp(at, lefts[n] + 22, lefts[n] + cardWidth - 22);
                return (
                  <line
                    key={idOf(item)}
                    x1={at}
                    y1={115}
                    x2={end}
                    y2={CARDS}
                    stroke="#b77a99"
                    strokeWidth="2"
                  />
                );
              })}
            </svg>
            <ul aria-label="Coming up">
              {shown.map((item, n) => {
                const contact = contacts.get(item.leadId);
                const name = nameOf(item, contact);
                return (
                  <li
                    key={idOf(item)}
                    data-testid="day-card"
                    className="absolute flex flex-col gap-1.5 overflow-hidden rounded-[1.25rem] bg-sheet p-3.5 shadow-card"
                    style={{ left: lefts[n], top: CARDS, width: cardWidth, height: CARD_HEIGHT }}
                  >
                    <div className="flex items-center gap-2">
                      <Initials name={knownName(item, contact)} leadId={item.leadId} size={36} />
                      <b
                        className={cn(
                          "line-clamp-2 min-w-0 leading-tight [overflow-wrap:anywhere]",
                          hasLongWord(name) && "text-[0.75rem]",
                        )}
                      >
                        {name}
                      </b>
                    </div>
                    <p className="text-[0.8125rem]">
                      <b>{time(isoOf(item), zone)}</b> <span className="text-sub">{kindOf(item, now)}</span>
                    </p>
                    <p className="line-clamp-2 text-[0.8125rem] text-sub [overflow-wrap:anywhere]">
                      {aboutOf(item)}
                    </p>
                    <Action item={item} contact={contact} name={name} className="mt-auto" />
                  </li>
                );
              })}
            </ul>
          </>
        )}
      </div>
      {items.length > shown.length && (
        <p className="mt-2 text-right">
          <a href="#lists" className={MORE}>
            {items.length - shown.length} more today
          </a>
        </p>
      )}
      {ready && !items.length && <p className="font-medium">Nothing else planned today.</p>}
    </div>
  );
}

const DOT = "absolute -left-[1.625rem] size-[1.125rem] rounded-full border-4 border-sheet";

function Stack({ items, contacts, now, zone, ready }: PlanProps & { ready: boolean }) {
  return (
    <div className="xl:hidden">
      <div className="relative pl-[1.625rem]">
        <span aria-hidden="true" className="absolute bottom-2 left-1.5 top-1 w-1.5 rounded-full bg-sheet" />
        <p className="relative font-bold">
          <span aria-hidden="true" className={cn(DOT, "top-0.5 bg-ink")} />
          Now, {time(new Date(now).toISOString(), zone)}
        </p>
        <ul aria-label="Coming up" className="mt-3 grid gap-3 md:grid-cols-1">
          {items.slice(0, 4).map((item) => {
            const contact = contacts.get(item.leadId);
            const name = nameOf(item, contact);
            return (
              <li key={idOf(item)} className="relative rounded-[1.25rem] bg-sheet p-3.5">
                <span aria-hidden="true" className={cn(DOT, "top-[1.125rem] bg-rose")} />
                <div className="flex items-center gap-3">
                  <Initials name={knownName(item, contact)} leadId={item.leadId} size={42} />
                  <div className="min-w-0 flex-1">
                    <b
                      className={cn(
                        "block leading-tight [overflow-wrap:anywhere]",
                        hasLongWord(name) && "text-[0.8125rem]",
                      )}
                    >
                      {name}
                    </b>
                    <p className="text-[0.8125rem]">
                      <b>{time(isoOf(item), zone)}</b> <span className="text-sub">{kindOf(item, now)}</span>
                    </p>
                  </div>
                </div>
                <p className="mb-2.5 mt-2 text-[0.8125rem] text-sub [overflow-wrap:anywhere]">
                  {aboutOf(item)}
                </p>
                <Action item={item} contact={contact} name={name} />
              </li>
            );
          })}
        </ul>
        {items.length > 4 && (
          <p className="mt-2">
            <a href="#lists" className={MORE}>
              {items.length - 4} more today
            </a>
          </p>
        )}
        {ready && !items.length && <p className="mt-3 font-medium">Nothing else planned today.</p>}
      </div>
    </div>
  );
}

export function DayPanel({
  overdue,
  items,
  calls,
  earlier,
  now,
  zone,
  ready,
  error,
  retry,
}: {
  overdue: Followup[];
  items: DayItem[];
  /** Today's calls that are known, in any order. */
  calls: CallItem[];
  /** How many more of today's calls there are. */
  earlier: number;
  now: number;
  zone: string;
  /** Both today's follow-ups and visits have been read. */
  ready: boolean;
  error: unknown;
  retry: () => void;
}) {
  const late = overdue[0];
  const contacts = useContacts([
    ...(late ? [late.lead_id] : []),
    ...items.slice(0, 4).map((item) => item.leadId),
  ]);
  const ordered = [...calls].sort((a, b) => Date.parse(a.started_at) - Date.parse(b.started_at));
  return (
    <section aria-label="Today" className="day-ground rounded-[1.625rem] p-4 md:p-6 xl:rounded-[1.875rem]">
      <ErrorNote error={error} retry={retry} />
      {!ready && !error && <Loading what="Loading today" />}
      <div className={cn("grid gap-4 xl:gap-[1.625rem]", late && "xl:grid-cols-[16.875rem_minmax(0,1fr)]")}>
        {late && (
          <LateCard
            key={late.id}
            item={late}
            more={overdue.length - 1}
            contact={contacts.get(late.lead_id)}
            zone={zone}
            today={dayOf(new Date(now), zone)}
          />
        )}
        <Line
          items={items}
          calls={ordered}
          earlier={earlier}
          contacts={contacts}
          now={now}
          zone={zone}
          ready={ready}
        />
        <Stack items={items} contacts={contacts} now={now} zone={zone} ready={ready} />
      </div>
    </section>
  );
}
