"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useDeferredValue, useState } from "react";
import { InterestBadge } from "@/components/calls";
import { hasLongWord, Initials } from "@/components/initials";
import { OUTSIDE, StageBadge, StageDot, STAGES } from "@/components/stages";
import { Button } from "@/components/ui/button";
import { PageHeader, TOOLBAR } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Field } from "@/components/ui/field";
import { Empty, ErrorNote, Loading, LoadMore } from "@/components/ui/states";
import { api, query } from "@/lib/api";
import { dayOf, dueLabel, requirementLine, statusLabel } from "@/lib/format";
import { useAssigneeName, useNow, usePaged, useUsers } from "@/lib/queries";
import { useMe } from "@/lib/session";
import { type CallItem, type Lead, LEAD_STATUSES, type LeadStatus, type Page } from "@/lib/types";
import { cn } from "@/lib/utils";

// The API searches phone numbers only through the address of the request, which servers log.
// So a number is matched here instead, over at most this many of the newest leads.
const PHONE_SEARCH_PAGES = 20;

function usePhoneSearch(digits: string, status: string, assignee: string) {
  return useQuery({
    queryKey: ["leads", "phone", digits, status, assignee],
    enabled: Boolean(digits),
    queryFn: async () => {
      const found: Lead[] = [];
      let cursor: string | null = null;
      let pages = 0;
      do {
        const page: Page<Lead> = await api(
          `/leads${query({ status, assigned_user_id: assignee, limit: 100, cursor })}`,
        );
        found.push(...page.items.filter((lead) => lead.phone_e164.includes(digits)));
        cursor = page.next_cursor;
      } while (cursor && ++pages < PHONE_SEARCH_PAGES);
      return { items: found, partial: Boolean(cursor) };
    },
  });
}

function AddLead({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const client = useQueryClient();
  const [phone, setPhone] = useState("");
  const [name, setName] = useState("");
  const add = useMutation({
    mutationFn: () =>
      api<{ created: boolean; lead: Lead }>("/leads", {
        method: "POST",
        json: { phone, name: name.trim() || null },
      }),
    onSuccess: ({ lead }) => {
      void client.invalidateQueries({ queryKey: ["leads"] });
      router.push(`/leads/${lead.id}`);
    },
  });
  return (
    <Dialog title="Add lead" onClose={onClose}>
      <form
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          add.mutate();
        }}
      >
        <Field label="Phone number" hint="If this customer already has an open lead, it opens.">
          {(props) => (
            <input
              {...props}
              type="tel"
              required
              maxLength={40}
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
            />
          )}
        </Field>
        <Field label="Name (optional)">
          {(props) => (
            <input {...props} maxLength={120} value={name} onChange={(e) => setName(e.target.value)} />
          )}
        </Field>
        <ErrorNote error={add.error} />
        <Button type="submit" variant="primary" disabled={add.isPending || add.isSuccess}>
          {add.isPending ? "Saving…" : "Save lead"}
        </Button>
      </form>
    </Dialog>
  );
}

/** The lead list has no interest or call times of its own, so both come from the newest calls. */
function useLatestCalls() {
  const calls = useQuery({
    queryKey: ["calls", "latest"],
    queryFn: () => api<Page<CallItem>>("/calls?limit=100"),
  });
  const interest = new Map<string, CallItem>();
  const at = new Map<string, string>();
  // Newest first, so the first one seen for a lead is the latest.
  for (const call of calls.data?.items ?? []) {
    if (!call.lead_id) continue;
    if (!at.has(call.lead_id)) at.set(call.lead_id, call.started_at);
    const summary = call.summary;
    if (!interest.has(call.lead_id) && summary?.status === "done" && summary.interest) {
      if (summary.interest !== "unknown") interest.set(call.lead_id, call);
    }
  }
  return { interest, at };
}

function StageFilter({ value, onChange }: { value: string; onChange: (next: string) => void }) {
  const chip = (status: LeadStatus | "", label: string) => (
    <Button
      key={status}
      variant={value === status ? "selected" : "outline"}
      aria-pressed={value === status}
      className={cn("gap-1.5 px-3 max-sm:px-2.5 max-sm:text-[0.8125rem]", value !== status && "bg-blush")}
      onClick={() => onChange(status)}
    >
      {status && <StageDot status={status} />}
      {label}
    </Button>
  );
  return (
    <div role="group" aria-label="Stage" data-scrolls className="-mx-1 flex items-center gap-1 overflow-x-auto px-1 py-1 [scrollbar-width:none] sm:flex-wrap sm:gap-1.5 [&>*]:shrink-0">
      {chip("", "All stages")}
      {STAGES.map((status) => chip(status, statusLabel(status)))}
      <span aria-hidden="true" className="mx-1 h-6 w-px bg-stone-300 max-lg:hidden" />
      {OUTSIDE.map((status) => chip(status, statusLabel(status)))}
    </div>
  );
}

function LeadCard({
  lead,
  interest,
  active,
  owner,
}: {
  lead: Lead;
  interest: CallItem | undefined;
  active: string;
  owner: string;
}) {
  const name = lead.name ?? "Name not known";
  const line = requirementLine(lead);
  return (
    <li className="relative grid min-w-0 grid-cols-[auto_minmax(0,1fr)] content-start items-center gap-x-3 gap-y-2.5 rounded-md bg-sheet p-4 shadow-card hover:bg-blush lg:grid-cols-[auto_minmax(0,13rem)_minmax(0,1fr)_13rem_13rem] lg:gap-x-5">
      <Initials name={lead.name} leadId={lead.id} size={44} />
      <div className="min-w-0 leading-tight">
        <Link
          href={`/leads/${lead.id}`}
          className={cn(
            "stretch font-bold [overflow-wrap:anywhere]",
            hasLongWord(name, 14) && "text-[0.8125rem]",
          )}
        >
          {name}
        </Link>
        <p className="mt-0.5 text-[0.8125rem] tabular-nums text-sub">{lead.phone_e164}</p>
      </div>
      <p
        className={cn(
          "min-w-0 [overflow-wrap:anywhere] max-lg:col-span-2",
          line ? "font-medium" : "text-sub",
        )}
      >
        {line ?? "Requirement not known yet"}
      </p>
      <p className="flex flex-wrap gap-1.5 max-lg:col-span-2">
        <StageBadge status={lead.status} />
        <InterestBadge summary={interest?.summary} />
      </p>
      <p className="min-w-0 text-[0.8125rem] text-sub [overflow-wrap:anywhere] max-lg:col-span-2 max-lg:border-t max-lg:border-stone-200 max-lg:pt-2 lg:text-right">
        <span className="block">
          Owner: <span className="font-semibold text-ink">{owner}</span>
        </span>
        <span className="block">Last activity: {active}</span>
      </p>
    </li>
  );
}

function Leads() {
  const { zone, isAdmin, user } = useMe();
  const fromUrl = useSearchParams().get("status") ?? "";
  const [status, setStatus] = useState<string>(
    LEAD_STATUSES.includes(fromUrl as LeadStatus) ? fromUrl : "",
  );
  const [assignee, setAssignee] = useState("");
  // Kept out of the page address: it may hold a phone number.
  const [search, setSearch] = useState("");
  const [adding, setAdding] = useState(false);
  const term = useDeferredValue(search.trim());
  const isNumber = /^[0-9 ()+.-]+$/.test(term) && term.replace(/\D/g, "").length >= 3;
  const digits = isNumber ? term.replace(/\D/g, "").replace(/^0+/, "") : "";
  const numberLike = /^[0-9 ()+.-]+$/.test(term);

  const paged = usePaged<Lead>(["leads", status, assignee, numberLike ? "" : term], "/leads", {
    status,
    assigned_user_id: assignee,
    search: numberLike ? undefined : term,
  });
  const phone = usePhoneSearch(digits, status, assignee);
  const users = useUsers();
  const assigneeName = useAssigneeName();
  const latest = useLatestCalls();
  const today = dayOf(new Date(useNow()), zone);
  const active = digits ? phone : paged;
  const leads = digits ? (phone.data?.items ?? []) : paged.items;
  const filtered = Boolean(term || status || assignee);

  return (
    <>
      <PageHeader
        title="Leads"
        action={
          <Button variant="primary" onClick={() => setAdding(true)}>
            Add lead
          </Button>
        }
      />
      <div className={cn(TOOLBAR, "mb-4 flex flex-col gap-3")}>
        <form
          role="search"
          className="grid grid-cols-[minmax(0,1fr)_7.5rem] gap-2 sm:grid-cols-[minmax(0,1fr)_14rem] sm:gap-3"
          onSubmit={(event) => event.preventDefault()}
        >
          <Field label="Search by name or phone">
            {(props) => (
              <input
                {...props}
                type="search"
                maxLength={120}
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            )}
          </Field>
          <Field label="Assigned to">
            {(props) => (
              <select {...props} value={assignee} onChange={(e) => setAssignee(e.target.value)}>
                <option value="">Anyone</option>
                <option value="me">Me</option>
                {isAdmin &&
                  users.data
                    ?.filter((item) => item.id !== user.id)
                    .map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.full_name}
                      </option>
                    ))}
              </select>
            )}
          </Field>
        </form>
        <StageFilter value={status} onChange={setStatus} />
      </div>

      {active.isLoading && <Loading what="Loading leads" />}
      <ErrorNote error={active.error} retry={() => void active.refetch()} />
      {active.data && !leads.length && (
        <Empty>
          {filtered ? "No leads match. Change the search or filters." : "No leads yet. Add one."}
        </Empty>
      )}
      {digits && phone.data?.partial && (
        <p className="mb-2 text-amber-900">
          Only the newest {PHONE_SEARCH_PAGES * 100} leads were searched by number.
        </p>
      )}
      {leads.length > 0 && (
        <ul
          aria-label="Leads"
          className="grid grid-cols-[minmax(0,1fr)] gap-2.5 md:max-lg:grid-cols-2"
        >
          {leads.map((lead) => {
            const call = latest.at.get(lead.id);
            const last =
              call && Date.parse(call) > Date.parse(lead.updated_at) ? call : lead.updated_at;
            return (
              <LeadCard
                key={lead.id}
                lead={lead}
                interest={latest.interest.get(lead.id)}
                active={dueLabel(last, zone, today)}
                owner={assigneeName(lead.assigned_user_id)}
              />
            );
          })}
        </ul>
      )}
      {!digits && <LoadMore list={paged} />}
      {adding && <AddLead onClose={() => setAdding(false)} />}
    </>
  );
}

export default function LeadsPage() {
  return (
    <Suspense fallback={<Loading />}>
      <Leads />
    </Suspense>
  );
}
