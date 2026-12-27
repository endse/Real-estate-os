"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, PageHeader } from "@/components/ui/card";
import { Confirm } from "@/components/ui/dialog";
import { Check, Field } from "@/components/ui/field";
import { Empty, ErrorNote, Loading } from "@/components/ui/states";
import { api, ApiError } from "@/lib/api";
import { date, money, words } from "@/lib/format";
import { usePaged } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { ImportResult, Property } from "@/lib/types";

function ImportCsv() {
  const client = useQueryClient();
  const [file, setFile] = useState<File | null>(null);
  const [publish, setPublish] = useState(false);
  const run = useMutation({
    mutationFn: (dryRun: boolean) => {
      const form = new FormData();
      form.set("file", file!);
      return api<ImportResult>(`/properties/import?dry_run=${dryRun}&publish=${publish}`, {
        method: "POST",
        form,
      });
    },
    onSuccess: (result) => {
      if (!result.dry_run) void client.invalidateQueries({ queryKey: ["properties"] });
    },
  });
  const result = run.data;
  const rows = run.error instanceof ApiError ? run.error.rows : undefined;
  return (
    <Card title="Import from CSV" className="mb-4">
      <form
        className="flex flex-col items-start gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          run.mutate(true);
        }}
      >
        <Field
          label="CSV file"
          hint="Needed columns: external_ref, name, city, locality, property_type, price."
          className="w-full max-w-md"
        >
          {(props) => (
            <input
              {...props}
              type="file"
              accept=".csv,text/csv"
              onChange={(e) => {
                setFile(e.target.files?.[0] ?? null);
                run.reset();
              }}
            />
          )}
        </Field>
        <Check
          label="Publish imported listings"
          checked={publish}
          onChange={(e) => setPublish(e.target.checked)}
        />
        <Button type="submit" disabled={!file || run.isPending}>
          {run.isPending && run.variables ? "Checking…" : "Check file"}
        </Button>
      </form>
      <ErrorNote error={run.error} />
      {rows && (
        <div className="max-h-72 overflow-auto">
          <table className="w-full">
            <caption className="sr-only">Errors in the file</caption>
            <thead className="text-left text-xs text-stone-600">
              <tr>
                <th className="w-14 py-1">Row</th>
                <th className="pr-2">Column</th>
                <th>Problem</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-stone-200 align-top">
              {rows.map((row, index) => (
                <tr key={index}>
                  <td className="py-1">{row.row}</td>
                  <td className="break-all pr-2">{row.field}</td>
                  <td className="break-words">{row.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {result?.dry_run && (
        <div role="status" className="mt-3 flex flex-wrap items-center gap-3">
          <span>No errors. {result.rows} rows are ready. Nothing has been imported yet.</span>
          <Button variant="primary" disabled={run.isPending} onClick={() => run.mutate(false)}>
            {run.isPending ? "Importing…" : `Import ${result.rows} rows`}
          </Button>
        </div>
      )}
      {result && !result.dry_run && (
        <p role="status" className="mt-3 text-green-900">
          Imported: {result.created} added, {result.updated} updated.
        </p>
      )}
    </Card>
  );
}

function AdminActions({ property }: { property: Property }) {
  const client = useQueryClient();
  const [verifying, setVerifying] = useState(false);
  const done = () => client.invalidateQueries({ queryKey: ["properties"] });
  const patch = useMutation({
    mutationFn: (json: { published?: boolean; available?: boolean }) =>
      api(`/properties/${property.id}`, { method: "PATCH", json }),
    onSuccess: done,
  });
  const verify = useMutation({
    mutationFn: () => api(`/properties/${property.id}/verify-price`, { method: "POST" }),
    onSuccess: async () => {
      await done();
      setVerifying(false);
    },
  });
  const about = <span className="sr-only">: {property.name}</span>;
  return (
    <div className="mt-2 flex flex-wrap gap-2 md:mt-0">
      <Button disabled={patch.isPending} onClick={() => patch.mutate({ published: !property.published })}>
        {property.published ? "Unpublish" : "Publish"}
        {about}
      </Button>
      <Button disabled={patch.isPending} onClick={() => patch.mutate({ available: !property.available })}>
        {property.available ? "Mark sold out" : "Mark available"}
        {about}
      </Button>
      <Button onClick={() => setVerifying(true)}>Verify price{about}</Button>
      <ErrorNote error={patch.error} />
      {verifying && (
        <Confirm
          title="Is this price still correct?"
          confirmLabel="Yes, I have checked it"
          busy={verify.isPending}
          error={verify.error}
          onClose={() => setVerifying(false)}
          onConfirm={() => verify.mutate()}
        >
          <p>
            {property.name}: {money(property.price_inr)}
          </p>
        </Confirm>
      )}
    </div>
  );
}

export default function PropertiesPage() {
  const { zone, isAdmin } = useMe();
  const [published, setPublished] = useState("");
  const [available, setAvailable] = useState("");
  const list = usePaged<Property>(["properties", published, available], "/properties", {
    published,
    available,
  });
  return (
    <>
      <PageHeader title="Properties">
        {isAdmin ? "Only published, available listings are offered to callers." : null}
      </PageHeader>
      {isAdmin && <ImportCsv />}
      <div className="mb-3 grid gap-3 sm:grid-cols-[12rem_12rem]">
        <Field label="Published">
          {(props) => (
            <select {...props} value={published} onChange={(e) => setPublished(e.target.value)}>
              <option value="">All</option>
              <option value="true">Published</option>
              <option value="false">Not published</option>
            </select>
          )}
        </Field>
        <Field label="Availability">
          {(props) => (
            <select {...props} value={available} onChange={(e) => setAvailable(e.target.value)}>
              <option value="">All</option>
              <option value="true">Available</option>
              <option value="false">Not available</option>
            </select>
          )}
        </Field>
      </div>
      {list.isLoading && <Loading what="Loading properties" />}
      <ErrorNote error={list.error} retry={() => void list.refetch()} />
      {list.data && !list.items.length && (
        <Empty>No properties{published || available ? " match these filters" : " yet"}.</Empty>
      )}
      {list.items.length > 0 && (
        <ul className="divide-y divide-stone-200 rounded-lg border border-stone-300 bg-white">
          {list.items.map((item) => (
            <li
              key={item.id}
              className="grid gap-x-4 gap-y-1 p-3 md:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_minmax(0,1fr)]"
            >
              <div className="min-w-0">
                <h2 className="break-words font-semibold">{item.name}</h2>
                <p className="break-words">
                  {item.locality}, {item.city}
                </p>
                <p className="text-xs text-stone-600">
                  {[
                    item.bhk ? `${item.bhk} BHK` : null,
                    words(item.property_type),
                    item.carpet_area_sqft ? `${item.carpet_area_sqft} sq ft` : null,
                    item.possession,
                    item.external_ref,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </p>
              </div>
              <div>
                <p className="text-base font-semibold">{money(item.price_inr)}</p>
                <p className="text-xs text-stone-600">
                  {item.price_verified_at
                    ? `Price verified ${date(item.price_verified_at, zone)}`
                    : "Price never verified"}
                </p>
              </div>
              <div className="flex flex-col gap-2 md:items-end">
                <p className="flex gap-2">
                  <Badge tone={item.published ? "good" : "neutral"}>
                    {item.published ? "Published" : "Not published"}
                  </Badge>
                  <Badge tone={item.available ? "good" : "warn"}>
                    {item.available ? "Available" : "Not available"}
                  </Badge>
                </p>
              </div>
              {isAdmin && (
                <div className="md:col-span-3">
                  <AdminActions property={item} />
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      {list.hasNextPage && (
        <Button
          className="mt-3"
          disabled={list.isFetchingNextPage}
          onClick={() => void list.fetchNextPage()}
        >
          {list.isFetchingNextPage ? "Loading…" : "Load more"}
        </Button>
      )}
    </>
  );
}
