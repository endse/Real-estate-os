"use client";

import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/lib/api";
import { PASSWORD_HINT, PASSWORD_MIN } from "@/lib/password";
import { Button } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { Field } from "./ui/field";
import { ErrorNote } from "./ui/states";

const EMPTY = { current: "", next: "", again: "" };

export function PasswordDialog({ onClose }: { onClose: () => void }) {
  const [values, setValues] = useState(EMPTY);
  const [problem, setProblem] = useState("");
  const change = useMutation({
    mutationFn: () =>
      api("/auth/password", {
        method: "POST",
        json: { current_password: values.current, new_password: values.next },
      }),
    onSuccess: () => setValues(EMPTY),
  });
  const input = (key: keyof typeof EMPTY, autoComplete: string) => ({
    type: "password",
    required: true,
    maxLength: 1024,
    autoComplete,
    value: values[key],
    onChange: (e: React.ChangeEvent<HTMLInputElement>) => {
      change.reset();
      setProblem("");
      setValues((old) => ({ ...old, [key]: e.target.value }));
    },
  });

  return (
    <Dialog title="Change password" onClose={onClose}>
      {change.isSuccess ? (
        <p role="status" className="text-green-900">
          Password changed. Other places where you were signed in are now signed out.
        </p>
      ) : (
        <form
          noValidate
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (!values.current) return setProblem("Enter your current password.");
            if (values.next.length < PASSWORD_MIN) return setProblem(PASSWORD_HINT);
            if (values.next !== values.again) return setProblem("The two new passwords differ.");
            change.mutate();
          }}
        >
          <Field label="Current password">
            {(props) => <input {...props} {...input("current", "current-password")} />}
          </Field>
          <Field label="New password" hint={PASSWORD_HINT}>
            {(props) => <input {...props} {...input("next", "new-password")} />}
          </Field>
          <Field label="New password again">
            {(props) => <input {...props} {...input("again", "new-password")} />}
          </Field>
          <ErrorNote error={problem || change.error} />
          <Button type="submit" variant="primary" className="self-start" disabled={change.isPending}>
            {change.isPending ? "Saving…" : "Save password"}
          </Button>
        </form>
      )}
    </Dialog>
  );
}
