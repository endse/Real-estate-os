"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { type BrowserCall, startPhone } from "@/lib/browser-phone";
import { refreshAfterCall } from "@/lib/refresh";
import { useMe } from "@/lib/session";
import type { OrgSettings } from "@/lib/types";
import { Elapsed } from "./elapsed";
import { Button, buttonVariants } from "./ui/button";
import { Dialog } from "./ui/dialog";
import { Field } from "./ui/field";
import { ErrorNote } from "./ui/states";

type Stage = "idle" | "microphone" | "connecting" | "live" | "ended";

const STATUS: Record<Stage, string> = {
  idle: "Your microphone is the caller. Headphones give the fairest test.",
  microphone: "Asking for the microphone…",
  connecting: "Connecting…",
  live: "In call",
  ended: "Call ended",
};

function Phone() {
  const client = useQueryClient();
  const [number, setNumber] = useState("");
  const [stage, setStage] = useState<Stage>("idle");
  const [since, setSince] = useState(0);
  const [error, setError] = useState("");
  const [callId, setCallId] = useState("");
  const phone = useRef<ReturnType<typeof startPhone> | null>(null);
  // Written directly: fifty levels a second should not render anything.
  const meter = useRef<HTMLMeterElement>(null);
  const busy = stage === "microphone" || stage === "connecting" || stage === "live";

  function finish(problem: string) {
    phone.current = null;
    setError(problem);
    setStage("ended");
    if (meter.current) meter.current.value = 0;
    refreshAfterCall(client);
  }

  function start() {
    phone.current?.hangUp();
    setError("");
    setCallId("");
    setStage("microphone");
    phone.current = startPhone({
      getToken: () =>
        api<BrowserCall>("/browser-calls", {
          method: "POST",
          json: number.trim() ? { phone: number.trim() } : {},
        }),
      onConnecting: () => setStage("connecting"),
      onLive: () => {
        setSince(Date.now());
        setStage("live");
      },
      onLevel: (level) => {
        if (meter.current) meter.current.value = level;
      },
      onCallId: setCallId,
      onEnd: finish,
    });
  }

  function hangUp() {
    phone.current?.hangUp();
    finish("");
  }

  // Closing the dialog, or leaving the page, hangs up.
  useEffect(() => {
    const leave = () => phone.current?.hangUp();
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      if (phone.current) {
        phone.current.hangUp();
        phone.current = null;
        refreshAfterCall(client);
      }
    };
  }, [client]);

  return (
    <div className="flex flex-col gap-3">
      <p role="status">
        {STATUS[stage]}
        {stage === "live" && (
          <>
            {" · "}
            <Elapsed since={since} />
          </>
        )}
      </p>
      {!busy && (
        <Field
          label="Phone number (optional)"
          hint="With a number, the call is that person's. Without one, it is a hidden number."
        >
          {(props) => (
            <input
              {...props}
              type="tel"
              maxLength={20}
              autoComplete="off"
              value={number}
              onChange={(e) => setNumber(e.target.value)}
            />
          )}
        </Field>
      )}
      <label className={busy ? "flex flex-col gap-1" : "hidden"}>
        <span className="text-[0.8125rem] font-semibold text-stone-700">Microphone level</span>
        <meter ref={meter} min={0} max={1} className="h-4 w-full" />
      </label>
      <ErrorNote error={error} />
      <div className="flex flex-wrap gap-2">
        {busy ? (
          <Button variant="danger" onClick={hangUp}>
            Hang up
          </Button>
        ) : (
          <Button variant="primary" onClick={start}>
            {stage === "ended" ? "Call again" : "Start call"}
          </Button>
        )}
        {stage === "ended" && callId && (
          <Link href={`/calls/${callId}`} className={buttonVariants()}>
            Open this call
          </Link>
        )}
      </div>
    </div>
  );
}

/** For admins, when the server takes calls from the browser. */
export function TalkToAgent() {
  const { isAdmin } = useMe();
  const [open, setOpen] = useState(false);
  const settings = useQuery({
    queryKey: ["org-settings"],
    queryFn: () => api<OrgSettings>("/org-settings"),
    enabled: isAdmin,
  });
  if (!isAdmin || !settings.data?.browser_calls) return null;
  return (
    <>
      <Button variant="primary" onClick={() => setOpen(true)}>
        Talk to the agent
      </Button>
      {open && (
        <Dialog title="Talk to the agent" onClose={() => setOpen(false)}>
          <Phone />
        </Dialog>
      )}
    </>
  );
}
