"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { api } from "@/lib/api";
import { dateTime, FOLLOWUP_KINDS } from "@/lib/format";
import { useMe } from "@/lib/session";
import type { Followup } from "@/lib/types";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Empty, ErrorNote } from "./ui/states";

export function useComplete(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api(`/followups/${id}/complete`, { method: "POST" }),
    onSuccess: () => client.invalidateQueries(),
  });
}

function Row({ item, withCustomer }: { item: Followup; withCustomer: boolean }) {
  const { zone } = useMe();
  const complete = useComplete(item.id);
  const who = item.customer_name ?? "Name not known";
  return (
    <li className="flex flex-wrap items-start justify-between gap-2 rounded-md bg-blush p-3.5">
      <div className="min-w-0 flex-1 basis-52">
        <p className="flex flex-wrap items-center gap-2">
          {withCustomer && (
            <Link href={`/leads/${item.lead_id}`} className="link min-w-0 font-semibold [overflow-wrap:anywhere]">
              {who}
            </Link>
          )}
          <span className="font-medium">{FOLLOWUP_KINDS[item.kind] ?? item.kind}</span>
          {item.overdue && <Badge tone="bad">Overdue</Badge>}
        </p>
        <p className="[overflow-wrap:anywhere]">{item.reason}</p>
        <p className="text-[0.8125rem] text-stone-600">Due {dateTime(item.due_at, zone)}</p>
        <ErrorNote error={complete.error} />
      </div>
      <Button disabled={complete.isPending} onClick={() => complete.mutate()}>
        {complete.isPending ? "Saving…" : "Complete"}
        <span className="sr-only">
          : {FOLLOWUP_KINDS[item.kind]} {withCustomer ? who : ""}
        </span>
      </Button>
    </li>
  );
}

export function FollowupList({
  items,
  withCustomer = false,
}: {
  items: Followup[];
  withCustomer?: boolean;
}) {
  if (!items.length) return <Empty>No follow-ups waiting. New ones appear here.</Empty>;
  return (
    <ul className="grid grid-cols-[minmax(0,1fr)] gap-2.5">
      {items.map((item) => (
        <Row key={item.id} item={item} withCustomer={withCustomer} />
      ))}
    </ul>
  );
}
