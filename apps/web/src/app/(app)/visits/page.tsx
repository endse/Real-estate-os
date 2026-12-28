"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { PageHeader, TOOLBAR } from "@/components/ui/card";
import { Field } from "@/components/ui/field";
import { Empty, ErrorNote, Loading } from "@/components/ui/states";
import { VisitList } from "@/components/visits";
import { api, query } from "@/lib/api";
import { addDays, dayLabel, dayOf, shortDate, shortDay, zonedIso } from "@/lib/format";
import { useLeadNames } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { Visit } from "@/lib/types";
import { cn } from "@/lib/utils";

/** The seven days at a glance. Cancelled visits are listed below but not counted. */
function DayTiles({
  days,
  visits,
  today,
}: {
  days: string[];
  /** Absent until loaded: no count is made up. */
  visits: Map<string, Visit[]> | undefined;
  today: string;
}) {
  return (
    <ul aria-label="Seven days" className="mb-5 grid grid-cols-7 gap-1 md:mb-7 md:gap-2.5">
      {days.map((day) => {
        const list = visits?.get(day) ?? [];
        const count = list.filter((v) => v.status !== "cancelled").length;
        const now = day === today;
        const body = (
          <>
            <span className="text-xs font-semibold">{now ? "Today" : shortDay(day)}</span>
            <span className="text-xs md:text-[0.8125rem]">
              <span className="md:hidden">{Number(day.slice(8))}</span>
              <span className="max-md:hidden">{shortDate(day)}</span>
            </span>
            <span className="font-display text-2xl font-bold leading-none tabular-nums md:text-[2rem]">
              {visits ? count : "–"}
            </span>
            <span className="text-xs max-md:sr-only">{count === 1 ? "visit" : "visits"}</span>
          </>
        );
        const tile = cn(
          "flex h-full min-h-20 flex-col items-center gap-1 rounded-md py-2.5 shadow-card",
          now ? "bg-ink text-sheet" : count ? "day-ground text-ink" : "bg-sheet text-sub",
        );
        return (
          <li key={day} className="min-w-0">
            {list.length ? (
              <a href={`#day-${day}`} className={tile}>
                {body}
              </a>
            ) : (
              <div className={tile}>{body}</div>
            )}
          </li>
        );
      })}
    </ul>
  );
}

export default function VisitsPage() {
  const { zone } = useMe();
  // Seven days from today, not a calendar week: on a Sunday that would hide tomorrow.
  const today = dayOf(new Date(), zone);
  const [start, setStart] = useState(today);
  const [mine, setMine] = useState("");
  const visits = useQuery({
    queryKey: ["visits", start, mine],
    queryFn: () =>
      api<{ items: Visit[] }>(
        `/visits${query({
          from: zonedIso(start, "00:00", zone),
          to: zonedIso(addDays(start, 7), "00:00", zone),
          assigned_user_id: mine,
        })}`,
      ),
  });
  const names = useLeadNames(visits.data?.items.map((v) => v.lead_id) ?? []);
  const days = Array.from({ length: 7 }, (_, index) => addDays(start, index));
  const byDay = new Map<string, Visit[]>();
  for (const visit of visits.data?.items ?? []) {
    const day = dayOf(visit.starts_at, zone);
    byDay.set(day, [...(byDay.get(day) ?? []), visit]);
  }

  return (
    <>
      <PageHeader title="Visits">
        {dayLabel(start)} to {dayLabel(addDays(start, 6))}
      </PageHeader>
      <div className={cn(TOOLBAR, "mb-3 flex flex-wrap items-end gap-3")}>
        <div className="grid w-full grid-cols-3 gap-2 md:flex md:w-auto">
          <Button className="px-2 md:px-4" onClick={() => setStart(addDays(start, -7))}>
            Earlier<span className="sr-only"> 7 days</span>
          </Button>
          <Button className="px-2 md:px-4" onClick={() => setStart(today)} disabled={start === today}>
            From today
          </Button>
          <Button className="px-2 md:px-4" onClick={() => setStart(addDays(start, 7))}>
            Later<span className="sr-only"> 7 days</span>
          </Button>
        </div>
        <div className="grid min-w-0 flex-1 grid-cols-2 gap-3 md:ml-auto md:max-w-sm">
          <Field label="Starting">
            {(props) => (
              <input
                {...props}
                type="date"
                value={start}
                onChange={(e) => e.target.value && setStart(e.target.value)}
              />
            )}
          </Field>
          <Field label="Whose visits">
            {(props) => (
              <select {...props} value={mine} onChange={(e) => setMine(e.target.value)}>
                <option value="">Everyone</option>
                <option value="me">Mine</option>
              </select>
            )}
          </Field>
        </div>
      </div>
      <DayTiles days={days} visits={visits.data && byDay} today={today} />
      {visits.isLoading && <Loading what="Loading visits" />}
      <ErrorNote error={visits.error} retry={() => void visits.refetch()} />
      {visits.data && !visits.data.items.length && (
        <Empty>No visits in these 7 days. Book one from a lead.</Empty>
      )}
      <div className="flex flex-col gap-5 md:gap-7">
        {days.map((day) => {
          const list = byDay.get(day);
          if (!list) return null;
          return (
            <section key={day} id={`day-${day}`} className="scroll-mt-4">
              <div className="mb-2.5 flex flex-wrap items-center gap-3">
                <h2 className="section-title">{dayLabel(day)}</h2>
                {day === today && <Badge tone="accent">Today</Badge>}
              </div>
              <VisitList visits={list} names={names} byTime />
            </section>
          );
        })}
      </div>
    </>
  );
}
