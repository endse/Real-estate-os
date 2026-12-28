"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useRef, useState } from "react";
import { InterestBadge, SampleBadge, TestBadge } from "@/components/calls";
import { hasLongWord, Initials } from "@/components/initials";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Empty, ErrorNote, Loading } from "@/components/ui/states";
import { api } from "@/lib/api";
import { clock, dateTime, duration, FIELD_LABELS, fieldValue, words } from "@/lib/format";
import { POLL_MS, pollPending } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { CallDetail, Evidence, Requirements, Summary } from "@/lib/types";
import { cn } from "@/lib/utils";

const UNHEARD = "caller words without any sound";

function Quote({ item, onJump }: { item: Evidence; onJump: (turn: number) => void }) {
  return (
    <Button variant="link" className="block break-words text-sm font-normal" onClick={() => onJump(item.turn)}>
      “{item.quote}”<span className="sr-only">, show in transcript</span>
    </Button>
  );
}

function SummaryCard({
  callId,
  summary,
  sample,
  onJump,
}: {
  callId: string;
  summary: Summary | null | undefined;
  sample?: boolean;
  onJump: (turn: number) => void;
}) {
  const { zone } = useMe();
  const client = useQueryClient();
  const retry = useMutation({
    mutationFn: () => api(`/calls/${callId}/summary/retry`, { method: "POST" }),
    onSuccess: () => client.invalidateQueries(),
  });

  if (!summary || summary.status === "skipped") {
    return (
      <Card title="Summary">
        <Empty>There is no summary for this call. Read the transcript below.</Empty>
      </Card>
    );
  }
  if (summary.status === "pending") {
    return (
      <Card title="Summary">
        <Loading what="The summary is being written. It will appear here" />
      </Card>
    );
  }
  if (summary.status === "failed") {
    return (
      <Card title="Summary">
        <p className="mb-2">The summary could not be written.</p>
        <ErrorNote error={retry.error} />
        <Button disabled={retry.isPending} onClick={() => retry.mutate()}>
          {retry.isPending ? "Saving…" : "Retry"}
        </Button>
      </Card>
    );
  }
  return (
    <Card title="Summary">
      <div className="mb-4 rounded-md bg-coral-soft p-4">
        <h3 className="text-xs font-semibold text-stone-700">Next step</h3>
        <p className="break-words text-base font-medium">
          {summary.next_step || "No next step was noted."}
        </p>
      </div>
      <p className="mb-4 whitespace-pre-line break-words">{summary.text}</p>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="min-w-0">
          <h3 className="mb-1 font-semibold">What they want</h3>
          {!summary.requirements?.length && <Empty>Nothing noted.</Empty>}
          <ul className="flex flex-col gap-2">
            {summary.requirements?.map((item, index) => (
              <li key={index}>
                <span className="font-medium">
                  {FIELD_LABELS[item.field as keyof Requirements] ?? words(item.field)}:{" "}
                  {fieldValue(item.field, item.value)}
                </span>
                <Quote item={item} onJump={onJump} />
              </li>
            ))}
          </ul>
        </div>
        <div className="min-w-0">
          <h3 className="mb-1 font-semibold">Objections</h3>
          {!summary.objections?.length && <Empty>None noted.</Empty>}
          <ul className="flex flex-col gap-2">
            {summary.objections?.map((item, index) => (
              <li key={index}>
                <span className="break-words font-medium">{item.text}</span>
                <Quote item={item} onJump={onJump} />
              </li>
            ))}
          </ul>
        </div>
      </div>
      {summary.updated_at && (
        <p className="mt-3 text-xs text-stone-600">
          {sample
            ? "Sample summary, written for this demo."
            : `Written by AI from the call, ${dateTime(summary.updated_at, zone)}. Check the words before you rely on them.`}
        </p>
      )}
    </Card>
  );
}

function Header({ call }: { call: CallDetail }) {
  const { zone } = useMe();
  const name = call.customer_name ?? "name not known";
  return (
    <header className="day-ground mb-4 flex flex-wrap items-center gap-x-5 gap-y-3 rounded-[1.625rem] p-4 md:mb-[1.375rem] md:p-6 xl:rounded-[1.875rem]">
      <Initials name={call.customer_name} leadId={call.lead_id} size={72} className="border-4 border-sheet max-md:hidden" />
      <Initials name={call.customer_name} leadId={call.lead_id} size={52} className="border-[3px] border-sheet md:hidden" />
      <div className="min-w-0 flex-1 basis-52">
        <h1
          className={cn(
            "page-title [overflow-wrap:anywhere]",
            hasLongWord(name) && "!text-[1.25rem] md:!text-[1.5rem]",
          )}
        >
          Call with {name}
        </h1>
        <p className="mt-1 text-[1.0625rem] font-semibold">
          {dateTime(call.started_at, zone)} · {words(call.direction)} ·{" "}
          {duration(call.started_at, call.ended_at)}
        </p>
        <p className="mt-1.5 flex flex-wrap items-center gap-2">
          <InterestBadge summary={call.summary} />
          <TestBadge call={call} />
          <SampleBadge call={call} />
          {call.status !== "completed" && (
            <Badge tone={call.status === "failed" ? "warn" : "neutral"}>{words(call.status)}</Badge>
          )}
          {call.customer_phone && (
            <a href={`tel:${call.customer_phone}`} className="link font-semibold tabular-nums">
              {call.customer_phone}
            </a>
          )}
        </p>
      </div>
      {call.lead_id && (
        <Link
          href={`/leads/${call.lead_id}`}
          className={cn(buttonVariants(), "bg-sheet hover:bg-blush max-md:w-full")}
        >
          Open lead
        </Link>
      )}
    </header>
  );
}

/** How the call ran, for whoever looks into a fault. Folded, at the end. */
function Technical({ call }: { call: CallDetail }) {
  const shown = (value: unknown): string => {
    if (Array.isArray(value)) return value.length ? value.map(shown).join(", ") : "None";
    if (value !== null && typeof value === "object") return JSON.stringify(value);
    return String(value ?? "None");
  };
  const rows: [string, unknown][] = [
    ["Status", words(call.status)],
    ["Ended because", call.end_reason && words(call.end_reason)],
    ["Telephony", call.telephony_provider],
    ["Voice provider", call.voice_provider],
    ["Voice model", call.voice_model],
    ...Object.entries(call.metrics ?? {}).map(
      ([key, value]): [string, unknown] => [words(key), shown(value)],
    ),
  ];
  return (
    <details className="rounded-lg bg-sheet p-[1.125rem] shadow-card md:px-[1.375rem]">
      <summary className="section-title cursor-pointer max-md:py-1.5">Technical details</summary>
      <dl className="mt-3 grid grid-cols-[minmax(0,10rem)_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-[0.8125rem]">
        {rows.map(
          ([label, value]) =>
            Boolean(value) && (
              <div key={label} className="contents">
                <dt className="text-sub [overflow-wrap:anywhere]">{label}</dt>
                <dd className="[overflow-wrap:anywhere]">{shown(value)}</dd>
              </div>
            ),
        )}
      </dl>
    </details>
  );
}

function CallView({ call }: { call: CallDetail }) {
  const audio = useRef<HTMLAudioElement>(null);
  const turns = useRef<(HTMLLIElement | null)[]>([]);
  const [playing, setPlaying] = useState(false);
  const [startAt, setStartAt] = useState<number | null>(null);
  const [audioFailed, setAudioFailed] = useState(false);
  const [marked, setMarked] = useState<number | null>(null);
  const customer = call.customer_name ?? "Caller";
  const recorded = call.has_recording && !call.sample;

  function jump(turn: number) {
    setMarked(turn);
    const row = turns.current[turn];
    row?.scrollIntoView({ block: "center" });
    row?.focus({ preventScroll: true });
  }

  function seek(ms: number) {
    // Before play is pressed only the position is kept: fetching the audio is audited.
    setStartAt(ms);
    const player = audio.current;
    if (player && player.readyState > 0) {
      player.currentTime = ms / 1000;
      void player.play().catch(() => undefined);
    }
  }

  return (
    <>
      <Header call={call} />
      {call.end_reason === "lost" && (
        <p role="note" className="mb-4 rounded-md border border-amber-400 bg-amber-50 p-3 text-amber-950">
          The connection to the server was lost during this call.
        </p>
      )}
      {call.metrics?.errors?.includes(UNHEARD) && (
        <p role="note" className="mb-4 rounded-md border border-amber-400 bg-amber-50 p-3 text-amber-950">
          <strong>Some caller words may be wrong.</strong> The transcript has words attributed to
          the caller when no sound was received. Confirm important details with the customer.
        </p>
      )}
      <div className="flex flex-col gap-4 md:gap-[1.375rem] lg:grid lg:grid-cols-[minmax(0,1fr)_22rem] lg:items-start">
        <div className="min-w-0 lg:col-start-1">
          <SummaryCard callId={call.id} summary={call.summary} sample={call.sample} onJump={jump} />
        </div>
        {/* Within reach all the way down: a bar above the tabs on phones, else it stays in view. */}
        <section
          aria-label="Recording"
          data-actionbar={recorded || undefined}
          className={cn(
            "min-w-0 rounded-lg bg-sheet p-[1.125rem] shadow-card md:sticky md:top-2 md:z-10 lg:top-4 lg:col-start-2 lg:row-span-3 lg:row-start-1",
            recorded &&
              "max-md:fixed max-md:inset-x-0 max-md:bottom-(--tabbar) max-md:z-10 max-md:flex max-md:h-(--actionbar) max-md:items-center max-md:rounded-none max-md:border-b max-md:border-stone-200 max-md:px-4 max-md:py-0",
          )}
        >
          <h2 className={cn("section-title mb-2", recorded && "max-md:sr-only")}>
            Recording
          </h2>
          {!recorded ? (
            <Empty>
              {call.sample
                ? "Sample conversation, written for this demo. There is no recording."
                : "This call has no recording."}
            </Empty>
          ) : audioFailed ? (
            <ErrorNote error="The recording could not be played." />
          ) : playing ? (
            <audio
              ref={audio}
              controls
              autoPlay
              className="w-full"
              aria-label="Call recording"
              src={`/api/calls/${call.id}/recording`}
              onLoadedMetadata={(e) => {
                if (startAt !== null) e.currentTarget.currentTime = startAt / 1000;
              }}
              onError={() => {
                setAudioFailed(true);
                // An expired session shows up here only as a failed player; this sends to login.
                void api("/auth/me").catch(() => undefined);
              }}
            />
          ) : (
            <div className="flex min-w-0 flex-1 items-center gap-3 md:flex-col md:items-stretch md:gap-2">
              <Button variant="primary" className="shrink-0" onClick={() => setPlaying(true)}>
                Play recording
              </Button>
              <p className="min-w-0 text-[0.8125rem] leading-tight text-sub">
                {startAt !== null ? `Starts at ${clock(startAt)}. ` : ""}Opening a recording is
                logged.
              </p>
            </div>
          )}
          {recorded && call.transcript.length > 0 && (
            <p className="mt-3 text-[0.8125rem] text-sub max-md:hidden">
              Choose a time in the transcript to play from there.
            </p>
          )}
        </section>
        <Card title="Transcript" className="lg:col-start-1">
          {!call.transcript.length && <Empty>No words were recorded for this call.</Empty>}
          <ol className="flex flex-col gap-2.5">
            {call.transcript.map((turn, index) => {
              const agent = turn.speaker === "agent";
              return (
                <li
                  key={index}
                  id={`turn-${index}`}
                  ref={(node) => {
                    turns.current[index] = node;
                  }}
                  tabIndex={-1}
                  aria-current={marked === index ? "true" : undefined}
                  className={cn(
                    "w-fit min-w-0 max-w-[88%] rounded-md border-2 border-transparent px-3.5 py-2 md:max-w-[75%]",
                    agent ? "self-end rounded-tr-xs bg-coral-soft" : "self-start rounded-tl-xs bg-stone-100",
                    marked === index && "border-amber-600 bg-amber-100",
                  )}
                >
                  <p
                    className={cn(
                      "flex flex-wrap items-baseline gap-x-2.5 text-[0.8125rem]",
                      agent && "justify-end",
                    )}
                  >
                    <span className="font-bold [overflow-wrap:anywhere]">
                      {agent ? "AI agent" : customer}
                    </span>
                    {turn.start_ms !== null &&
                      (recorded ? (
                        <button
                          type="button"
                          className="py-0.5 text-accent underline tabular-nums max-md:-my-2.5 max-md:min-h-11 max-md:min-w-11"
                          aria-label={`Play from ${clock(turn.start_ms)}`}
                          onClick={() => seek(turn.start_ms!)}
                        >
                          {clock(turn.start_ms)}
                        </button>
                      ) : (
                        <span className="tabular-nums text-sub">{clock(turn.start_ms)}</span>
                      ))}
                  </p>
                  <p
                    className={cn(
                      "text-base leading-relaxed [overflow-wrap:anywhere]",
                      recorded && turn.start_ms !== null && "cursor-pointer",
                    )}
                    // The time button does the same for keyboard users.
                    onClick={() => turn.start_ms !== null && recorded && seek(turn.start_ms)}
                  >
                    {turn.text}
                  </p>
                </li>
              );
            })}
          </ol>
        </Card>
        <div className="min-w-0 lg:col-start-1">
          <Technical call={call} />
        </div>
      </div>
    </>
  );
}

export default function CallPage() {
  const { id } = useParams<{ id: string }>();
  const call = useQuery({
    queryKey: ["call", id],
    queryFn: () => api<CallDetail>(`/calls/${id}`),
    refetchInterval: (q) => (q.state.data && pollPending([q.state.data]) ? POLL_MS : false),
  });
  if (call.isLoading) return <Loading what="Loading call" />;
  return (
    <>
      <ErrorNote error={call.error} retry={() => void call.refetch()} />
      {call.data && <CallView key={call.data.id} call={call.data} />}
    </>
  );
}
