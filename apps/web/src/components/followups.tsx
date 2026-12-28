"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useId, useState } from "react";
import { api, ApiError } from "@/lib/api";
import { dateTime, dayOf, FOLLOWUP_KINDS, minuteOfDay, time, zonedIso } from "@/lib/format";
import { useNow } from "@/lib/queries";
import { aiActive, nextTime } from "@/lib/refresh";
import { useMe } from "@/lib/session";
import type { Followup } from "@/lib/types";
import { Badge, type Tone } from "./ui/badge";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { Field } from "./ui/field";
import { Empty, ErrorNote } from "./ui/states";

export function useComplete(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api(`/followups/${id}/complete`, { method: "POST" }),
    onSuccess: () => client.invalidateQueries(),
    onError: (error) => {
      // A refusal means what is on screen is out of date.
      if (error instanceof ApiError && error.status === 409) void client.invalidateQueries();
    },
  });
}

/** Why the AI cannot be chosen, or null when it can. */
export function useAiBlock(stopped = false): string | null {
  const { ai_calls } = useMe();
  if (stopped) return "This customer asked not to be contacted.";
  return ai_calls ? null : "AI calls are switched off. An admin can turn them on in Settings.";
}

export function WhoCalls({
  ai,
  onChange,
  blocked,
}: {
  ai: boolean;
  onChange: (ai: boolean) => void;
  blocked: string | null;
}) {
  const id = useId();
  return (
    <fieldset className="min-w-0 sm:col-span-2" aria-describedby={blocked ? id : undefined}>
      <legend className="text-[0.8125rem] font-semibold text-stone-700">Who calls?</legend>
      <div className="flex flex-wrap gap-x-5">
        {[false, true].map((choice) => (
          <label
            key={String(choice)}
            className={`flex min-h-9 items-center gap-2 max-md:min-h-11 ${choice && blocked ? "text-stone-500" : ""}`}
          >
            <input
              type="radio"
              name={`${id}-who`}
              className="size-4 accent-accent max-md:h-11"
              checked={ai === choice}
              disabled={choice && Boolean(blocked)}
              onChange={() => onChange(choice)}
            />
            {choice ? "The AI agent" : "A person"}
          </label>
        ))}
      </div>
      {blocked && (
        <p id={id} className="text-xs text-stone-600">
          {blocked}
        </p>
      )}
    </fieldset>
  );
}

export const AI_REASON = {
  label: "What should the agent tell them?",
  hint: "Example: The home they booked is no longer available. Offer similar ones.",
};

/** Never ticked in advance. */
export function Agreed({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <label className="flex min-h-9 items-center gap-2 max-md:min-h-11">
      <input
        type="checkbox"
        required
        className="size-4 shrink-0 accent-accent"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
      />
      The customer agreed to get this call.
    </label>
  );
}

export const isoFromInput = (value: string, zone: string) => {
  const [day, clock] = value.split("T");
  return zonedIso(day, clock, zone);
};

function inputValue(iso: string, zone: string): string {
  const minute = minuteOfDay(iso, zone);
  const pad = (value: number) => String(value).padStart(2, "0");
  return `${dayOf(iso, zone)}T${pad(Math.floor(minute / 60))}:${pad(minute % 60)}`;
}

/** Hands a follow-up to the AI, or changes the call it already has. */
function AiDialog({ item, onClose }: { item: Followup; onClose: () => void }) {
  const { zone } = useMe();
  const now = useNow();
  const client = useQueryClient();
  const changing = item.handler === "ai";
  // A time that has passed is not offered again.
  const [start] = useState(() =>
    Date.parse(item.due_at) > now ? inputValue(item.due_at, zone) : "",
  );
  const [due, setDue] = useState(start);
  const [reason, setReason] = useState(item.reason);
  const [agreed, setAgreed] = useState(false);
  const save = useMutation({
    mutationFn: (json: Record<string, unknown>) =>
      api<Followup>(`/followups/${item.id}`, { method: "PATCH", json }),
    onSuccess: async () => {
      await client.invalidateQueries();
      onClose();
    },
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) void client.invalidateQueries();
    },
  });

  function submit(event: React.FormEvent) {
    event.preventDefault();
    const due_at = isoFromInput(due, zone);
    if (!changing) {
      return save.mutate({ handler: "ai", customer_agreed: true, reason, due_at });
    }
    const changes = {
      ...(reason !== item.reason && { reason }),
      ...(due !== start && { due_at }),
    };
    if (!Object.keys(changes).length) return onClose();
    save.mutate(changes);
  }

  return (
    <Dialog title={changing ? "Change the AI call" : "Let the AI call"} onClose={onClose}>
      <form className="grid gap-3" onSubmit={submit}>
        <Field label="When should it call?">
          {(props) => (
            <input {...props} type="datetime-local" required value={due} onChange={(e) => setDue(e.target.value)} />
          )}
        </Field>
        <Field label={AI_REASON.label} hint={AI_REASON.hint}>
          {(props) => (
            <textarea {...props} required rows={3} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
          )}
        </Field>
        {!changing && <Agreed checked={agreed} onChange={setAgreed} />}
        <div>
          <ErrorNote error={save.error} />
          <Button type="submit" variant="primary" disabled={save.isPending}>
            {save.isPending ? "Saving…" : changing ? "Save changes" : "Set up the AI call"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** Who handles it and where it stands, in words. */
function standing(item: Followup, zone: string, today: string): [string, Tone] {
  if (item.handler !== "ai") return ["With your team", "neutral"];
  const call = item.ai_call;
  if (call?.status === "dialing") return ["AI calling now", "accent"];
  if (call?.status === "in_call") return ["On the call now", "accent"];
  const at = nextTime(item);
  const when = dayOf(at, zone) === today ? `at ${time(at, zone)}` : dateTime(at, zone);
  const again = call?.status === "queued" && call.attempts > 0;
  return [`${again ? "Trying again" : "AI calls"} ${when}`, "accent"];
}

function Row({
  item,
  withCustomer,
  today,
  blocked,
  blockedId,
  stopped,
}: {
  item: Followup;
  withCustomer: boolean;
  today: string;
  blocked: string | null;
  blockedId: string;
  stopped: boolean;
}) {
  const { zone } = useMe();
  const client = useQueryClient();
  const complete = useComplete(item.id);
  const [asking, setAsking] = useState(false);
  const toPerson = useMutation({
    mutationFn: () =>
      api<Followup>(`/followups/${item.id}`, { method: "PATCH", json: { handler: "person" } }),
    onSuccess: () => client.invalidateQueries(),
    onError: (error) => {
      if (error instanceof ApiError && error.status === 409) void client.invalidateQueries();
    },
  });
  const who = item.customer_name ?? "Name not known";
  const [label, tone] = standing(item, zone, today);
  const about = (
    <span className="sr-only">
      : {FOLLOWUP_KINDS[item.kind]} {withCustomer ? who : ""}
    </span>
  );
  const ai = item.handler === "ai";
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
          {item.overdue && !aiActive(item) && <Badge tone="bad">Overdue</Badge>}
        </p>
        <p className="[overflow-wrap:anywhere]">{item.reason}</p>
        <p className="text-[0.8125rem] text-stone-600">Due {dateTime(item.due_at, zone)}</p>
        <p className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
          <Badge tone={tone}>{label}</Badge>
          {item.ai_call?.call_id && (
            <Link href={`/calls/${item.ai_call.call_id}`} className="link">
              Open the call{about}
            </Link>
          )}
        </p>
        <ErrorNote error={complete.error ?? toPerson.error} />
      </div>
      <div className="flex flex-wrap gap-2">
        {item.status === "open" && ai && (
          <>
            {!stopped && (
              <Button onClick={() => setAsking(true)}>Change{about}</Button>
            )}
            <Button disabled={toPerson.isPending} onClick={() => toPerson.mutate()}>
              {toPerson.isPending ? "Saving…" : "Give to a person"}
              {about}
            </Button>
          </>
        )}
        {item.status === "open" && !ai && item.kind === "callback" && !stopped && (
          <Button
            disabled={Boolean(blocked)}
            aria-describedby={blocked ? blockedId : undefined}
            onClick={() => setAsking(true)}
          >
            Let the AI call{about}
          </Button>
        )}
        <Button
          disabled={complete.isPending}
          onClick={() => {
            toPerson.reset();
            complete.mutate();
          }}
        >
          {complete.isPending ? "Saving…" : "Complete"}
          {about}
        </Button>
      </div>
      {asking && <AiDialog item={item} onClose={() => setAsking(false)} />}
    </li>
  );
}

export function FollowupList({
  items,
  withCustomer = false,
  stopped = false,
}: {
  items: Followup[];
  withCustomer?: boolean;
  /** The lead is marked do-not-contact, so no call is offered. */
  stopped?: boolean;
}) {
  const { zone } = useMe();
  const today = dayOf(new Date(useNow()), zone);
  const blocked = useAiBlock();
  const blockedId = useId();
  if (!items.length) return <Empty>No follow-ups waiting. New ones appear here.</Empty>;
  const offered = !stopped && items.some((f) => f.kind === "callback" && f.handler !== "ai");
  return (
    <>
      <ul className="grid grid-cols-[minmax(0,1fr)] gap-2.5">
        {items.map((item) => (
          <Row
            key={item.id}
            item={item}
            withCustomer={withCustomer}
            today={today}
            blocked={blocked}
            blockedId={blockedId}
            stopped={stopped}
          />
        ))}
      </ul>
      {blocked && offered && (
        <p id={blockedId} className="mt-2 text-xs text-stone-600">
          {blocked}
        </p>
      )}
    </>
  );
}
