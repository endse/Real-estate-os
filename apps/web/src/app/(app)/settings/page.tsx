"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { AgentSettings } from "@/components/agent-settings";
import { Staff } from "@/components/staff";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, PageHeader } from "@/components/ui/card";
import { Confirm } from "@/components/ui/dialog";
import { Check, Field } from "@/components/ui/field";
import { Empty, ErrorNote, Loading } from "@/components/ui/states";
import { api } from "@/lib/api";
import { date, time } from "@/lib/format";
import { useMe } from "@/lib/session";
import { cn } from "@/lib/utils";
import type { CallbackSettings, EnquiryForm } from "@/lib/types";

const KEY = ["callback-settings"];
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

const MODES: Record<CallbackSettings["mode"], string> = {
  off: "Off. This system makes no AI calls. Enquiries are saved and become follow-ups.",
  dev: "Development. No phone network is used: calls ring only on the developer phone page.",
  test: "Test. Real calls are made, but only to the listed test numbers.",
  live: "Live. Real calls are made to anyone the checks allow.",
};

type Editable = Pick<
  CallbackSettings,
  "enabled" | "opens" | "closes" | "weekdays" | "max_attempts"
>;

function Readiness({ settings }: { settings: CallbackSettings }) {
  const { zone } = useMe();
  const { approval } = settings;
  return (
    <Card title="Can calls be made?">
      <dl className="flex flex-col gap-2">
        <div>
          <dt className="text-xs font-semibold text-stone-600">Server mode</dt>
          <dd>{MODES[settings.mode] ?? "Not recognised. Ask your system administrator."}</dd>
        </div>
        <div>
          <dt className="text-xs font-semibold text-stone-600">Calling number</dt>
          <dd className="break-words">{settings.caller_id ?? "Not set"}</dd>
        </div>
        <div>
          <dt className="text-xs font-semibold text-stone-600">Approval</dt>
          <dd className="break-words">
            {approval ? (
              <>
                <p>
                  An approval is stored, valid until {date(approval.valid_until, zone)},{" "}
                  {time(approval.valid_until, zone)}.
                </p>
                <p className="text-xs text-stone-600">
                  {approval.kind === "dev" ? "Development approval" : "Operator approval"} ·
                  reference {approval.reference} · approved by {approval.approved_by}
                </p>
              </>
            ) : (
              <p className="text-amber-900">
                No approval is valid now. Calls cannot start without one.
              </p>
            )}
            <p className="text-xs text-stone-600">
              Approvals are recorded from the command line, not on this screen.
            </p>
          </dd>
        </div>
      </dl>
    </Card>
  );
}

function Rules({ settings }: { settings: CallbackSettings }) {
  const client = useQueryClient();
  const [draft, setDraft] = useState<Partial<Editable>>({});
  const [confirming, setConfirming] = useState(false);
  const [problem, setProblem] = useState("");
  const values = { ...settings, ...draft };
  const changes: Partial<Editable> = {};
  for (const key of ["enabled", "opens", "closes", "weekdays", "max_attempts"] as const) {
    if (String(values[key]) !== String(settings[key])) {
      Object.assign(changes, { [key]: values[key] });
    }
  }
  const dirty = Object.keys(changes).length > 0;
  const save = useMutation({
    mutationFn: (json: Partial<Editable>) =>
      api("/callback-settings", { method: "PATCH", json }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: KEY });
      // Whether AI calls can be chosen comes with the signed-in user.
      void client.invalidateQueries({ queryKey: ["me"] });
      setDraft({});
      setConfirming(false);
    },
  });
  const set = (change: Partial<Editable>) => {
    save.reset();
    setDraft((old) => ({ ...old, ...change }));
  };

  function submit(event: React.FormEvent) {
    event.preventDefault();
    setProblem("");
    const { opens, closes, weekdays } = values;
    if (!opens || !closes || opens < "09:00" || closes > "21:00" || opens >= closes) {
      return setProblem("Calling hours must be between 09:00 and 21:00, opening before closing.");
    }
    if (!weekdays.length) return setProblem("Choose at least one day.");
    if (changes.enabled) return setConfirming(true);
    save.mutate(changes);
  }

  return (
    <Card title="Callback rules">
      <form noValidate className="flex flex-col gap-3" onSubmit={submit}>
        <Check
          label="AI callbacks are on"
          checked={values.enabled}
          onChange={(e) => set({ enabled: e.target.checked })}
        />
        <div className="grid grid-cols-2 gap-3">
          <Field label="Calls from">
            {(props) => (
              <input
                {...props}
                type="time"
                value={values.opens}
                onChange={(e) => set({ opens: e.target.value })}
              />
            )}
          </Field>
          <Field label="Calls until">
            {(props) => (
              <input
                {...props}
                type="time"
                value={values.closes}
                onChange={(e) => set({ closes: e.target.value })}
              />
            )}
          </Field>
        </div>
        <fieldset>
          <legend className="text-xs font-semibold text-stone-700">Days</legend>
          <div className="flex flex-wrap gap-x-4">
            {DAYS.map((label, day) => (
              <Check
                key={label}
                label={label}
                checked={values.weekdays.includes(day)}
                onChange={(e) =>
                  set({
                    weekdays: e.target.checked
                      ? [...values.weekdays, day].sort()
                      : values.weekdays.filter((d) => d !== day),
                  })
                }
              />
            ))}
          </div>
        </fieldset>
        <Field label="Attempts per enquiry" className="max-w-40">
          {(props) => (
            <select
              {...props}
              value={values.max_attempts}
              onChange={(e) => set({ max_attempts: Number(e.target.value) })}
            >
              {[1, 2, 3].map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          )}
        </Field>
        <ErrorNote error={problem || (!confirming && save.error)} />
        {save.isSuccess && !dirty && (
          <p role="status" className="text-green-900">
            Settings saved.
          </p>
        )}
        <Button
          type="submit"
          variant="primary"
          className="self-start"
          disabled={!dirty || save.isPending}
        >
          {save.isPending ? "Saving…" : "Save settings"}
        </Button>
      </form>
      {confirming && (
        <Confirm
          title="Turn on AI callbacks?"
          confirmLabel="Yes, turn on"
          busy={save.isPending}
          error={save.error}
          onClose={() => {
            save.reset();
            setConfirming(false);
          }}
          onConfirm={() => save.mutate(changes)}
        >
          <p>
            People who send an enquiry form and agree to be called may then be phoned by the AI
            assistant, when the server mode, a valid approval and the other checks allow it.
          </p>
        </Confirm>
      )}
    </Card>
  );
}

function FormRow({ form }: { form: EnquiryForm }) {
  const client = useQueryClient();
  const [copied, setCopied] = useState("");
  const link = `${window.location.origin}/enquire/${form.key}`;
  const toggle = useMutation({
    mutationFn: () =>
      api(`/enquiry-forms/${form.key}`, { method: "PATCH", json: { active: !form.active } }),
    onSuccess: () => client.invalidateQueries({ queryKey: KEY }),
  });
  const about = <span className="sr-only">: {form.name}</span>;

  async function copy() {
    try {
      await navigator.clipboard.writeText(link);
      setCopied("Link copied.");
    } catch {
      setCopied("Could not copy. Select the link and copy it.");
    }
  }

  return (
    <li className="py-3 first:pt-0">
      <p className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 break-words font-semibold">{form.name}</span>
        <Badge tone={form.active ? "good" : "neutral"}>{form.active ? "Active" : "Off"}</Badge>
      </p>
      <p className="break-all">
        <a href={link} className="link" target="_blank" rel="noreferrer">
          {link}
        </a>
      </p>
      <p className="whitespace-pre-line break-words text-xs text-stone-600">{form.consent_text}</p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <Button onClick={() => void copy()}>Copy link{about}</Button>
        <Button disabled={toggle.isPending} onClick={() => toggle.mutate()}>
          {form.active ? "Switch off" : "Switch on"}
          {about}
        </Button>
        <span role="status" className="text-xs text-stone-600">
          {copied}
        </span>
      </div>
      <ErrorNote error={toggle.error} />
    </li>
  );
}

function AddForm() {
  const client = useQueryClient();
  const [name, setName] = useState("");
  const [consent, setConsent] = useState("");
  const add = useMutation({
    mutationFn: () =>
      api<EnquiryForm>("/enquiry-forms", {
        method: "POST",
        json: { name: name.trim(), consent_text: consent.trim() },
      }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: KEY });
      setName("");
      setConsent("");
    },
  });
  return (
    <form
      className="mt-3 flex flex-col gap-3 border-t border-stone-200 pt-3"
      onSubmit={(event) => {
        event.preventDefault();
        add.mutate();
      }}
    >
      <h3 className="font-semibold">Add a form</h3>
      <Field label="Form name">
        {(props) => (
          <input
            {...props}
            required
            maxLength={120}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        )}
      </Field>
      <Field
        label="Consent text"
        hint="Visitors must tick a box beside these words. Have them checked by a lawyer. They cannot be edited later: to change them, add a new form."
      >
        {(props) => (
          <textarea
            {...props}
            required
            rows={4}
            maxLength={1000}
            value={consent}
            onChange={(e) => setConsent(e.target.value)}
          />
        )}
      </Field>
      <ErrorNote error={add.error} />
      <Button type="submit" className="self-start" disabled={add.isPending}>
        {add.isPending ? "Saving…" : "Add form"}
      </Button>
    </form>
  );
}

const SECTIONS = [
  ["agent", "Agent"],
  ["callbacks", "Callbacks"],
  ["forms", "Enquiry forms"],
  ["staff", "Staff"],
] as const;

// Room above a section that a link has scrolled to.
const SECTION = "mb-4 flex min-w-0 scroll-mt-4 break-inside-avoid flex-col gap-4 md:mb-[1.375rem]";

function Settings() {
  const settings = useQuery({
    queryKey: KEY,
    queryFn: () => api<CallbackSettings>("/callback-settings"),
  });
  const data = settings.data;
  const waiting = (
    <>
      {settings.isLoading && <Loading what="Loading settings" />}
      <ErrorNote error={settings.error} retry={() => void settings.refetch()} />
    </>
  );
  return (
    <div className="lg:grid lg:grid-cols-[11rem_minmax(0,1fr)] lg:items-start lg:gap-[1.375rem]">
      <nav aria-label="Settings sections" className="mb-4 lg:sticky lg:top-4 lg:mb-0">
        <ul className="flex flex-wrap gap-2 lg:flex-col">
          {SECTIONS.map(([id, label]) => (
            <li key={id}>
              <a href={`#${id}`} className={cn(buttonVariants(), "w-full lg:justify-start")}>
                {label}
              </a>
            </li>
          ))}
        </ul>
      </nav>
      {/* Columns balance themselves, so neither half is left empty. */}
      <div className="min-w-0 lg:columns-2 lg:gap-[1.375rem]">
        <div id="agent" className={SECTION}>
          <AgentSettings />
        </div>
        <div id="callbacks" className={SECTION}>
          {data ? (
            <>
              <Readiness settings={data} />
              <Rules settings={data} />
            </>
          ) : (
            <Card title="Callbacks">{waiting}</Card>
          )}
        </div>
        <div id="forms" className={SECTION}>
          <Card title="Enquiry forms">
            {!data && waiting}
            {data && (
              <>
                {!data.forms.length && <Empty>No forms yet.</Empty>}
                <ul className="divide-y divide-stone-200">
                  {data.forms.map((form) => (
                    <FormRow key={form.key} form={form} />
                  ))}
                </ul>
                <AddForm />
              </>
            )}
          </Card>
        </div>
        <div id="staff" className={SECTION}>
          <Staff />
        </div>
      </div>
    </div>
  );
}

export default function SettingsPage() {
  const { isAdmin } = useMe();
  return (
    <>
      <PageHeader title="Settings">The agent, AI callbacks, enquiry forms and staff.</PageHeader>
      {isAdmin ? <Settings /> : <Empty>Only an admin can see or change these settings.</Empty>}
    </>
  );
}
