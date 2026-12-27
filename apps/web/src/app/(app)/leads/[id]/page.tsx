"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { CallbackCard } from "@/components/callbacks";
import { CallList } from "@/components/calls";
import { FollowupList } from "@/components/followups";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, PageHeader } from "@/components/ui/card";
import { Confirm } from "@/components/ui/dialog";
import { Field } from "@/components/ui/field";
import { Empty, ErrorNote, Loading } from "@/components/ui/states";
import { BookingDialog, VisitList } from "@/components/visits";
import { api, query } from "@/lib/api";
import {
  date,
  dateTime,
  FIELD_LABELS,
  fieldValue,
  FOLLOWUP_KINDS,
  money,
  moneyInput,
  parseMoney,
  statusLabel,
  words,
  zonedIso,
} from "@/lib/format";
import { pollPending, useAssigneeName, useLead, useUsers } from "@/lib/queries";
import { useMe } from "@/lib/session";
import {
  type CallItem,
  type FieldSource,
  type Lead,
  LEAD_STATUSES,
  type LeadDetail,
  type Matches,
  type Page,
  type Requirements,
} from "@/lib/types";

const FIELDS = Object.keys(FIELD_LABELS) as (keyof Requirements)[];

/** The server's timeline text names fields as the database does. */
function readable(summary: string): string {
  return FIELDS.reduce(
    (text, field) =>
      text.replace(new RegExp(`\\b${field}\\b`, "g"), FIELD_LABELS[field].toLowerCase()),
    summary,
  );
}

function Source({ source, what = "" }: { source: FieldSource | undefined; what?: string }) {
  if (source?.source === "ai_call") {
    return (
      <span className="text-xs text-stone-600">
        {source.call_id ? (
          <Link href={`/calls/${source.call_id}`} className="link">
            {what}from AI call
          </Link>
        ) : (
          `${what}from AI call`
        )}
      </span>
    );
  }
  if (source?.source === "user") {
    return (
      <span className="text-xs text-stone-600">
        {what}entered by a person
      </span>
    );
  }
  return null;
}

function useLeadPatch(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (changes: Record<string, unknown>) =>
      api<Lead>(`/leads/${id}`, { method: "PATCH", json: changes }),
    onSuccess: () => client.invalidateQueries(),
  });
}

function EditForm({ lead, onDone }: { lead: Lead; onDone: () => void }) {
  const save = useLeadPatch(lead.id);
  const [problem, setProblem] = useState("");
  const initial = () => {
    const values: Record<string, string> = { name: lead.name ?? "" };
    for (const field of FIELDS) {
      values[field] = field.startsWith("budget")
        ? moneyInput(lead[field] as number | null)
        : String(lead[field] ?? "");
    }
    return values;
  };
  const [start] = useState(initial);
  const [values, setValues] = useState(start);
  const bind = (name: string) => ({
    value: values[name],
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) =>
      setValues((old) => ({ ...old, [name]: e.target.value })),
  });

  function submit(event: React.FormEvent) {
    event.preventDefault();
    setProblem("");
    // Only what was changed is sent: every field sent is marked as entered by a person.
    const changed = Object.keys(values).filter((key) => values[key] !== start[key]);
    const body: Record<string, unknown> = {};
    const requirements: Record<string, unknown> = {};
    for (const key of changed) {
      const text = values[key].trim();
      if (key === "name") {
        if (!text) return setProblem("A name cannot be removed. Enter a name.");
        body.name = text;
      } else if (key.startsWith("budget")) {
        const amount = parseMoney(text);
        if (amount === undefined) {
          return setProblem(`${FIELD_LABELS[key as keyof Requirements]}: write 85 lakh or 1.2 crore.`);
        }
        requirements[key] = amount;
      } else {
        requirements[key] = !text ? null : key === "bhk" ? Number(text) : text;
      }
    }
    if (Object.keys(requirements).length) body.requirements = requirements;
    if (!Object.keys(body).length) return onDone();
    save.mutate(body, { onSuccess: onDone });
  }

  const input = (name: string, label: string, max: number, hint?: string) => (
    <Field label={label} hint={hint}>
      {(props) => <input {...props} maxLength={max} {...bind(name)} />}
    </Field>
  );

  return (
    <form onSubmit={submit} className="grid gap-3 sm:grid-cols-2">
      {input("name", "Name", 120)}
      {input("city", "City", 60)}
      {input("locality", "Locality", 80)}
      <Field label="Property type">
        {(props) => (
          <select {...props} {...bind("property_type")}>
            <option value="">Not known</option>
            {["apartment", "builder_floor", "villa", "plot"].map((item) => (
              <option key={item} value={item}>
                {words(item)}
              </option>
            ))}
          </select>
        )}
      </Field>
      <Field label="BHK">
        {(props) => <input {...props} type="number" min={1} max={10} {...bind("bhk")} />}
      </Field>
      <Field label="Purpose">
        {(props) => (
          <select {...props} {...bind("purpose")}>
            <option value="">Not known</option>
            <option value="live_in">Live in</option>
            <option value="investment">Investment</option>
          </select>
        )}
      </Field>
      {input("budget_min_inr", "Budget from", 30, "For example 70 lakh")}
      {input("budget_max_inr", "Budget up to", 30, "For example 1.2 crore")}
      {input("timeline", "Timeline", 120)}
      <Field label="Notes" className="sm:col-span-2">
        {(props) => <textarea {...props} rows={3} maxLength={2000} {...bind("notes")} />}
      </Field>
      <div className="sm:col-span-2">
        <ErrorNote error={problem || save.error} />
        <div className="flex gap-2">
          <Button type="submit" variant="primary" disabled={save.isPending}>
            {save.isPending ? "Saving…" : "Save changes"}
          </Button>
          <Button onClick={onDone}>Discard</Button>
        </div>
      </div>
    </form>
  );
}

function Wants({ lead }: { lead: Lead }) {
  const [editing, setEditing] = useState(false);
  return (
    <Card
      title="What they want"
      action={!editing && <Button onClick={() => setEditing(true)}>Edit details</Button>}
    >
      {editing ? (
        <EditForm lead={lead} onDone={() => setEditing(false)} />
      ) : (
        <dl className="grid gap-x-6 sm:grid-cols-2">
          {FIELDS.map((field) => (
            <div key={field} className={field === "notes" ? "py-1.5 sm:col-span-2" : "py-1.5"}>
              <dt className="text-xs font-semibold text-stone-600">{FIELD_LABELS[field]}</dt>
              <dd className="flex flex-wrap items-baseline gap-x-2 break-words">
                <span className={lead[field] === null ? "text-stone-600" : "font-medium"}>
                  {fieldValue(field, lead[field])}
                </span>
                <Source source={lead.field_sources[field]} />
              </dd>
            </div>
          ))}
        </dl>
      )}
    </Card>
  );
}

function Manage({ lead }: { lead: Lead }) {
  const { isAdmin, user } = useMe();
  const users = useUsers();
  const assigneeName = useAssigneeName();
  const client = useQueryClient();
  const save = useLeadPatch(lead.id);
  const [status, setStatus] = useState<string>(lead.status);
  const [assignee, setAssignee] = useState(lead.assigned_user_id ?? "");
  const [confirming, setConfirming] = useState(false);
  const stop = useMutation({
    mutationFn: () => api(`/leads/${lead.id}/do-not-contact`, { method: "POST" }),
    onSuccess: async () => {
      await client.invalidateQueries();
      setStatus("do_not_contact");
      setConfirming(false);
    },
  });
  const changes: Record<string, unknown> = {};
  if (status !== lead.status) changes.status = status;
  if (isAdmin && assignee !== (lead.assigned_user_id ?? "")) {
    changes.assigned_user_id = assignee || null;
  }

  return (
    <Card title="Status and owner">
      <form
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate(changes);
        }}
      >
        <Field label="Status">
          {(props) => (
            <select {...props} value={status} onChange={(e) => setStatus(e.target.value)}>
              {LEAD_STATUSES.filter((s) => s !== "do_not_contact" || lead.status === s).map((s) => (
                <option key={s} value={s}>
                  {statusLabel(s)}
                </option>
              ))}
            </select>
          )}
        </Field>
        {isAdmin ? (
          <Field label="Assigned to">
            {(props) => (
              <select {...props} value={assignee} onChange={(e) => setAssignee(e.target.value)}>
                <option value="">Not assigned</option>
                {users.data
                  ?.filter((u) => u.active || u.id === lead.assigned_user_id)
                  .map((u) => (
                    <option key={u.id} value={u.id}>
                      {u.full_name}
                    </option>
                  ))}
              </select>
            )}
          </Field>
        ) : (
          <div>
            <p className="text-xs font-semibold text-stone-700">Assigned to</p>
            <p className="flex flex-wrap items-center gap-2">
              {assigneeName(lead.assigned_user_id)}
              {lead.assigned_user_id !== user.id && (
                <Button
                  disabled={save.isPending}
                  onClick={() => save.mutate({ assigned_user_id: user.id })}
                >
                  Assign to me
                </Button>
              )}
            </p>
          </div>
        )}
        <ErrorNote error={save.error || users.error} />
        <Button type="submit" disabled={!Object.keys(changes).length || save.isPending}>
          {save.isPending ? "Saving…" : "Save status"}
        </Button>
      </form>
      {!lead.do_not_contact_at && (
        <div className="mt-4 border-t border-stone-200 pt-3">
          <Button variant="danger" onClick={() => setConfirming(true)}>
            Do not contact
          </Button>
        </div>
      )}
      {confirming && (
        <Confirm
          title="Stop contacting this customer?"
          confirmLabel="Yes, do not contact"
          danger
          busy={stop.isPending}
          error={stop.error}
          onClose={() => setConfirming(false)}
          onConfirm={() => stop.mutate()}
        >
          <p>
            This applies to the customer, closes their open leads and removes pending callbacks. It
            cannot be undone here.
          </p>
        </Confirm>
      )}
    </Card>
  );
}

function AddFollowup({ leadId }: { leadId: string }) {
  const { zone } = useMe();
  const client = useQueryClient();
  const [kind, setKind] = useState("callback");
  const [reason, setReason] = useState("");
  const [due, setDue] = useState("");
  const add = useMutation({
    mutationFn: () => {
      const [day, clock] = due.split("T");
      return api("/followups", {
        method: "POST",
        json: { lead_id: leadId, kind, reason, due_at: zonedIso(day, clock, zone) },
      });
    },
    onSuccess: async () => {
      setReason("");
      setDue("");
      await client.invalidateQueries();
    },
  });
  return (
    <details className="mt-2 border-t border-stone-200 pt-2">
      <summary className="cursor-pointer py-1 font-medium text-accent">Add a follow-up</summary>
      <form
        className="mt-2 grid gap-3 sm:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault();
          add.mutate();
        }}
      >
        <Field label="Type">
          {(props) => (
            <select {...props} value={kind} onChange={(e) => setKind(e.target.value)}>
              {Object.entries(FOLLOWUP_KINDS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          )}
        </Field>
        <Field label="Due">
          {(props) => (
            <input {...props} type="datetime-local" required value={due} onChange={(e) => setDue(e.target.value)} />
          )}
        </Field>
        <Field label="What needs doing" className="sm:col-span-2">
          {(props) => (
            <input {...props} required maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
          )}
        </Field>
        <div className="sm:col-span-2">
          <ErrorNote error={add.error} />
          <Button type="submit" disabled={add.isPending}>
            {add.isPending ? "Saving…" : "Save follow-up"}
          </Button>
        </div>
      </form>
    </details>
  );
}

function MatchList({ leadId, onBook }: { leadId: string; onBook: (propertyId: string) => void }) {
  const matches = useQuery({
    queryKey: ["matches", leadId],
    queryFn: () => api<Matches>(`/leads/${leadId}/matches`),
  });
  const data = matches.data;
  const shown = data ? (data.results.length ? data.results : data.closest ? [data.closest] : []) : [];
  return (
    <Card title="Matching properties">
      {matches.isLoading && <Loading />}
      <ErrorNote error={matches.error} retry={() => void matches.refetch()} />
      {data && !shown.length && <Empty>No published property suits this yet.</Empty>}
      {data && !data.results.length && data.closest && (
        <p className="mb-1 text-amber-900">No exact match. This is the closest one.</p>
      )}
      <ul className="divide-y divide-stone-200">
        {shown.map(({ property, price_verified, reasons }) => (
          <li key={property.id} className="flex flex-wrap items-start justify-between gap-2 py-2">
            <div className="min-w-0 flex-1 basis-52">
              <p className="break-words font-semibold">
                {property.name}, {property.locality}
              </p>
              <p className="flex flex-wrap items-center gap-2">
                {money(property.price_inr)}
                <Badge tone={price_verified ? "good" : "warn"}>
                  {price_verified ? "Price verified" : "Confirm price before quoting"}
                </Badge>
              </p>
              <p className="text-xs text-stone-600">{reasons.join(" · ")}</p>
            </div>
            <Button onClick={() => onBook(property.id)}>
              Book visit<span className="sr-only">: {property.name}</span>
            </Button>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Calls({ detail }: { detail: LeadDetail }) {
  const { zone } = useMe();
  const id = detail.lead.id;
  const summaries = useQuery({
    queryKey: ["calls", "lead", id],
    queryFn: () => api<Page<CallItem>>(`/calls${query({ lead_id: id, limit: 100 })}`),
    refetchInterval: (q) =>
      pollPending(q.state.data?.items.filter((c) => c.lead_id === id) ?? []),
  });
  const calls: CallItem[] = detail.calls.map((call) => {
    // A server without the lead filter returns every call, so match by id.
    const found = summaries.data?.items.find((item) => item.id === call.id);
    return {
      ...call,
      lead_id: id,
      customer_name: detail.lead.name,
      customer_phone: detail.lead.phone_e164,
      metrics: null,
      summary: found?.summary,
    };
  });
  return (
    <Card title="Calls">
      {calls.length ? <CallList calls={calls} zone={zone} /> : <Empty>No calls with this lead.</Empty>}
    </Card>
  );
}

export default function LeadPage() {
  const { id } = useParams<{ id: string }>();
  const { zone } = useMe();
  const detail = useLead(id);
  const [booking, setBooking] = useState<{ property?: string } | null>(null);

  if (detail.isLoading) return <Loading what="Loading lead" />;
  if (!detail.data) {
    return <ErrorNote error={detail.error} retry={() => void detail.refetch()} />;
  }
  const { lead, visits, followups, timeline } = detail.data;

  return (
    <>
      <PageHeader title={lead.name ?? "Name not known"}>
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <a href={`tel:${lead.phone_e164}`} className="link text-base font-medium">
            {lead.phone_e164}
          </a>
          <Source source={lead.field_sources.name} what="Name " />
          <Badge tone={lead.status === "do_not_contact" ? "bad" : "accent"}>
            {statusLabel(lead.status)}
          </Badge>
          <span>Added {date(lead.created_at, zone)}</span>
        </p>
      </PageHeader>
      {lead.do_not_contact_at && (
        <p role="note" className="mb-4 rounded-md border border-red-300 bg-red-50 p-3 text-red-900">
          This customer asked not to be contacted on {date(lead.do_not_contact_at, zone)}. Do not
          call or message them.
        </p>
      )}
      <ErrorNote error={detail.error} />
      <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)] lg:items-start">
        <div className="flex min-w-0 flex-col gap-4">
          <CallbackCard leadId={lead.id} />
          <Card title="Follow-ups">
            <FollowupList items={followups} />
            <AddFollowup leadId={lead.id} />
          </Card>
          <Wants lead={lead} />
          <Calls detail={detail.data} />
          <Card
            title="Site visits"
            action={
              !lead.do_not_contact_at && <Button onClick={() => setBooking({})}>Book visit</Button>
            }
          >
            {visits.length ? <VisitList visits={visits} /> : <Empty>No visits yet.</Empty>}
          </Card>
        </div>
        <div className="flex min-w-0 flex-col gap-4">
          <Manage key={`${lead.status}|${lead.assigned_user_id}`} lead={lead} />
          <MatchList leadId={lead.id} onBook={(property) => setBooking({ property })} />
          <Card title="Timeline">
            {!timeline.length && <Empty>Nothing has happened yet.</Empty>}
            <ol className="flex flex-col gap-2.5">
              {timeline.map((item) => (
                <li key={item.id} className="border-l-2 border-stone-300 pl-3">
                  <p className="break-words">{readable(item.summary)}</p>
                  <p className="text-xs text-stone-600">
                    {dateTime(item.created_at, zone)} ·{" "}
                    {item.actor_type === "ai" ? "AI agent" : item.actor_type === "user" ? "Person" : "System"}
                  </p>
                </li>
              ))}
            </ol>
          </Card>
        </div>
      </div>
      {booking && (
        <BookingDialog leadId={lead.id} propertyId={booking.property} onClose={() => setBooking(null)} />
      )}
    </>
  );
}
