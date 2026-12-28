"use client";

import { useInfiniteQuery, useQueries, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, query } from "./api";
import { pollFollowups } from "./refresh";
import { useMe } from "./session";
import type { CallItem, Lead, LeadDetail, Page, Property, User } from "./types";

/** Follows next_cursor one page at a time. */
export function usePaged<T>(
  key: unknown[],
  path: string,
  params: Record<string, string | number | undefined>,
  refetchInterval?: (items: T[]) => number | false,
) {
  const result = useInfiniteQuery({
    queryKey: key,
    queryFn: ({ pageParam }) => api<Page<T>>(path + query({ ...params, cursor: pageParam })),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    refetchInterval: refetchInterval
      ? (q) => refetchInterval(q.state.data?.pages.flatMap((p) => p.items) ?? [])
      : false,
  });
  return { ...result, items: result.data?.pages.flatMap((page) => page.items) ?? [] };
}

export const POLL_MS = 3000;

export const pollPending = (items: CallItem[]) =>
  items.some((call) => call.summary?.status === "pending") ? POLL_MS : false;

export function useLead(id: string) {
  return useQuery({
    queryKey: ["lead", id],
    queryFn: () => api<LeadDetail>(`/leads/${id}`),
    refetchInterval: (q) => pollFollowups(q.state.data?.followups ?? []),
  });
}

function useLeadQueries(ids: string[]) {
  const unique = [...new Set(ids)];
  const results = useQueries({
    queries: unique.map((id) => ({
      queryKey: ["lead", id],
      queryFn: () => api<LeadDetail>(`/leads/${id}`),
    })),
  });
  return unique.map((id, index) => [id, results[index]] as const);
}

/** Visits carry no customer name, so it is read from each lead. */
export function useLeadNames(ids: string[]): Map<string, string> {
  const names = new Map<string, string>();
  for (const [id, result] of useLeadQueries(ids)) {
    const lead = result.data?.lead;
    if (lead) names.set(id, lead.name ?? "Name not known");
  }
  return names;
}

export interface Contact {
  lead: Lead | undefined;
  /** The lead is known to be marked do-not-contact. */
  stopped: boolean;
  /**
   * Call and Book visit may be offered. Only for an up-to-date lead that is not marked: never
   * while it is loading or being read again, nor after that failed.
   */
  allowed: boolean;
}

export function useContacts(ids: string[]): Map<string, Contact> {
  return new Map(
    useLeadQueries(ids).map(([id, result]) => {
      const lead = result.data?.lead;
      const stopped = Boolean(lead?.do_not_contact_at) || lead?.status === "do_not_contact";
      const current = result.isSuccess && result.fetchStatus === "idle";
      return [id, { lead, stopped, allowed: current && Boolean(lead) && !stopped }];
    }),
  );
}

/** The time now in milliseconds, moving on at each new minute. */
export function useNow(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    const tick = () => {
      setNow(Date.now());
      timer = setTimeout(tick, 60_000 - (Date.now() % 60_000));
    };
    timer = setTimeout(tick, 60_000 - (Date.now() % 60_000));
    return () => clearTimeout(timer);
  }, []);
  return now;
}

/** Only admins may list users. */
export function useUsers() {
  const { isAdmin } = useMe();
  return useQuery({ queryKey: ["users"], queryFn: () => api<User[]>("/users"), enabled: isAdmin });
}

export function useAssigneeName() {
  const { user } = useMe();
  const users = useUsers();
  return (id: string | null) => {
    if (!id) return "Not assigned";
    if (id === user.id) return "You";
    return users.data?.find((item) => item.id === id)?.full_name ?? "Another salesperson";
  };
}

/** Every listing that can be visited. */
export function useOpenProperties(enabled: boolean) {
  return useQuery({
    queryKey: ["properties", "open"],
    enabled,
    queryFn: async () => {
      const items: Property[] = [];
      let cursor: string | null = null;
      do {
        const page: Page<Property> = await api(
          `/properties${query({ published: true, available: true, limit: 100, cursor })}`,
        );
        items.push(...page.items);
        cursor = page.next_cursor;
      } while (cursor);
      return items;
    },
  });
}
