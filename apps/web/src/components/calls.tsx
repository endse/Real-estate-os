import Link from "next/link";
import {
  addDays,
  dateTime,
  dayLabel,
  dayOf,
  duration,
  shortDuration,
  time,
  words,
} from "@/lib/format";
import type { CallItem, Summary } from "@/lib/types";
import { cn } from "@/lib/utils";
import { hasLongWord, Initials } from "./initials";
import { Badge } from "./ui/badge";

export function InterestBadge({ summary }: { summary: Summary | null | undefined }) {
  if (summary?.status !== "done" || !summary.interest) return null;
  const tone = { hot: "hot", warm: "warm", cold: "cold", unknown: "neutral" } as const;
  const label = summary.interest === "unknown" ? "Interest unknown" : words(summary.interest);
  return <Badge tone={tone[summary.interest]}>{label}</Badge>;
}

export const TestBadge = ({ call }: { call: { is_test?: boolean } }) =>
  call.is_test ? <Badge>Test</Badge> : null;

export const SampleBadge = ({ call }: { call: { sample?: boolean } }) =>
  call.sample ? <Badge>Sample</Badge> : null;

export function summaryLine(summary: Summary | null | undefined): string {
  if (!summary) return "No summary";
  if (summary.status === "pending") return "Summary is being written…";
  if (summary.status === "failed") return "Summary failed. Open the call to retry.";
  if (summary.status === "skipped") return "No summary for this call";
  return summary.text || "No summary";
}

/** Recent calls as tiles; the whole tile opens the call. */
export function CallTiles({ calls, zone, today }: { calls: CallItem[]; zone: string; today: string }) {
  return (
    <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,16rem),1fr))] gap-2.5 md:gap-[1.125rem]">
      {calls.map((call) => {
        const name = call.customer_name ?? "Name not known";
        const format = dayOf(call.started_at, zone) === today ? time : dateTime;
        return (
          <li key={call.id} className="relative min-w-0 rounded-md bg-blush p-4">
            <div className="flex items-center gap-3">
              <Initials name={call.customer_name} leadId={call.lead_id} />
              <div className="min-w-0 flex-1">
                <p
                  className={cn(
                    "font-bold leading-tight [overflow-wrap:anywhere]",
                    hasLongWord(name, 11) && "text-[0.8125rem]",
                  )}
                >
                  {name}
                </p>
                <Link
                  href={`/calls/${call.id}`}
                  className="text-[0.8125rem] text-sub after:absolute after:inset-0 after:rounded-md hover:underline"
                >
                  {format(call.started_at, zone)}, {shortDuration(call.started_at, call.ended_at)}
                </Link>
              </div>
              <div className="flex shrink-0 flex-col items-end gap-1">
                <InterestBadge summary={call.summary} />
                <TestBadge call={call} />
                <SampleBadge call={call} />
              </div>
            </div>
            <p className="mt-2.5 line-clamp-3 [overflow-wrap:anywhere]">{summaryLine(call.summary)}</p>
          </li>
        );
      })}
    </ul>
  );
}

/** Rows that read as a table on wide screens and stack on narrow ones. */
export function CallList({ calls, zone }: { calls: CallItem[]; zone: string }) {
  return (
    <ul className="@container divide-y divide-stone-200">
      {calls.map((call) => (
        <li
          key={call.id}
          className="grid gap-x-4 gap-y-1 py-2.5 @2xl:grid-cols-[11rem_minmax(0,12rem)_6rem_minmax(0,1fr)] @2xl:items-start"
        >
          <Link href={`/calls/${call.id}`} className="link font-medium">
            {dateTime(call.started_at, zone)}
          </Link>
          <span className="min-w-0 [overflow-wrap:anywhere]">
            {call.customer_name ?? "Name not known"}
            <span className="block text-xs text-stone-600">
              {words(call.direction)} · {duration(call.started_at, call.ended_at)}
            </span>
          </span>
          <span className="flex flex-wrap gap-1">
            <InterestBadge summary={call.summary} />
            <TestBadge call={call} />
            <SampleBadge call={call} />
          </span>
          <span className="line-clamp-2 min-w-0 [overflow-wrap:anywhere] text-stone-700">
            {summaryLine(call.summary)}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** Calls under the day they were made on the organisation's clock, in the order given. */
export function CallDays({ calls, zone, today }: { calls: CallItem[]; zone: string; today: string }) {
  const days = new Map<string, CallItem[]>();
  for (const call of calls) {
    const day = dayOf(call.started_at, zone);
    days.set(day, [...(days.get(day) ?? []), call]);
  }
  return (
    <div className="flex flex-col gap-5 md:gap-7">
      {[...days].map(([day, list]) => {
        const near = day === today ? "Today" : day === addDays(today, -1) ? "Yesterday" : null;
        return (
          <section key={day} aria-labelledby={`calls-${day}`}>
            <div className="mb-2.5 flex flex-wrap items-center gap-x-3 gap-y-1">
              <h2 id={`calls-${day}`} className="section-title">
                {dayLabel(day)}
              </h2>
              {near && <Badge tone="accent">{near}</Badge>}
              <span className="text-[0.8125rem] text-sub">
                {list.length} {list.length === 1 ? "call" : "calls"}
              </span>
            </div>
            <ul className="grid grid-cols-[minmax(0,1fr)] gap-2.5">
              {list.map((call) => (
                <CallRow key={call.id} call={call} zone={zone} />
              ))}
            </ul>
          </section>
        );
      })}
    </div>
  );
}

function CallRow({ call, zone }: { call: CallItem; zone: string }) {
  const name = call.customer_name ?? "Name not known";
  return (
    <li className="relative grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-2 rounded-md bg-sheet p-4 shadow-card hover:bg-blush md:grid-cols-[minmax(0,17rem)_minmax(0,1fr)_6rem]">
      <div className="flex min-w-0 items-center gap-3">
        <Initials name={call.customer_name} leadId={call.lead_id} size={44} />
        <div className="min-w-0 flex-1">
          <Link
            href={`/calls/${call.id}`}
            className={cn(
              "stretch font-bold leading-tight [overflow-wrap:anywhere]",
              hasLongWord(name, 12) && "text-[0.8125rem]",
            )}
          >
            {name}
            <span className="sr-only">, call on {dateTime(call.started_at, zone)}</span>
          </Link>
          <p className="text-[0.8125rem] text-sub">
            <span className="font-semibold text-ink">{time(call.started_at, zone)}</span> ·{" "}
            {words(call.direction)} · {shortDuration(call.started_at, call.ended_at)}
          </p>
        </div>
      </div>
      <p className="line-clamp-2 min-w-0 [overflow-wrap:anywhere] max-md:order-last max-md:col-span-2">
        {summaryLine(call.summary)}
      </p>
      <div className="flex flex-col items-end gap-1">
        <InterestBadge summary={call.summary} />
        <TestBadge call={call} />
        <SampleBadge call={call} />
      </div>
    </li>
  );
}
