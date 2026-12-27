"use client";

// Public: nothing here may use the signed-in session or ask who the visitor is.
import { useMutation, useQuery } from "@tanstack/react-query";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { ErrorNote, Loading } from "@/components/ui/states";
import { api, ApiError, errorMessage } from "@/lib/api";
import { parseMoney } from "@/lib/format";
import type { PublicForm } from "@/lib/types";

const UNAVAILABLE = "This form is not available. Please contact the business another way.";

const EMPTY = { name: "", phone: "", city: "", bhk: "", budget: "", message: "" };

function problemText(error: unknown): string {
  if (error instanceof ApiError && error.status === 404) return UNAVAILABLE;
  if (error instanceof ApiError && error.status === 429) {
    return "Too many enquiries were sent just now. Please wait a few minutes and try again.";
  }
  return errorMessage(error);
}

function Form({ formKey, form }: { formKey: string; form: PublicForm }) {
  const [values, setValues] = useState(EMPTY);
  const [consent, setConsent] = useState(false);
  const [problem, setProblem] = useState("");
  const send = useMutation({
    mutationFn: (json: Record<string, unknown>) =>
      api(`/public/enquiries/${formKey}`, { method: "POST", json }),
  });
  const bind = (name: keyof typeof EMPTY) => ({
    name,
    value: values[name],
    onChange: (
      e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>,
    ) => setValues((old) => ({ ...old, [name]: e.target.value })),
  });

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setProblem("");
    send.reset();
    const name = values.name.trim();
    const phone = values.phone.trim();
    if (!name || !phone) return setProblem("Enter your name and phone number.");
    const budget = parseMoney(values.budget);
    if (budget === undefined) return setProblem("Budget: write 85 lakh or 1.2 crore.");
    if (!consent) {
      return setProblem("Please tick the consent box. We cannot accept the enquiry without it.");
    }
    const body: Record<string, unknown> = { name, phone, consent: true };
    if (values.message.trim()) body.message = values.message.trim();
    if (values.city.trim()) body.city = values.city.trim();
    if (values.bhk) body.bhk = Number(values.bhk);
    if (budget) body.budget_max_inr = budget;
    body.page_url = window.location.origin + window.location.pathname;
    // Read from the page itself: a script that fills the trap may not fire change events.
    const trap = new FormData(event.currentTarget).get("website");
    if (trap) body.website = trap;
    send.mutate(body);
  }

  if (send.isSuccess) {
    return (
      <div role="status">
        <p className="text-base font-semibold">Thank you. We have your enquiry.</p>
        <p className="mt-2">You may get a call about it from an AI assistant.</p>
      </div>
    );
  }

  return (
    <form method="post" noValidate className="flex flex-col gap-3" onSubmit={submit}>
      <Field label="Name">
        {(props) => (
          <input {...props} required autoComplete="name" maxLength={120} {...bind("name")} />
        )}
      </Field>
      <Field label="Phone">
        {(props) => (
          <input
            {...props}
            type="tel"
            required
            autoComplete="tel"
            maxLength={20}
            {...bind("phone")}
          />
        )}
      </Field>
      <Field label="City">
        {(props) => (
          <input {...props} autoComplete="address-level2" maxLength={60} {...bind("city")} />
        )}
      </Field>
      <Field label="Size (BHK)">
        {(props) => (
          <select {...props} {...bind("bhk")}>
            <option value="">Not sure</option>
            {[1, 2, 3, 4, 5].map((n) => (
              <option key={n} value={n}>
                {n} BHK
              </option>
            ))}
          </select>
        )}
      </Field>
      <Field label="Budget up to" hint="For example 85 lakh or 1.2 crore">
        {(props) => <input {...props} maxLength={30} {...bind("budget")} />}
      </Field>
      <Field label="Message">
        {(props) => <textarea {...props} rows={3} maxLength={1000} {...bind("message")} />}
      </Field>
      <div aria-hidden="true" className="absolute -left-[10000px] top-auto size-px overflow-hidden">
        <label>
          Website
          <input type="text" name="website" tabIndex={-1} autoComplete="off" />
        </label>
      </div>
      <label className="flex items-start gap-2">
        <input
          type="checkbox"
          className="mt-1 size-4 shrink-0 accent-accent"
          checked={consent}
          onChange={(e) => setConsent(e.target.checked)}
        />
        <span className="min-w-0 whitespace-pre-line break-words">{form.consent_text}</span>
      </label>
      <ErrorNote error={problem || (send.error && problemText(send.error))} />
      <Button type="submit" variant="primary" disabled={send.isPending}>
        {send.isPending ? "Sending…" : "Send enquiry"}
      </Button>
    </form>
  );
}

export function EnquiryForm() {
  const { key } = useParams<{ key: string }>();
  const formKey = encodeURIComponent(key);
  const form = useQuery({
    queryKey: ["enquiry-form", key],
    queryFn: () => api<PublicForm>(`/public/enquiry-forms/${formKey}`),
    // The wording cannot change, and a reload must not disturb what is being typed.
    staleTime: Infinity,
  });
  const missing = form.error instanceof ApiError && form.error.status === 404;
  return (
    <main className="mx-auto my-4 w-[min(28rem,calc(100vw-1.5rem))] rounded-lg border border-stone-300 bg-white p-4 sm:my-10 sm:p-5">
      {form.data ? (
        <>
          <h1 className="mb-1 break-words text-xl font-semibold">{form.data.org_name}</h1>
          <p className="mb-4 text-stone-600">Send us your enquiry.</p>
          <Form formKey={formKey} form={form.data} />
        </>
      ) : form.error ? (
        <>
          <h1 className="mb-1 text-xl font-semibold">Enquiry</h1>
          <ErrorNote
            error={missing ? UNAVAILABLE : problemText(form.error)}
            retry={missing ? undefined : () => void form.refetch()}
          />
        </>
      ) : (
        <Loading what="Loading form" />
      )}
    </main>
  );
}
