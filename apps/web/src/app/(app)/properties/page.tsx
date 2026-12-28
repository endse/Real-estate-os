"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { PropertyForm } from "@/components/property-form";
import { DemoBadge, FrontImage } from "@/components/property-image";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { PageHeader, TOOLBAR } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Check, Field } from "@/components/ui/field";
import { Empty, ErrorNote, Loading, LoadMore } from "@/components/ui/states";
import { api, ApiError } from "@/lib/api";
import { date, facts, money } from "@/lib/format";
import { usePaged } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { ImportResult, Property } from "@/lib/types";
import { cn } from "@/lib/utils";

function ImportCsv({ onClose }: { onClose: () => void }) {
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
    <Dialog title="Import from CSV" onClose={onClose}>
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
          className="w-full"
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
    </Dialog>
  );
}

export default function PropertiesPage() {
  const { zone, isAdmin } = useMe();
  const router = useRouter();
  const [published, setPublished] = useState("");
  const [available, setAvailable] = useState("");
  const [adding, setAdding] = useState(false);
  const [importing, setImporting] = useState(false);
  const list = usePaged<Property>(["properties", published, available], "/properties", {
    published,
    available,
  });
  return (
    <>
      <PageHeader
        title="Properties"
        action={
          isAdmin && (
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => setImporting(true)}>Import CSV</Button>
              <Button variant="primary" onClick={() => setAdding(true)}>
                Add property
              </Button>
            </div>
          )
        }
      >
        {isAdmin ? "Only published, available listings are offered to callers." : null}
      </PageHeader>
      {importing && <ImportCsv onClose={() => setImporting(false)} />}
      {adding && (
        <PropertyForm
          onClose={() => setAdding(false)}
          onSaved={(saved) => router.push(`/properties/${saved.id}`)}
        />
      )}
      <div className={cn(TOOLBAR, "mb-4 grid grid-cols-2 gap-3 sm:grid-cols-[12rem_12rem]")}>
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
        <ul
          aria-label="Properties"
          className="grid grid-cols-[repeat(auto-fill,minmax(min(100%,18rem),1fr))] gap-4 md:gap-[1.375rem]"
        >
          {list.items.map((item) => (
            <li
              key={item.id}
              className="relative flex min-w-0 flex-col overflow-hidden rounded-lg bg-sheet shadow-card hover:bg-blush"
            >
              <FrontImage property={item} />
              <div className="flex flex-1 flex-col gap-1.5 p-[1.125rem]">
                <h2 className="section-title [overflow-wrap:anywhere]">
                  <Link href={`/properties/${item.id}`} className="stretch !rounded-lg">
                    {item.name}
                  </Link>
                </h2>
                <p className="[overflow-wrap:anywhere]">
                  {item.locality}, {item.city}
                </p>
                <p className="text-[0.8125rem] text-stone-600 [overflow-wrap:anywhere]">
                  {facts(item)} ·{" "}
                  <span className="inline-block max-w-full">{item.external_ref}</span>
                </p>
                <p className="font-display text-xl font-bold">{money(item.price_inr)}</p>
                <p className="text-[0.8125rem] text-stone-600">
                  {item.price_verified_at
                    ? `Price verified ${date(item.price_verified_at, zone)}`
                    : "Price never verified"}
                </p>
                <p className="mt-auto flex flex-wrap gap-2 pt-1">
                  <Badge tone={item.published ? "good" : "neutral"}>
                    {item.published ? "Published" : "Not published"}
                  </Badge>
                  <Badge tone={item.available ? "good" : "warn"}>
                    {item.available ? "Available" : "Not available"}
                  </Badge>
                  <DemoBadge property={item} />
                </p>
              </div>
            </li>
          ))}
        </ul>
      )}
      <LoadMore list={list} />
    </>
  );
}
