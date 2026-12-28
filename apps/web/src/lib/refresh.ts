import type { QueryClient } from "@tanstack/react-query";

/** What a finished call may have changed. */
export function refreshAfterCall(client: QueryClient) {
  for (const key of ["calls", "call", "dashboard", "leads", "lead", "visits", "followups"]) {
    void client.invalidateQueries({ queryKey: [key] });
  }
}
