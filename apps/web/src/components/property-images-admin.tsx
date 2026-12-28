"use client";

/* eslint-disable @next/next/no-img-element -- the API serves its own sizes, behind the session. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "@/lib/api";
import type { Property, PropertyImage } from "@/lib/types";
import { imageAlt, imageUrl } from "./property-image";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { Confirm } from "./ui/dialog";
import { Field } from "./ui/field";
import { Empty, ErrorNote } from "./ui/states";

const TYPES = ["image/jpeg", "image/png", "image/webp"];
const MAX_BYTES = 8 * 1024 * 1024;
const KINDS = { photo: "Photo", floor_plan: "Floor plan" } as const;

interface Result {
  name: string;
  state: "waiting" | "uploading" | "added" | "failed";
  message?: string;
}

const STATES = { waiting: "Waiting", uploading: "Uploading…", added: "Added", failed: "Failed" };

function useRefresh() {
  const client = useQueryClient();
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: ["properties"] }),
      client.invalidateQueries({ queryKey: ["matches"] }),
    ]);
}

function Upload({ property }: { property: Property }) {
  const refresh = useRefresh();
  const input = useRef<HTMLInputElement>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [kind, setKind] = useState<PropertyImage["kind"]>("photo");
  const [caption, setCaption] = useState("");
  const [results, setResults] = useState<Result[]>([]);
  const [busy, setBusy] = useState(false);

  async function upload() {
    setBusy(true);
    setResults(files.map((file) => ({ name: file.name, state: "waiting" })));
    const report = (index: number, state: Result["state"], message?: string) =>
      setResults((old) => old.map((r, n) => (n === index ? { ...r, state, message } : r)));
    // One at a time, so each file has its own result and the server is not flooded.
    for (const [index, file] of files.entries()) {
      if (!TYPES.includes(file.type)) {
        report(index, "failed", "Not a JPEG, PNG or WebP image.");
        continue;
      }
      if (file.size > MAX_BYTES) {
        report(index, "failed", "Larger than 8 MB.");
        continue;
      }
      report(index, "uploading");
      const form = new FormData();
      form.set("file", file);
      form.set("kind", kind);
      if (caption.trim()) form.set("caption", caption.trim());
      try {
        await api(`/properties/${property.id}/images`, { method: "POST", form });
        report(index, "added");
      } catch (error) {
        report(index, "failed", errorMessage(error));
      }
    }
    await refresh();
    setBusy(false);
    setFiles([]);
    setCaption("");
    if (input.current) input.current.value = "";
  }

  return (
    <form
      className="grid gap-3 sm:grid-cols-[10rem_minmax(0,1fr)]"
      onSubmit={(event) => {
        event.preventDefault();
        void upload();
      }}
    >
      <Field
        label="Image files"
        hint="JPEG, PNG or WebP, up to 8 MB each. At most 10 images per property."
        className="sm:col-span-2"
      >
        {(props) => (
          <input
            {...props}
            ref={input}
            type="file"
            multiple
            accept={TYPES.join(",")}
            disabled={busy}
            onChange={(e) => {
              setFiles([...(e.target.files ?? [])]);
              setResults([]);
            }}
          />
        )}
      </Field>
      <Field label="Kind">
        {(props) => (
          <select {...props} value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}>
            {Object.entries(KINDS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        )}
      </Field>
      <Field label="Caption (optional)">
        {(props) => (
          <input {...props} maxLength={120} value={caption} onChange={(e) => setCaption(e.target.value)} />
        )}
      </Field>
      <div className="sm:col-span-2">
        <Button type="submit" variant="primary" disabled={!files.length || busy}>
          {busy ? "Uploading…" : "Upload"}
        </Button>
        <ul aria-label="Upload results" aria-live="polite" className="mt-2 flex flex-col gap-1">
          {results.map((result, index) => (
            <li key={index} className="[overflow-wrap:anywhere]">
              <span className="font-semibold">{result.name}</span>:{" "}
              <span className={result.state === "failed" ? "text-danger" : undefined}>
                {STATES[result.state]}
                {result.message && `. ${result.message}`}
              </span>
            </li>
          ))}
        </ul>
      </div>
    </form>
  );
}

export function ImagesAdmin({ property }: { property: Property }) {
  const refresh = useRefresh();
  const [deleting, setDeleting] = useState<PropertyImage | null>(null);
  const moved = useRef<{ id: string; step: number } | null>(null);
  const list = useRef<HTMLUListElement>(null);
  const images = property.images;

  const order = useMutation({
    mutationFn: (ids: string[]) =>
      api(`/properties/${property.id}/images`, { method: "PATCH", json: { order: ids } }),
    onSuccess: refresh,
  });
  const remove = useMutation({
    mutationFn: (image: PropertyImage) => api(`/property-images/${image.id}`, { method: "DELETE" }),
    onSuccess: async () => {
      await refresh();
      setDeleting(null);
    },
  });

  // Reordering moves the row in the page, which drops focus: put it back on the same button.
  const sequence = images.map((image) => image.id).join();
  useEffect(() => {
    if (!moved.current) return;
    const { id, step } = moved.current;
    moved.current = null;
    list.current?.querySelector<HTMLElement>(`[data-move="${id}${step}"]`)?.focus();
  }, [sequence]);

  function move(index: number, step: number) {
    const to = index + step;
    if (order.isPending || to < 0 || to >= images.length) return;
    const ids = images.map((image) => image.id);
    [ids[index], ids[to]] = [ids[to], ids[index]];
    moved.current = { id: images[index].id, step };
    order.mutate(ids);
  }

  return (
    <Card title="Manage images">
      {!images.length && <Empty>No images yet. The first photo is shown on the list.</Empty>}
      <ul ref={list} aria-label="Images in order" className="mb-4 flex flex-col gap-2">
        {images.map((image, index) => {
          const about = <span className="sr-only">: image {index + 1}</span>;
          return (
            <li key={image.id} className="flex flex-wrap items-center gap-3 rounded-md bg-blush p-2.5">
              <img
                src={imageUrl(image, "thumb")}
                width={image.width}
                height={image.height}
                alt={imageAlt(image, property.name)}
                loading="lazy"
                className="h-16 w-[5.25rem] shrink-0 rounded-xs object-cover"
              />
              <p className="min-w-0 flex-1 basis-32 [overflow-wrap:anywhere]">
                <span className="font-semibold">
                  {index + 1}. {KINDS[image.kind]}
                  {image.is_drawing && " (drawing)"}
                </span>
                <span className="block text-[0.8125rem] text-stone-600">{image.caption ?? "No caption"}</span>
              </p>
              <div className="flex flex-wrap gap-2">
                {/* aria-disabled keeps the button focusable at either end. */}
                {[-1, 1].map((step) => (
                  <Button
                    key={step}
                    data-move={`${image.id}${step}`}
                    aria-disabled={index + step < 0 || index + step >= images.length || order.isPending}
                    className="aria-disabled:cursor-not-allowed aria-disabled:opacity-60"
                    onClick={() => move(index, step)}
                  >
                    {step < 0 ? "Move earlier" : "Move later"}
                    {about}
                  </Button>
                ))}
                <Button variant="danger" onClick={() => setDeleting(image)}>
                  Delete{about}
                </Button>
              </div>
            </li>
          );
        })}
      </ul>
      <ErrorNote error={order.error} />
      <Upload property={property} />
      {deleting && (
        <Confirm
          title="Delete this image?"
          confirmLabel="Yes, delete"
          danger
          busy={remove.isPending}
          error={remove.error}
          onClose={() => {
            remove.reset();
            setDeleting(null);
          }}
          onConfirm={() => remove.mutate(deleting)}
        >
          <img
            src={imageUrl(deleting, "thumb")}
            width={deleting.width}
            height={deleting.height}
            alt={imageAlt(deleting, property.name)}
            className="mb-2 h-auto w-40 rounded-xs"
          />
          <p>It cannot be brought back.</p>
        </Confirm>
      )}
    </Card>
  );
}
