"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useId, useRef, useState } from "react";
import { initialsOf } from "./initials";
import { PasswordDialog } from "./password-dialog";
import { Button } from "./ui/button";

const ITEM =
  "flex min-h-10 max-md:min-h-11 items-center rounded-full px-4 font-semibold hover:bg-blush aria-[current=page]:bg-ink aria-[current=page]:text-sheet";

/**
 * The user's initials, opening their name, Sign out, the demo guide in a demo company and, on
 * phones, Settings for admins.
 */
export function AccountMenu({
  name,
  isAdmin,
  demo,
  busy,
  onSignOut,
}: {
  name: string;
  isAdmin: boolean;
  demo: boolean;
  busy: boolean;
  onSignOut: () => void;
}) {
  const path = usePathname();
  // Open only for the page it was opened on, so following a link closes it.
  const [openOn, setOpenOn] = useState<string | null>(null);
  const open = openOn === path;
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const id = useId();
  const [changing, setChanging] = useState(false);

  useEffect(() => {
    if (!open) return;
    const outside = (event: Event) => {
      if (!root.current?.contains(event.target as Node)) setOpenOn(null);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpenOn(null);
      button.current?.focus();
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);

  return (
    <div ref={root} className="relative shrink-0">
      <button
        ref={button}
        type="button"
        aria-label={`Account: ${name}`}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => setOpenOn(open ? null : path)}
        className="grid size-10 max-md:size-11 place-items-center rounded-full bg-ink text-sm font-bold text-sheet"
      >
        {initialsOf(name)}
      </button>
      {open && (
        <div
          id={id}
          className="absolute right-0 top-12 z-30 flex w-56 flex-col items-stretch gap-2 rounded-md bg-sheet p-4 shadow-[0_2px_8px_#3b12331f,0_16px_40px_#3b123333]"
        >
          <p className="font-semibold [overflow-wrap:anywhere]">{name}</p>
          {demo && (
            <Link href="/guide" aria-current={path === "/guide" ? "page" : undefined} className={ITEM}>
              Demo guide
            </Link>
          )}
          {isAdmin && (
            <Link
              href="/settings"
              aria-current={path.startsWith("/settings") ? "page" : undefined}
              className={`${ITEM} md:hidden`}
            >
              Settings
            </Link>
          )}
          <Button disabled={busy} onClick={onSignOut}>
            Sign out
          </Button>
          <Button
            onClick={() => {
              setOpenOn(null);
              setChanging(true);
            }}
          >
            Change password
          </Button>
        </div>
      )}
      {changing && (
        <PasswordDialog
          onClose={() => {
            setChanging(false);
            // The control that opened the dialog is gone with the menu.
            setTimeout(() => button.current?.focus());
          }}
        />
      )}
    </div>
  );
}
