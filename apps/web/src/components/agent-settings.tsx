"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/lib/api";
import type { OrgSettings } from "@/lib/types";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { Field } from "./ui/field";
import { ErrorNote, Loading } from "./ui/states";

/** Letters and their marks in any script, spaces and . ' - */
const NAME = /^[\p{L}\p{M} .'-]{1,40}$/u;
const NUMBERS = {
  visit_minutes: { label: "Visit length (minutes)", min: 15, max: 240 },
  price_fresh_days: { label: "Price stays confirmed for (days)", min: 1, max: 90 },
} as const;
type Key = "agent_name" | keyof typeof NUMBERS;

function Form({ settings }: { settings: OrgSettings }) {
  const client = useQueryClient();
  const [draft, setDraft] = useState<Partial<Record<Key, string>>>({});
  const [problem, setProblem] = useState("");
  const value = (key: Key) => draft[key] ?? String(settings[key]);
  const changes: Partial<Record<Key, string | number>> = {};
  if (value("agent_name").trim() !== settings.agent_name) {
    changes.agent_name = value("agent_name").trim();
  }
  for (const key of Object.keys(NUMBERS) as (keyof typeof NUMBERS)[]) {
    if (value(key) !== String(settings[key])) changes[key] = Number(value(key));
  }
  const dirty = Object.keys(changes).length > 0;
  const save = useMutation({
    mutationFn: () => api("/org-settings", { method: "PATCH", json: changes }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["org-settings"] });
      setDraft({});
    },
  });
  const set = (key: Key, next: string) => {
    save.reset();
    setProblem("");
    setDraft((old) => ({ ...old, [key]: next }));
  };

  return (
    <form
      noValidate
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (!NAME.test(value("agent_name").trim())) {
          return setProblem("The name must be 1 to 40 letters, spaces and . ' - only.");
        }
        for (const [key, { label, min, max }] of Object.entries(NUMBERS)) {
          const n = Number(value(key as Key));
          if (!Number.isInteger(n) || n < min || n > max) {
            return setProblem(`${label} must be a whole number from ${min} to ${max}.`);
          }
        }
        save.mutate();
      }}
    >
      <Field label="Agent name" hint="The agent says this name to callers.">
        {(props) => (
          <input
            {...props}
            maxLength={40}
            value={value("agent_name")}
            onChange={(e) => set("agent_name", e.target.value)}
          />
        )}
      </Field>
      <div className="grid gap-3 sm:grid-cols-2">
        {(Object.keys(NUMBERS) as (keyof typeof NUMBERS)[]).map((key) => (
          <Field key={key} label={NUMBERS[key].label} hint={`${NUMBERS[key].min} to ${NUMBERS[key].max}`}>
            {(props) => (
              <input
                {...props}
                type="number"
                min={NUMBERS[key].min}
                max={NUMBERS[key].max}
                value={value(key)}
                onChange={(e) => set(key, e.target.value)}
              />
            )}
          </Field>
        ))}
      </div>
      <dl className="flex flex-col gap-2">
        <div>
          <dt className="text-[0.8125rem] font-semibold text-stone-700">Lines the agent answers</dt>
          <dd className="break-words">{settings.lines.join(", ") || "None set"}</dd>
        </div>
        <div>
          <dt className="text-[0.8125rem] font-semibold text-stone-700">Talk to the agent from the CRM</dt>
          <dd>{settings.browser_calls ? "Available on the Calls page." : "Not set up on this server."}</dd>
        </div>
      </dl>
      <ErrorNote error={problem || save.error} />
      {save.isSuccess && !dirty && (
        <p role="status" className="text-green-900">
          Saved. It applies from the next call.
        </p>
      )}
      <Button type="submit" variant="primary" className="self-start" disabled={!dirty || save.isPending}>
        {save.isPending ? "Saving…" : "Save agent"}
      </Button>
    </form>
  );
}

export function AgentSettings() {
  const settings = useQuery({
    queryKey: ["org-settings"],
    queryFn: () => api<OrgSettings>("/org-settings"),
  });
  return (
    <Card title="Agent">
      {settings.isLoading && <Loading what="Loading agent settings" />}
      <ErrorNote error={settings.error} retry={() => void settings.refetch()} />
      {settings.data && <Form settings={settings.data} />}
    </Card>
  );
}
