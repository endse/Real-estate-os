"use client";

import { CallList } from "@/components/calls";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/card";
import { Empty, ErrorNote, Loading } from "@/components/ui/states";
import { pollPending, usePaged } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { CallItem } from "@/lib/types";

export default function CallsPage() {
  const { zone } = useMe();
  const calls = usePaged<CallItem>(["calls", "all"], "/calls", {}, pollPending);
  return (
    <>
      <PageHeader title="Calls">Newest first. Open a call to read what was said.</PageHeader>
      {calls.isLoading && <Loading what="Loading calls" />}
      <ErrorNote error={calls.error} retry={() => void calls.refetch()} />
      {calls.data && !calls.items.length && <Empty>No calls yet.</Empty>}
      {calls.items.length > 0 && (
        <div className="rounded-lg border border-stone-300 bg-white px-3">
          <CallList calls={calls.items} zone={zone} />
        </div>
      )}
      {calls.hasNextPage && (
        <Button
          className="mt-3"
          disabled={calls.isFetchingNextPage}
          onClick={() => void calls.fetchNextPage()}
        >
          {calls.isFetchingNextPage ? "Loading…" : "Load more"}
        </Button>
      )}
    </>
  );
}
