"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRef, useState } from "react";
import { api, ApiError, newKey, query } from "@/lib/api";
import { addDays, dateTime, dayLabel, dayOf, time, words } from "@/lib/format";
import { useOpenProperties } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { Slot, Visit } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Initials } from "./initials";
import { Badge, type Tone } from "./ui/badge";
import { Button } from "./ui/button";
import { Confirm, Dialog } from "./ui/dialog";
import { Field } from "./ui/field";
import { Empty, ErrorNote, Loading } from "./ui/states";

/** Booking a new visit, or moving one when `visit` is given. */
export function BookingDialog({
  leadId,
  visit,
  propertyId,
  onClose,
}: {
  leadId: string;
  visit?: Visit;
  propertyId?: string;
  onClose: () => void;
}) {
  const { zone } = useMe();
  const client = useQueryClient();
  const today = dayOf(new Date(), zone);
  const [property, setProperty] = useState(propertyId ?? "");
  const [day, setDay] = useState(today);
  const [slot, setSlot] = useState("");
  // One key per intended booking, so sending the same request twice cannot book twice.
  const attempt = useRef({ intent: "", key: "" });
  const properties = useOpenProperties(!visit);
  const slots = useQuery({
    queryKey: ["slots", leadId, day],
    queryFn: () =>
      api<{ items: Slot[] }>(`/visits/slots${query({ day, days: 3, lead_id: leadId })}`),
    enabled: Boolean(day),
    staleTime: 0,
  });

  const save = useMutation({
    mutationFn: () => {
      const intent = `${property}|${slot}`;
      if (attempt.current.intent !== intent) attempt.current = { intent, key: newKey() };
      const headers = { "Idempotency-Key": attempt.current.key };
      return visit
        ? api(`/visits/${visit.id}/reschedule`, {
            method: "POST",
            headers,
            json: { starts_at: slot },
          })
        : api("/visits", {
            method: "POST",
            headers,
            json: { lead_id: leadId, property_id: property, starts_at: slot },
          });
    },
    onSuccess: async () => {
      await client.invalidateQueries();
      onClose();
    },
    onError: (error) => {
      if (error instanceof ApiError && ["slot_taken", "invalid_slot"].includes(error.code)) {
        setSlot("");
        void slots.refetch();
      }
    },
  });

  const days = new Map<string, Slot[]>();
  for (const item of slots.data?.items ?? []) {
    const key = dayOf(item.starts_at, zone);
    days.set(key, [...(days.get(key) ?? []), item]);
  }

  return (
    <Dialog title={visit ? "Reschedule visit" : "Book a visit"} onClose={onClose}>
      <form
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate();
        }}
      >
        {visit ? (
          <p>
            {visit.property_name}, now {dateTime(visit.starts_at, zone)}
          </p>
        ) : (
          <>
            <Field label="Property">
              {(props) => (
                <select
                  {...props}
                  required
                  value={property}
                  onChange={(e) => {
                    setProperty(e.target.value);
                    save.reset();
                  }}
                >
                  <option value="">Choose a property</option>
                  {properties.data?.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}, {item.locality}
                    </option>
                  ))}
                </select>
              )}
            </Field>
            <ErrorNote error={properties.error} />
            {properties.data?.length === 0 && <Empty>No property is open for visits.</Empty>}
          </>
        )}
        <Field label="Show times from">
          {(props) => (
            <input
              {...props}
              type="date"
              min={today}
              max={addDays(today, 30)}
              value={day}
              onChange={(e) => {
                setDay(e.target.value);
                setSlot("");
              }}
            />
          )}
        </Field>
        <fieldset>
          <legend className="text-[0.8125rem] font-semibold text-stone-700">Open times</legend>
          {slots.isLoading && <Loading what="Finding open times" />}
          <ErrorNote error={slots.error} retry={() => void slots.refetch()} />
          {slots.data && days.size === 0 && <Empty>No open times. Try another date.</Empty>}
          {[...days].map(([key, list]) => (
            <div key={key} className="mt-2">
              <p className="mb-1 font-medium">{dayLabel(key)}</p>
              <div className="flex flex-wrap gap-2">
                {list.map((item) => (
                  <Button
                    key={item.starts_at}
                    variant={slot === item.starts_at ? "selected" : "outline"}
                    aria-pressed={slot === item.starts_at}
                    aria-label={dateTime(item.starts_at, zone)}
                    onClick={() => {
                      setSlot(item.starts_at);
                      save.reset();
                    }}
                  >
                    {time(item.starts_at, zone)}
                  </Button>
                ))}
              </div>
            </div>
          ))}
        </fieldset>
        <ErrorNote error={save.error} />
        <Button type="submit" variant="primary" disabled={!slot || !property && !visit || save.isPending}>
          {save.isPending ? "Saving…" : visit ? "Move visit" : "Book visit"}
        </Button>
      </form>
    </Dialog>
  );
}

const TONES: Record<Visit["status"], Tone> = {
  booked: "accent",
  attended: "good",
  no_show: "warn",
  cancelled: "neutral",
};

function VisitRow({
  visit,
  customer,
  byTime = false,
}: {
  visit: Visit;
  customer?: string;
  /** Under a heading that already says the day: the time leads, with the initials. */
  byTime?: boolean;
}) {
  const { zone } = useMe();
  const client = useQueryClient();
  const [dialog, setDialog] = useState<"move" | "cancel" | null>(null);
  const [now] = useState(() => Date.now());
  const started = Date.parse(visit.starts_at) <= now;
  const change = useMutation({
    mutationFn: ({ action, json }: { action: "cancel" | "outcome"; json?: unknown }) =>
      api(`/visits/${visit.id}/${action}`, { method: "POST", json }),
    onSuccess: async () => {
      await client.invalidateQueries();
      setDialog(null);
    },
  });
  const outcome = (value: "attended" | "no_show") =>
    change.mutate({ action: "outcome", json: { outcome: value } });
  const label = <span className="sr-only">: {visit.reference}</span>;

  return (
    <li
      className={cn(
        "flex flex-wrap items-start justify-between gap-x-4 gap-y-2 rounded-md p-3.5",
        byTime ? "items-center bg-sheet p-4 shadow-card" : "bg-blush",
      )}
    >
      {byTime && (
        <p className="w-full tabular-nums sm:w-28">
          <span className="font-display text-xl font-bold">{time(visit.starts_at, zone)}</span>
          <span className="text-[0.8125rem] text-sub max-sm:ml-2 sm:block">
            to {time(visit.ends_at, zone)}
          </span>
        </p>
      )}
      {byTime && <Initials name={customer} leadId={visit.lead_id} size={44} />}
      <div className={cn("min-w-0 flex-1", byTime ? "basis-40" : "basis-56")}>
        <p className="flex flex-wrap items-center gap-2">
          {byTime ? (
            <Link href={`/leads/${visit.lead_id}`} className="link font-bold [overflow-wrap:anywhere]">
              {customer ?? "Customer"}
            </Link>
          ) : (
            <span className="font-semibold">{dateTime(visit.starts_at, zone)}</span>
          )}
          <Badge tone={TONES[visit.status]}>{words(visit.status)}</Badge>
        </p>
        <p className="[overflow-wrap:anywhere]">
          {!byTime && customer !== undefined && (
            <>
              <Link href={`/leads/${visit.lead_id}`} className="link">
                {customer}
              </Link>
              {" at "}
            </>
          )}
          {visit.property_name}
        </p>
        <p className="text-[0.8125rem] text-stone-600">
          With {visit.assigned_user_name} · {visit.reference}
        </p>
        {!dialog && <ErrorNote error={change.error} />}
      </div>
      <div className="flex flex-wrap gap-2">
        {visit.status === "booked" && !started && (
          <Button onClick={() => setDialog("move")}>Reschedule{label}</Button>
        )}
        {visit.status === "booked" && (
          <Button
            variant="danger"
            onClick={() => {
              change.reset();
              setDialog("cancel");
            }}
          >
            Cancel visit{label}
          </Button>
        )}
        {started && (visit.status === "booked" || visit.status === "no_show") && (
          <Button disabled={change.isPending} onClick={() => outcome("attended")}>
            Attended{label}
          </Button>
        )}
        {started && (visit.status === "booked" || visit.status === "attended") && (
          <Button disabled={change.isPending} onClick={() => outcome("no_show")}>
            No-show{label}
          </Button>
        )}
      </div>
      {dialog === "move" && (
        <BookingDialog
          leadId={visit.lead_id}
          visit={visit}
          propertyId={visit.property_id}
          onClose={() => setDialog(null)}
        />
      )}
      {dialog === "cancel" && (
        <Confirm
          title="Cancel this visit?"
          confirmLabel="Yes, cancel the visit"
          danger
          busy={change.isPending}
          error={change.error}
          onClose={() => setDialog(null)}
          onConfirm={() => change.mutate({ action: "cancel" })}
        >
          <p>
            {visit.property_name}, {dateTime(visit.starts_at, zone)}
          </p>
        </Confirm>
      )}
    </li>
  );
}

export function VisitList({
  visits,
  names,
  byTime = false,
}: {
  visits: Visit[];
  /** Pass to show whose visit it is. */
  names?: Map<string, string>;
  byTime?: boolean;
}) {
  return (
    <ul className="grid grid-cols-[minmax(0,1fr)] gap-2.5">
      {visits.map((visit) => (
        <VisitRow
          key={visit.id}
          visit={visit}
          byTime={byTime}
          customer={
            byTime
              ? names?.get(visit.lead_id)
              : names
                ? (names.get(visit.lead_id) ?? "Customer")
                : undefined
          }
        />
      ))}
    </ul>
  );
}
