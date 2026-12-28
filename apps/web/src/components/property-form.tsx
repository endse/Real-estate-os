"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/lib/api";
import { money, moneyInput, parseMoney, words } from "@/lib/format";
import type { Property, PropertyType, Purpose } from "@/lib/types";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { Check, Field } from "./ui/field";
import { ErrorNote } from "./ui/states";

const TYPES: PropertyType[] = ["apartment", "builder_floor", "villa", "plot"];
const PURPOSES: Purpose[] = ["live_in", "investment"];
const MIN_PRICE = 100_000;

interface Draft {
  external_ref: string;
  name: string;
  city: string;
  locality: string;
  property_type: PropertyType;
  price: string;
  bhk: string;
  carpet_area_sqft: string;
  possession: string;
  amenities: string;
  purposes: Purpose[];
}

const start = (property?: Property): Draft => ({
  external_ref: property?.external_ref ?? "",
  name: property?.name ?? "",
  city: property?.city ?? "",
  locality: property?.locality ?? "",
  property_type: property?.property_type ?? "apartment",
  price: moneyInput(property?.price_inr ?? null),
  bhk: String(property?.bhk ?? ""),
  carpet_area_sqft: String(property?.carpet_area_sqft ?? ""),
  possession: property?.possession ?? "",
  amenities: property?.amenities.join("\n") ?? "",
  purposes: property?.purposes ?? [...PURPOSES],
});

/** The fields as the API takes them; an empty optional one is null. */
function values(draft: Draft) {
  const number = (text: string) => (text.trim() ? Number(text) : null);
  const amenities = draft.amenities
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  return {
    name: draft.name.trim(),
    city: draft.city.trim(),
    locality: draft.locality.trim(),
    property_type: draft.property_type,
    price_inr: parseMoney(draft.price),
    bhk: number(draft.bhk),
    carpet_area_sqft: number(draft.carpet_area_sqft),
    possession: draft.possession.trim() || null,
    amenities: amenities.length ? amenities : null,
    purposes: draft.purposes.length ? PURPOSES.filter((p) => draft.purposes.includes(p)) : null,
  };
}

function problemWith(draft: Draft, adding: boolean): string {
  const { name, city, locality, price_inr, bhk, carpet_area_sqft } = values(draft);
  if (adding && !draft.external_ref.trim()) return "Enter a reference.";
  if (!name || !city || !locality) return "Name, city and locality are needed.";
  if (typeof price_inr !== "number" || price_inr < MIN_PRICE) {
    return "Enter the price as 8500000, 85 lakh or 1.2 crore.";
  }
  const whole = (value: number | null, high: number) =>
    value === null || (Number.isInteger(value) && value >= 1 && value <= high);
  if (!whole(bhk, 10)) return "BHK must be a whole number from 1 to 10.";
  if (!whole(carpet_area_sqft, 10_000_000)) return "Carpet area must be a whole number of sq ft.";
  return "";
}

/** Adding a property, or editing one when `property` is given. */
export function PropertyForm({
  property,
  onClose,
  onSaved,
}: {
  property?: Property;
  onClose: () => void;
  onSaved: (saved: Property) => void;
}) {
  const client = useQueryClient();
  // What the form was opened with, so a refresh cannot turn untouched fields into changes.
  const [opened] = useState(() => start(property));
  const [draft, setDraft] = useState(opened);
  const [problem, setProblem] = useState("");
  const price = parseMoney(draft.price);
  const newPrice = property && typeof price === "number" && price !== property.price_inr;

  const save = useMutation({
    mutationFn: () => {
      const now = values(draft);
      if (!property) {
        const given = Object.fromEntries(Object.entries(now).filter(([, v]) => v !== null));
        return api<Property>("/properties", {
          method: "POST",
          json: { external_ref: draft.external_ref.trim(), ...given },
        });
      }
      const before: Record<string, unknown> = values(opened);
      const changed = Object.fromEntries(
        Object.entries(now).filter(([k, v]) => JSON.stringify(v) !== JSON.stringify(before[k])),
      );
      return api<Property>(`/properties/${property.id}/details`, {
        method: "PATCH",
        json: changed,
      });
    },
    onSuccess: async (saved) => {
      await Promise.all([
        client.invalidateQueries({ queryKey: ["properties"] }),
        client.invalidateQueries({ queryKey: ["matches"] }),
      ]);
      onSaved(saved);
    },
  });

  const set = (change: Partial<Draft>) => {
    save.reset();
    setProblem("");
    setDraft((old) => ({ ...old, ...change }));
  };
  const text = (
    key: Exclude<keyof Draft, "purposes" | "property_type">,
    label: string,
    maxLength: number,
    extra: React.ComponentProps<"input"> = {},
    hint?: string,
    className?: string,
  ) => (
    <Field label={label} hint={hint} className={className}>
      {(props) => (
        <input
          {...props}
          {...extra}
          maxLength={maxLength}
          value={draft[key]}
          onChange={(e) => set({ [key]: e.target.value })}
        />
      )}
    </Field>
  );

  return (
    <Dialog title={property ? "Edit property" : "Add property"} onClose={onClose}>
      <form
        noValidate
        className="grid gap-3 sm:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault();
          const found = problemWith(draft, !property);
          if (found) return setProblem(found);
          save.mutate();
        }}
      >
        {!property &&
          text("external_ref", "Reference", 40, {}, "Your own code. It cannot be changed later.")}
        {text("name", "Name", 120, {}, undefined, property ? "sm:col-span-2" : undefined)}
        {text("city", "City", 60)}
        {text("locality", "Locality", 80)}
        <Field label="Property type">
          {(props) => (
            <select
              {...props}
              value={draft.property_type}
              onChange={(e) => set({ property_type: e.target.value as PropertyType })}
            >
              {TYPES.map((type) => (
                <option key={type} value={type}>
                  {words(type)}
                </option>
              ))}
            </select>
          )}
        </Field>
        <div>
          {text("price", "Price", 30, {}, "For example 85 lakh or 1.2 crore.")}
          <p aria-live="polite" className="text-[0.8125rem] font-semibold">
            {typeof price === "number" && price >= MIN_PRICE ? `That is ${money(price)}` : ""}
          </p>
        </div>
        {newPrice && (
          <p role="note" className="rounded-sm bg-amber-100 p-2 text-amber-950 sm:col-span-2">
            A new price must be verified again before the agent quotes it as confirmed.
          </p>
        )}
        {text("bhk", "BHK", 2, { inputMode: "numeric" })}
        {text("carpet_area_sqft", "Carpet area (sq ft)", 8, { inputMode: "numeric" })}
        {text("possession", "Possession", 60, {}, undefined, "sm:col-span-2")}
        <Field label="Amenities" hint="One on each line." className="sm:col-span-2">
          {(props) => (
            <textarea
              {...props}
              rows={4}
              value={draft.amenities}
              onChange={(e) => set({ amenities: e.target.value })}
            />
          )}
        </Field>
        <fieldset className="sm:col-span-2">
          <legend className="text-[0.8125rem] font-semibold text-stone-700">Suits buyers who want</legend>
          <div className="flex flex-wrap gap-x-4">
            {PURPOSES.map((purpose) => (
              <Check
                key={purpose}
                label={purpose === "live_in" ? "To live in" : "Investment"}
                checked={draft.purposes.includes(purpose)}
                onChange={(e) =>
                  set({
                    purposes: e.target.checked
                      ? [...draft.purposes, purpose]
                      : draft.purposes.filter((p) => p !== purpose),
                  })
                }
              />
            ))}
          </div>
        </fieldset>
        <div className="sm:col-span-2">
          <ErrorNote error={problem || save.error} />
          <Button type="submit" variant="primary" disabled={save.isPending}>
            {save.isPending ? "Saving…" : property ? "Save changes" : "Save property"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
