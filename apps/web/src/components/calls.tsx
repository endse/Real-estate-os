import Link from "next/link";
import { dateTime, duration, words } from "@/lib/format";
import type { CallItem, Summary } from "@/lib/types";
import { Badge } from "./ui/badge";

export function InterestBadge({ summary }: { summary: Summary | null | undefined }) {
  if (summary?.status !== "done" || !summary.interest) return null;
  const tone = { hot: "bad", warm: "warn", cold: "accent", unknown: "neutral" } as const;
  const label = summary.interest === "unknown" ? "Interest unknown" : words(summary.interest);
  return <Badge tone={tone[summary.interest]}>{label}</Badge>;
}

export function summaryLine(summary: Summary | null | undefined): string {
  if (!summary) return "No summary";
  if (summary.status === "pending") return "Summary is being written…";
  if (summary.status === "failed") return "Summary failed. Open the call to retry.";
  if (summary.status === "skipped") return "No summary for this call";
  return summary.text || "No summary";
}

/** Rows that read as a table on wide screens and stack on narrow ones. */
export function CallList({ calls, zone }: { calls: CallItem[]; zone: string }) {
  return (
    <ul className="divide-y divide-stone-200">
      {calls.map((call) => (
        <li
          key={call.id}
          className="grid gap-x-4 gap-y-1 py-2.5 md:grid-cols-[11rem_minmax(0,12rem)_6rem_minmax(0,1fr)] md:items-start"
        >
          <Link href={`/calls/${call.id}`} className="link font-medium">
            {dateTime(call.started_at, zone)}
          </Link>
          <span className="min-w-0 break-words">
            {call.customer_name ?? "Name not known"}
            <span className="block text-xs text-stone-600">
              {words(call.direction)} · {duration(call.started_at, call.ended_at)}
            </span>
          </span>
          <span>
            <InterestBadge summary={call.summary} />
          </span>
          <span className="line-clamp-2 min-w-0 break-words text-stone-700">
            {summaryLine(call.summary)}
          </span>
        </li>
      ))}
    </ul>
  );
}
