"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "@/lib/api";
import { PASSWORD_HINT, PASSWORD_MIN } from "@/lib/password";
import { useUsers } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { Role, User } from "@/lib/types";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { Confirm, Dialog } from "./ui/dialog";
import { Check, Field } from "./ui/field";
import { ErrorNote, Loading } from "./ui/states";

const ROLES: Record<Role, string> = { sales: "Sales", admin: "Admin" };

function ResetPassword({ user, onClose }: { user: User; onClose: () => void }) {
  const [password, setPassword] = useState("");
  const [problem, setProblem] = useState("");
  const reset = useMutation({
    mutationFn: () => api(`/users/${user.id}/password`, { method: "POST", json: { password } }),
    onSuccess: () => setPassword(""),
  });
  return (
    <Dialog title={`Reset password for ${user.full_name}`} onClose={onClose}>
      {reset.isSuccess ? (
        <p role="status" className="text-green-900">
          Password set. {user.full_name} has been signed out everywhere.
        </p>
      ) : (
        <form
          noValidate
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (password.length < PASSWORD_MIN) return setProblem(PASSWORD_HINT);
            reset.mutate();
          }}
        >
          <p>They are signed out everywhere and use this password from now on.</p>
          <Field label="New password" hint={PASSWORD_HINT}>
            {(props) => (
              <input
                {...props}
                type="password"
                autoComplete="new-password"
                maxLength={1024}
                value={password}
                onChange={(e) => {
                  reset.reset();
                  setProblem("");
                  setPassword(e.target.value);
                }}
              />
            )}
          </Field>
          <ErrorNote error={problem || reset.error} />
          <Button type="submit" variant="primary" className="self-start" disabled={reset.isPending}>
            {reset.isPending ? "Saving…" : "Set password"}
          </Button>
        </form>
      )}
    </Dialog>
  );
}

function Member({ user }: { user: User }) {
  const me = useMe();
  const client = useQueryClient();
  const [asking, setAsking] = useState<"off" | "password" | null>(null);
  const self = user.id === me.user.id;
  const active = useMutation({
    mutationFn: (next: boolean) =>
      api(`/users/${user.id}`, { method: "PATCH", json: { active: next } }),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["users"] });
      setAsking(null);
    },
  });
  const about = <span className="sr-only">: {user.full_name}</span>;
  return (
    <li className="py-3 first:pt-0">
      <p className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 font-semibold [overflow-wrap:anywhere]">{user.full_name}</span>
        <Badge>{ROLES[user.role]}</Badge>
        {!user.active && <Badge tone="warn">Deactivated</Badge>}
        {self && <Badge tone="accent">You</Badge>}
      </p>
      <p className="text-[0.8125rem] text-stone-600 [overflow-wrap:anywhere]">
        {user.email} · {user.takes_visits ? "Takes visits" : "Does not take visits"}
      </p>
      {!self && (
        <div className="mt-2 flex flex-wrap gap-2">
          <Button onClick={() => setAsking("password")}>Reset password{about}</Button>
          {user.active ? (
            <Button variant="danger" onClick={() => setAsking("off")}>
              Deactivate{about}
            </Button>
          ) : (
            <Button disabled={active.isPending} onClick={() => active.mutate(true)}>
              Reactivate{about}
            </Button>
          )}
        </div>
      )}
      {asking !== "off" && <ErrorNote error={active.error} />}
      {asking === "off" && (
        <Confirm
          title={`Deactivate ${user.full_name}?`}
          confirmLabel="Yes, deactivate"
          danger
          busy={active.isPending}
          error={active.error}
          onClose={() => {
            active.reset();
            setAsking(null);
          }}
          onConfirm={() => active.mutate(false)}
        >
          <p>They are signed out and cannot sign in until reactivated.</p>
        </Confirm>
      )}
      {asking === "password" && <ResetPassword user={user} onClose={() => setAsking(null)} />}
    </li>
  );
}

const EMPTY = {
  full_name: "",
  email: "",
  role: "sales" as Role,
  password: "",
  takes_visits: true,
};

function AddMember() {
  const client = useQueryClient();
  const [values, setValues] = useState(EMPTY);
  const [problem, setProblem] = useState("");
  const add = useMutation({
    mutationFn: () => api("/users", { method: "POST", json: values }),
    onSuccess: async () => {
      setValues(EMPTY);
      await client.invalidateQueries({ queryKey: ["users"] });
    },
  });
  const set = (change: Partial<typeof EMPTY>) => {
    add.reset();
    setProblem("");
    setValues((old) => ({ ...old, ...change }));
  };
  return (
    <form
      noValidate
      autoComplete="off"
      className="mt-3 grid gap-3 border-t border-stone-200 pt-3 sm:grid-cols-2"
      onSubmit={(event) => {
        event.preventDefault();
        if (!values.full_name.trim()) return setProblem("Enter their name.");
        if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(values.email.trim())) {
          return setProblem("Enter a valid email address.");
        }
        if (values.password.length < PASSWORD_MIN) return setProblem(PASSWORD_HINT);
        add.mutate();
      }}
    >
      <h3 className="font-semibold sm:col-span-2">Add a person</h3>
      <Field label="Name">
        {(props) => (
          <input {...props} maxLength={200} value={values.full_name} onChange={(e) => set({ full_name: e.target.value })} />
        )}
      </Field>
      <Field label="Email">
        {(props) => (
          <input {...props} type="email" maxLength={254} autoComplete="off" value={values.email} onChange={(e) => set({ email: e.target.value })} />
        )}
      </Field>
      <Field label="Role">
        {(props) => (
          <select {...props} value={values.role} onChange={(e) => set({ role: e.target.value as Role })}>
            {Object.entries(ROLES).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        )}
      </Field>
      <Field label="Password" hint={PASSWORD_HINT}>
        {(props) => (
          <input {...props} type="password" maxLength={1024} autoComplete="new-password" value={values.password} onChange={(e) => set({ password: e.target.value })} />
        )}
      </Field>
      <div className="sm:col-span-2">
        <Check label="Takes visits" checked={values.takes_visits} onChange={(e) => set({ takes_visits: e.target.checked })} />
        <ErrorNote error={problem || add.error} />
        {add.isSuccess && (
          <p role="status" className="mb-2 text-green-900">
            Added. Give them the password privately.
          </p>
        )}
        <Button type="submit" disabled={add.isPending}>
          {add.isPending ? "Saving…" : "Add person"}
        </Button>
      </div>
    </form>
  );
}

export function Staff() {
  const users = useUsers();
  return (
    <Card title="Staff">
      {users.isLoading && <Loading what="Loading staff" />}
      <ErrorNote error={users.error} retry={() => void users.refetch()} />
      {users.data && (
        <ul aria-label="Staff" className="divide-y divide-stone-200">
          {users.data.map((user) => (
            <Member key={user.id} user={user} />
          ))}
        </ul>
      )}
      <AddMember />
    </Card>
  );
}
