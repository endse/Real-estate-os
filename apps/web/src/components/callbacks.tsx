"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import { dateTime } from "@/lib/format";
import { POLL_MS } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { Callback, CallbackAttempt, CallbackStatus } from "@/lib/types";
import { Badge, type Tone } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { Confirm } from "./ui/dialog";
import { ErrorNote } from "./ui/states";

const STATUS: Record<CallbackStatus, [string, Tone]> = {
  queued: ["Waiting to call", "accent"],
  dialing: ["Calling now", "accent"],
  in_call: ["On the call now", "accent"],
  done: ["Spoke with the customer", "good"],
  blocked: ["The AI will not call", "warn"],
  cancelled: ["Cancelled", "neutral"],
  unreached: ["Could not reach them", "warn"],
};

const OPEN = new Set<CallbackStatus>(["queued", "dialing", "in_call"]);

const REASONS: Record<string, string> = {
  mode_off: "AI calling is switched off on this system.",
  not_enabled: "AI callbacks are switched off for your organisation, or no calling number is set.",
  no_approval: "There is no valid approval to make AI calls from your number.",
  no_consent: "There is no record that this person agreed to be called.",
  do_not_contact: "This customer asked not to be contacted. Do not call or message them.",
  not_test_number: "The system is in test mode and this number is not on the test list.",
  foreign_number: "The AI calls only Indian phone numbers, and this is not one.",
  consent_expired: "Too long has passed since the enquiry, so their consent to an AI call ran out.",
  lead_closed: "This lead is closed.",
  already_spoken: "There has already been a conversation with them since this enquiry.",
  attempts_used: "The limit on call attempts for this customer has been reached.",
  cancelled_by_team: "Your team cancelled this call.",
  rescheduled: "The follow-up was moved to another time.",
  follow_up_changed: "The follow-up was changed, so this call was not made.",
  another_number: "The caller gave another number, so your team has this one.",
};

/** A follow-up has no enquiry to speak of. */
const FOLLOWUP_REASONS: Record<string, string> = {
  no_consent: REASONS.no_consent,
  consent_expired: "Too long has passed since they agreed to a call, so that consent ran out.",
  already_spoken: "There has already been a conversation with them since they agreed to this call.",
};

function reasonText(callback: Callback): string | null {
  if (callback.status !== "blocked" && callback.status !== "cancelled") return null;
  const { reason, followup_id } = callback;
  if (reason && followup_id && Object.hasOwn(FOLLOWUP_REASONS, reason)) return FOLLOWUP_REASONS[reason];
  if (reason && Object.hasOwn(REASONS, reason)) return REASONS[reason];
  return callback.status === "cancelled"
    ? "This callback was cancelled."
    : "The AI cannot make this call. Check the lead before contacting them yourself.";
}

const ATTEMPTS: Record<CallbackAttempt["status"], string> = {
  dialing: "Calling",
  answered: "Answered",
  completed: "Completed",
  busy: "Line busy",
  no_answer: "No answer",
  failed: "Call failed",
  unknown: "Result not known",
};

function Item({ item, onCancel }: { item: Callback; onCancel: () => void }) {
  const { zone } = useMe();
  const [label, tone] = STATUS[item.status] ?? ["Status not known", "neutral"];
  const reason = reasonText(item);
  return (
    <li className="rounded-md bg-blush p-3.5">
      <p className="flex flex-wrap items-center gap-2">
        <Badge tone={tone}>{label}</Badge>
        {!item.followup_id && item.enquired_at && (
          <span className="text-xs text-stone-600">Enquired {dateTime(item.enquired_at, zone)}</span>
        )}
      </p>
      {item.followup_id && item.purpose && (
        <p className="mt-1 [overflow-wrap:anywhere]">Purpose: {item.purpose}</p>
      )}
      {reason && <p className="mt-1">{reason}</p>}
      {item.status === "queued" && item.next_attempt_at && (
        <p className="mt-1">Next attempt: {dateTime(item.next_attempt_at, zone)}</p>
      )}
      {item.attempts.length > 0 && (
        <ul aria-label="Call attempts" className="mt-1">
          {item.attempts.map((attempt, index) => (
            <li key={index} className="flex flex-wrap gap-x-2">
              <span>{dateTime(attempt.started_at, zone)}</span>
              <span>{ATTEMPTS[attempt.status] ?? "Result not known"}</span>
              {attempt.call_id && (
                <Link href={`/calls/${attempt.call_id}`} className="link">
                  Open the call
                </Link>
              )}
            </li>
          ))}
        </ul>
      )}
      {item.status === "queued" && (
        <Button variant="danger" className="mt-2" onClick={onCancel}>
          {item.followup_id ? "Cancel AI call" : "Cancel callback"}
        </Button>
      )}
    </li>
  );
}

/** Shows nothing for a lead without callbacks. Its failures stay inside its own card. */
export function CallbackCard({ leadId }: { leadId: string }) {
  const client = useQueryClient();
  const key = ["callbacks", leadId];
  const callbacks = useQuery({
    queryKey: key,
    queryFn: () => api<{ items: Callback[] }>(`/leads/${leadId}/callbacks`),
    refetchInterval: (q) =>
      q.state.data?.items?.some((item) => OPEN.has(item.status)) ? POLL_MS : false,
  });
  const [cancelling, setCancelling] = useState<Callback | null>(null);
  const [notice, setNotice] = useState("");
  const cancel = useMutation({
    mutationFn: (id: string) => api<Callback>(`/callbacks/${id}/cancel`, { method: "POST" }),
    onSuccess: async () => {
      // The follow-up behind it goes back to the team.
      await client.invalidateQueries();
      setCancelling(null);
    },
    onError: async (error) => {
      if (!(error instanceof ApiError) || error.status !== 409) return;
      await client.invalidateQueries({ queryKey: key });
      setCancelling(null);
      setNotice(
        "It was not cancelled: the call had already started or the callback had ended. " +
          "The status shown here has been refreshed.",
      );
    },
  });
  const items = callbacks.data?.items ?? [];
  if (!items.length && !callbacks.error) return null;

  return (
    <Card title="AI calls">
      <ErrorNote
        error={callbacks.error && "The callback status could not be loaded."}
        retry={() => void callbacks.refetch()}
      />
      {notice && (
        <p role="alert" className="mb-2 text-amber-900">
          {notice}
        </p>
      )}
      <ul className="grid grid-cols-[minmax(0,1fr)] gap-2.5">
        {items.map((item) => (
          <Item
            key={item.id}
            item={item}
            onCancel={() => {
              cancel.reset();
              setNotice("");
              setCancelling(item);
            }}
          />
        ))}
      </ul>
      {cancelling && (
        <Confirm
          title={cancelling.followup_id ? "Cancel this AI call?" : "Cancel this callback?"}
          confirmLabel={cancelling.followup_id ? "Yes, cancel the call" : "Yes, cancel the callback"}
          danger
          busy={cancel.isPending}
          error={cancel.error}
          onClose={() => setCancelling(null)}
          onConfirm={() => cancel.mutate(cancelling.id)}
        >
          <p>
            {cancelling.followup_id
              ? "The AI will not make this call. The follow-up stays with your team."
              : "The AI will not call for this enquiry."}
          </p>
        </Confirm>
      )}
    </Card>
  );
}
