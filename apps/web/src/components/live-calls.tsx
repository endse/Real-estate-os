"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useRef } from "react";
import { api } from "@/lib/api";
import { refreshAfterCall } from "@/lib/refresh";
import type { LiveCall } from "@/lib/types";
import { TestBadge } from "./calls";
import { Elapsed } from "./elapsed";
import { Initials } from "./initials";

export const LIVE_MS = 5000;

/** "On a call now", checked while the page is visible. Says nothing if it cannot check. */
export function LiveCalls() {
  const client = useQueryClient();
  const live = useQuery({
    queryKey: ["live-calls"],
    queryFn: () => api<{ items: LiveCall[] }>("/calls/live"),
    refetchInterval: LIVE_MS,
    staleTime: 0,
    retry: false,
  });
  const seen = useRef<string[]>([]);
  const items = live.data?.items;

  useEffect(() => {
    if (!items) return;
    const ids = items.map((call) => call.id);
    const ended = seen.current.some((id) => !ids.includes(id));
    seen.current = ids;
    if (ended) refreshAfterCall(client);
  }, [items, client]);

  if (live.isError || !items?.length) return null;
  return (
    <section aria-label="On a call now" className="mb-4 rounded-lg bg-sheet p-[1.125rem] shadow-card last:mb-0">
      <h2 className="section-title mb-2">On a call now</h2>
      <ul className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,16rem),1fr))] gap-2.5">
        {items.map((call) => (
          <li key={call.id} className="relative flex min-w-0 items-center gap-3 rounded-md bg-blush p-3">
            <Initials name={call.lead_name} leadId={call.lead_id} />
            <div className="min-w-0 flex-1">
              <Link
                href={`/calls/${call.id}`}
                className="font-bold [overflow-wrap:anywhere] after:absolute after:inset-0 after:rounded-md hover:underline"
              >
                {call.lead_name ?? "Unknown caller"}
              </Link>
              <p className="text-[0.8125rem] text-sub">
                <Elapsed since={Date.parse(call.started_at)} />
              </p>
            </div>
            <TestBadge call={call} />
          </li>
        ))}
      </ul>
    </section>
  );
}
