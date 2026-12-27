"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { CallList } from "@/components/calls";
import { FollowupList } from "@/components/followups";
import { Card, PageHeader } from "@/components/ui/card";
import { Empty, ErrorNote, Loading } from "@/components/ui/states";
import { VisitList } from "@/components/visits";
import { api, ApiError, query } from "@/lib/api";
import { statusLabel } from "@/lib/format";
import { pollPending, useLeadNames } from "@/lib/queries";
import { useMe } from "@/lib/session";
import { type CallItem, type Dashboard, type Followup, LEAD_STATUSES, type Visit } from "@/lib/types";

const SHOWN = 8;

export default function DashboardPage() {
  const { zone } = useMe();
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
  });

  const data = dashboard.data;
  const upcoming =
    data?.upcoming_visits ?? visits.data?.items.filter((v) => v.status === "booked");
  const recent = data?.recent_calls ?? calls.data?.items;
  const names = useLeadNames((upcoming ?? []).map((v) => v.lead_id));

  return (
    <>
      <PageHeader title="Dashboard" />
      {dashboard.isLoading && <Loading what="Loading numbers" />}
      {missing ? (
        <p className="mb-4 text-stone-600">Daily numbers are not available from the server yet.</p>
      ) : (
        <ErrorNote error={dashboard.error} retry={() => void dashboard.refetch()} />
      )}
      {data && (
        <div className="mb-4 grid gap-4 lg:grid-cols-2">
          <Card title="Activity">
            <table className="w-full">
              <thead>
                <tr className="text-xs text-stone-600">
                  <th className="text-left font-semibold">
                    <span className="sr-only">Measure</span>
                  </th>
                  <th className="w-20 text-right font-semibold">Today</th>
                  <th className="w-24 text-right font-semibold">Last 7 days</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-stone-200">
                {(
                  [
                    ["calls", "Calls"],
                    ["new_leads", "New leads"],
                    ["visits_booked", "Visits booked"],
                  ] as const
                ).map(([key, label]) => (
                  <tr key={key}>
                    <th scope="row" className="py-1.5 text-left font-normal">
                      {label}
                    </th>
                    <td className="text-right text-lg font-semibold tabular-nums">
                      {data.today[key]}
                    </td>
                    <td className="text-right text-lg tabular-nums">{data.last_7_days[key]}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </Card>
          <Card title="Leads by status">
            <p className="mb-2">
              <strong>{data.open_followups}</strong> open follow-ups,{" "}
              <strong className={data.overdue_followups ? "text-red-800" : undefined}>
                {data.overdue_followups} overdue
              </strong>
            </p>
            <ul className="grid grid-cols-2 gap-x-6 sm:grid-cols-3">
              {LEAD_STATUSES.filter((status) => data.leads_by_status[status]).map((status) => (
                <li key={status} className="flex justify-between gap-2 py-1">
                  <Link href={`/leads?status=${status}`} className="link">
                    {statusLabel(status)}
                  </Link>
                  <span className="tabular-nums">{data.leads_by_status[status]}</span>
                </li>
              ))}
            </ul>
          </Card>
        </div>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Follow-ups to do">
          {followups.isLoading && <Loading />}
          <ErrorNote error={followups.error} retry={() => void followups.refetch()} />
          {followups.data && (
            <>
              <FollowupList
                items={followups.data.items.slice(0, allFollowups ? undefined : SHOWN)}
                withCustomer
              />
              {followups.data.items.length > SHOWN && !allFollowups && (
                <button type="button" className="mt-2 text-accent underline" onClick={() => setAllFollowups(true)}>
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
              <Empty>No visits coming up.</Empty>
            ))}
        </Card>
        <Card title="Recent calls" className="lg:col-span-2">
          {(calls.isLoading || dashboard.isLoading) && <Loading />}
          <ErrorNote error={calls.error} retry={() => void calls.refetch()} />
          {recent &&
            (recent.length ? <CallList calls={recent} zone={zone} /> : <Empty>No calls yet.</Empty>)}
        </Card>
      </div>
    </>
  );
}
