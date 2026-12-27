"use client";

import { useEffect, useId, useRef } from "react";
import { Button } from "./button";
import { ErrorNote } from "./states";

/** The browser's own modal dialog: it traps focus, closes on Escape and returns focus. */
export function Dialog({
  title,
  onClose,
  children,
}: {
  title: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-labelledby={id}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      className="m-auto max-h-[90dvh] w-[min(34rem,calc(100vw-1.5rem))] overflow-y-auto rounded-lg border border-stone-300 bg-white p-4 text-stone-900"
    >
      <div className="mb-3 flex items-start justify-between gap-3">
        <h2 id={id} className="text-base font-semibold">
          {title}
        </h2>
        <Button onClick={onClose}>Close</Button>
      </div>
      {children}
    </dialog>
  );
}

export function Confirm({
  title,
  confirmLabel,
  busy,
  error,
  danger,
  onConfirm,
  onClose,
  children,
}: {
  title: string;
  confirmLabel: string;
  busy: boolean;
  error: unknown;
  danger?: boolean;
  onConfirm: () => void;
  onClose: () => void;
  children: React.ReactNode;
}) {
  return (
    <Dialog title={title} onClose={onClose}>
      <div className="mb-3">{children}</div>
      <ErrorNote error={error} />
      <Button variant={danger ? "danger" : "primary"} disabled={busy} onClick={onConfirm}>
        {busy ? "Saving…" : confirmLabel}
      </Button>
    </Dialog>
  );
}
