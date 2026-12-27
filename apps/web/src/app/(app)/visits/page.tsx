"use client";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/card";
import { Field } from "@/components/ui/field";
import { Empty, ErrorNote, Loading } from "@/components/ui/states";
import { VisitList } from "@/components/visits";
import { api, query } from "@/lib/api";
import { addDays, dayLabel, dayOf, zonedIso } from "@/lib/format";
import { useLeadNames } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { Visit } from "@/lib/types";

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

  return (
    <>
      <PageHeader title="Visits">
        {dayLabel(start)} to {dayLabel(addDays(start, 6))}
      </PageHeader>
      <div className="mb-4 flex flex-wrap items-end gap-2">
        <Button onClick={() => setStart(addDays(start, -7))}>Previous 7 days</Button>
        <Button onClick={() => setStart(today)} disabled={start === today}>
          From today
        </Button>
        <Button onClick={() => setStart(addDays(start, 7))}>Next 7 days</Button>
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
      {visits.isLoading && <Loading what="Loading visits" />}
      <ErrorNote error={visits.error} retry={() => void visits.refetch()} />
      {visits.data && !visits.data.items.length && (
        <Empty>No visits in these 7 days. Book one from a lead.</Empty>
      )}
      {visits.data &&
        days.map((day) => {
          const list = visits.data.items.filter((v) => dayOf(v.starts_at, zone) === day);
          if (!list.length) return null;
          return (
            <section key={day} className="mb-3 rounded-lg border border-stone-300 bg-white px-3">
              <h2 className="border-b border-stone-200 py-2 text-base font-semibold">
                {dayLabel(day)}
              </h2>
              <VisitList visits={list} names={names} />
            </section>
          );
        })}
    </>
  );
}
