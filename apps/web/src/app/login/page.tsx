"use client";

import { useMutation } from "@tanstack/react-query";
import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { Mark } from "@/components/mark";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/ui/field";
import { ErrorNote } from "@/components/ui/states";
import { api, safeNext } from "@/lib/api";
import { PRODUCT_NAME } from "@/lib/brand";

function LoginForm() {
  const next = useSearchParams().get("next");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: () => api("/auth/login", { method: "POST", json: { email, password } }),
    onSuccess: () => window.location.assign(safeNext(next)),
  });
  const busy = login.isPending || login.isSuccess;
  return (
    <form
      method="post"
      className="flex flex-col gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        login.mutate();
      }}
    >
      <Field label="Email">
        {(props) => (
          <input
            {...props}
            type="email"
            autoComplete="username"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
        )}
      </Field>
      <Field label="Password">
        {(props) => (
          <input
            {...props}
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        )}
      </Field>
      <ErrorNote error={login.error} />
      <Button type="submit" variant="primary" className="min-h-11" disabled={busy}>
        {busy ? "Signing in…" : "Sign in"}
      </Button>
    </form>
  );
}

/** The day line as a picture: a morning gone, the rest of the day ahead. */
function DayMotif() {
  return (
    <svg aria-hidden="true" viewBox="0 0 440 90" className="w-full max-w-md max-md:hidden">
      <path d="M6 45H434" stroke="#fff" strokeWidth="8" strokeLinecap="round" />
      <path d="M6 45H170" stroke="#e8475f" strokeWidth="8" strokeLinecap="round" />
      <path d="M170 18v54" stroke="#3b1233" strokeWidth="4" strokeLinecap="round" />
      <circle cx="70" cy="45" r="9" fill="#e8475f" stroke="#fff" strokeWidth="4" />
      <circle cx="262" cy="45" r="9" fill="#3b1233" stroke="#fff" strokeWidth="4" />
      <circle cx="370" cy="45" r="9" fill="#3b1233" stroke="#fff" strokeWidth="4" />
    </svg>
  );
}

export default function LoginPage() {
  return (
    <main className="grid min-h-dvh grid-cols-[minmax(0,1fr)] content-start md:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)] md:content-stretch">
      <div className="day-ground flex flex-col gap-6 px-6 py-8 md:justify-between md:p-12 lg:p-16">
        <p className="flex items-center gap-3 text-lg font-bold">
          <Mark className="size-12 shrink-0" />
          {PRODUCT_NAME}
        </p>
        <p className="max-w-lg font-display text-[1.75rem] font-bold leading-tight tracking-tight md:text-[2.75rem]">
          Your calls, leads and site visits, in one place.
        </p>
        <DayMotif />
      </div>
      <div className="flex items-start justify-center p-4 md:items-center md:p-10">
        <div className="w-full max-w-sm rounded-lg bg-sheet p-6 shadow-card md:p-8">
          <h1 className="page-title mb-1">Sign in</h1>
          <p className="mb-5 text-sub">Use the email your admin set up for you.</p>
          <Suspense>
            <LoginForm />
          </Suspense>
        </div>
      </div>
    </main>
  );
}
