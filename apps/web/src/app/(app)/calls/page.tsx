"use client";

import { CallDays } from "@/components/calls";
import { LiveCalls } from "@/components/live-calls";
import { TalkToAgent } from "@/components/talk-dialog";
import { PageHeader } from "@/components/ui/card";
import { Empty, ErrorNote, Loading, LoadMore } from "@/components/ui/states";
import { dayOf } from "@/lib/format";
import { pollPending, useNow, usePaged } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { CallItem } from "@/lib/types";

export default function CallsPage() {
  const { zone } = useMe();
  const today = dayOf(new Date(useNow()), zone);
  const calls = usePaged<CallItem>(["calls", "all"], "/calls", {}, pollPending);
  return (
    <>
      <PageHeader title="Calls" action={<TalkToAgent />}>
        Newest first. Open a call to read what was said.
      </PageHeader>
      <LiveCalls />
      {calls.isLoading && <Loading what="Loading calls" />}
      <ErrorNote error={calls.error} retry={() => void calls.refetch()} />
      {calls.data && !calls.items.length && (
        <Empty>No calls yet. Calls appear here with their summaries.</Empty>
      )}
      <CallDays calls={calls.items} zone={zone} today={today} />
      <LoadMore list={calls} />
    </>
  );
}
