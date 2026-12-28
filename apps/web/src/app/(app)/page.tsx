"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useCallback, useState } from "react";
import { CallTiles } from "@/components/calls";
import { DayPanel, planDay } from "@/components/day-line";
import { FollowupList } from "@/components/followups";
import { LiveCalls } from "@/components/live-calls";
import { Stages } from "@/components/stages";
import { Trend } from "@/components/trend";
import { Card, PageHeader } from "@/components/ui/card";
import { Empty, ErrorNote, Loading } from "@/components/ui/states";
import { VisitList } from "@/components/visits";
import { api, ApiError, query } from "@/lib/api";
import { addDays, dayLabel, dayOf, zonedIso } from "@/lib/format";
import { pollPending, useLeadNames, useNow } from "@/lib/queries";
import { pollFollowups, useFollowupChange } from "@/lib/refresh";
import { useMe } from "@/lib/session";
import { type CallItem, type Dashboard, type Followup, type Visit } from "@/lib/types";

const SHOWN = 8;

const count = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;

export default function DashboardPage() {
  const { zone, demo } = useMe();
  // The signed-in layout renders only in the browser, so the clock cannot upset hydration.
  const now = useNow();
  const today = dayOf(new Date(now), zone);
  const [allFollowups, setAllFollowups] = useState(false);
  const dashboard = useQuery({
    queryKey: ["dashboard"],
    queryFn: () => api<Dashboard>("/dashboard"),
    refetchInterval: (q) => pollPending(q.state.data?.recent_calls ?? []),
  });
  // Older servers have no /dashboard: the two lists then come from their own routes.
  const missing = dashboard.error instanceof ApiError && dashboard.error.code === "unavailable";
  const [from] = useState(() => new Date().toISOString());
  const [to] = useState(() => new Date(Date.now() + 7 * 86_400_000).toISOString());
  const visits = useQuery({
    queryKey: ["visits", "upcoming"],
    enabled: missing,
    queryFn: () => api<{ items: Visit[] }>(`/visits${query({ from, to })}`),
  });
  const calls = useQuery({
    queryKey: ["calls", "recent"],
    enabled: missing,
    queryFn: () => api<{ items: CallItem[] }>("/calls?limit=5"),
    refetchInterval: (q) => pollPending(q.state.data?.items ?? []),
  });
  const followups = useQuery({
    queryKey: ["followups"],
    queryFn: () => api<{ items: Followup[] }>("/followups?limit=200"),
    refetchInterval: (q) => pollFollowups(q.state.data?.items ?? []),
  });
  const client = useQueryClient();
  const refreshCounts = useCallback(
    () => void client.invalidateQueries({ queryKey: ["dashboard"] }),
    [client],
  );
  useFollowupChange(followups.data?.items, refreshCounts);

  const data = dashboard.data;
  const upcoming =
    data?.upcoming_visits ?? visits.data?.items.filter((v) => v.status === "booked");
  const recent = data?.recent_calls ?? calls.data?.items;
  const names = useLeadNames((upcoming ?? []).map((v) => v.lead_id));

  // The dashboard holds only the next few visits; the day line needs all of today's.
  const todays = useQuery({
    queryKey: ["visits", "day", today],
    queryFn: () =>
      api<{ items: Visit[] }>(
        `/visits${query({
          from: zonedIso(today, "00:00", zone),
          to: zonedIso(addDays(today, 1), "00:00", zone),
        })}`,
      ),
  });
  const plan = planDay(followups.data?.items ?? [], todays.data?.items ?? [], now, zone);
  const ready = Boolean(followups.data && todays.data);
  const todaysCalls = (recent ?? []).filter((c) => dayOf(c.started_at, zone) === today);
  const late = plan.overdue.length;
  const dueCount = late + plan.items.filter((item) => item.followup).length;
  const visitCount = plan.items.filter((item) => item.visit).length;

  return (
    <>
      <PageHeader title={dayLabel(today)}>
        {ready && (
          <p className="text-base">
            {count(visitCount, "visit")} and {count(dueCount, "follow-up")}.
            {late > 0 && ` ${late} ${late === 1 ? "is" : "are"} overdue.`}
          </p>
        )}
        {demo && (
          <p className="flex flex-wrap items-center gap-x-2">
            Demo company with sample data
            <Link href="/guide" className="link inline-flex items-center font-semibold max-md:min-h-11">
              Open the demo guide
            </Link>
          </p>
        )}
      </PageHeader>
      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 md:gap-[1.375rem]">
        <LiveCalls />
        <DayPanel
          overdue={plan.overdue}
          items={plan.items}
          calls={todaysCalls}
          earlier={Math.max(0, (data?.today.calls ?? 0) - todaysCalls.length)}
          now={now}
          zone={zone}
          ready={ready}
          error={followups.error ?? todays.error}
          retry={() => {
            void followups.refetch();
            void todays.refetch();
          }}
        />
        {dashboard.isLoading && <Loading what="Loading numbers" />}
        {missing ? (
          <p className="text-stone-600">Daily numbers are not available from the server yet.</p>
        ) : (
          <ErrorNote error={dashboard.error} retry={() => void dashboard.refetch()} />
        )}
        {data && (
          <div className="grid grid-cols-[minmax(0,1fr)] gap-4 md:gap-[1.375rem] xl:grid-cols-[minmax(0,1fr)_minmax(0,1.35fr)]">
            <Trend data={data} />
            <Stages counts={data.leads_by_status} />
          </div>
        )}
        <div id="lists" className="grid grid-cols-[minmax(0,1fr)] gap-4 md:gap-[1.375rem] lg:grid-cols-2">
          <Card
            id="follow-ups"
            title="Follow-ups to do"
            action={
              data && (
                <p className="tabular-nums">
                  {data.open_followups} open,{" "}
                  <span className={data.overdue_followups ? "font-semibold text-danger" : undefined}>
                    {data.overdue_followups} overdue
                  </span>
                </p>
              )
            }
          >
            {followups.isLoading && <Loading />}
            <ErrorNote error={followups.error} retry={() => void followups.refetch()} />
            {followups.data && (
              <>
                <FollowupList
                  items={followups.data.items.slice(0, allFollowups ? undefined : SHOWN)}
                  withCustomer
                />
                {followups.data.items.length > SHOWN && !allFollowups && (
                  <button
                    type="button"
                    className="mt-2 py-1 text-accent underline"
                    onClick={() => setAllFollowups(true)}
                  >
                    Show all {followups.data.items.length}
                  </button>
                )}
              </>
            )}
          </Card>
          <Card title="Upcoming visits">
            {(visits.isLoading || dashboard.isLoading) && <Loading />}
            <ErrorNote error={visits.error} retry={() => void visits.refetch()} />
            {upcoming &&
              (upcoming.length ? (
                <VisitList visits={upcoming} names={names} />
              ) : (
                <Empty>No visits coming up. Booked visits appear here.</Empty>
              ))}
          </Card>
        </div>
        <Card title="Recent calls">
          {(calls.isLoading || dashboard.isLoading) && <Loading />}
          <ErrorNote error={calls.error} retry={() => void calls.refetch()} />
          {recent &&
            (recent.length ? (
              <CallTiles calls={recent} zone={zone} today={today} />
            ) : (
              <Empty>No calls yet. Calls appear here with their summaries.</Empty>
            ))}
        </Card>
      </div>
    </>
  );
}
