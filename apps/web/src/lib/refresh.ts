import type { QueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { POLL_MS } from "./queries";
import type { Followup } from "./types";

/** The AI has a call for it that is waiting, ringing or under way. */
export function aiActive(item: Followup): boolean {
  const status = item.ai_call?.status;
  return item.handler === "ai" && (status === "queued" || status === "dialing" || status === "in_call");
}

/** When it is next to happen: a waiting AI call has its own time. */
export function nextTime(item: Followup): string {
  const waiting = item.handler === "ai" && item.ai_call?.status === "queued";
  return (waiting && item.ai_call?.next_attempt_at) || item.due_at;
}

/** Poll while an AI call is due or under way; otherwise wake when the next one falls due. */
export function pollFollowups(items: Followup[], now = Date.now()): number | false {
  const waits = items
    .filter((item) => item.handler === "ai")
    .map((item) => {
      const status = item.ai_call?.status;
      if (status === "dialing" || status === "in_call") return POLL_MS;
      return Math.max(POLL_MS, Date.parse(nextTime(item)) - now);
    });
  return waits.length ? Math.min(3_600_000, ...waits) : false;
}

/** Runs when a follow-up changes hands or its AI call moves on, not on the first read. */
export function useFollowupChange(items: Followup[] | undefined, run: () => void) {
  const now = items
    ?.map((f) => `${f.id}:${f.handler}:${f.ai_call?.callback_id}:${f.ai_call?.status}`)
    .join();
  const before = useRef(now);
  useEffect(() => {
    if (before.current !== undefined && before.current !== now) run();
    before.current = now;
  }, [now, run]);
}

/** What a finished call may have changed. */
export function refreshAfterCall(client: QueryClient) {
  for (const key of ["calls", "call", "dashboard", "leads", "lead", "visits", "followups"]) {
    void client.invalidateQueries({ queryKey: [key] });
  }
}
