"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useDeferredValue, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Field } from "@/components/ui/field";
import { Empty, ErrorNote, Loading } from "@/components/ui/states";
import { api, query } from "@/lib/api";
import { date, statusLabel, wants } from "@/lib/format";
import { useAssigneeName, usePaged, useUsers } from "@/lib/queries";
import { useMe } from "@/lib/session";
import { type Lead, LEAD_STATUSES, type LeadStatus, type Page } from "@/lib/types";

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
      <form
        role="search"
        className="mb-3 grid gap-3 sm:grid-cols-[minmax(0,1fr)_12rem_12rem]"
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
        <Field label="Status">
          {(props) => (
            <select {...props} value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">All statuses</option>
              {LEAD_STATUSES.map((item) => (
                <option key={item} value={item}>
                  {statusLabel(item)}
                </option>
              ))}
            </select>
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
        <div className="rounded-lg border border-stone-300 bg-white">
          <table className="block w-full md:table">
            <thead className="hidden border-b border-stone-300 text-xs text-stone-600 md:table-header-group">
              <tr>
                {["Customer", "Looking for", "Status", "Assigned to", "Added"].map((heading) => (
                  <th key={heading} className="px-3 py-2 text-left font-semibold">
                    {heading}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="block divide-y divide-stone-200 md:table-row-group">
              {leads.map((lead) => (
                <tr key={lead.id} className="block px-3 py-2.5 md:table-row md:p-0 md:align-top">
                  <td className="block md:table-cell md:px-3 md:py-2">
                    <Link href={`/leads/${lead.id}`} className="link font-semibold">
                      {lead.name ?? "Name not known"}
                    </Link>
                    <span className="block text-xs text-stone-600">{lead.phone_e164}</span>
                  </td>
                  <td className="block break-words md:table-cell md:px-3 md:py-2">{wants(lead)}</td>
                  <td className="mt-1 mr-3 inline-block md:table-cell md:px-3 md:py-2">
                    <Badge tone={lead.status === "do_not_contact" ? "bad" : "neutral"}>
                      {statusLabel(lead.status)}
                    </Badge>
                  </td>
                  <td className="mr-3 inline-block text-xs md:table-cell md:px-3 md:py-2 md:text-sm">
                    {assigneeName(lead.assigned_user_id)}
                  </td>
                  <td className="inline-block text-xs text-stone-600 md:table-cell md:px-3 md:py-2 md:text-sm">
                    {date(lead.created_at, zone)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {!digits && paged.hasNextPage && (
        <Button
          className="mt-3"
          disabled={paged.isFetchingNextPage}
          onClick={() => void paged.fetchNextPage()}
        >
          {paged.isFetchingNextPage ? "Loading…" : "Load more"}
        </Button>
      )}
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
