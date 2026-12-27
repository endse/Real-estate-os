"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useRef, useState } from "react";
import { InterestBadge } from "@/components/calls";
import { Button } from "@/components/ui/button";
import { Card, PageHeader } from "@/components/ui/card";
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
  onJump,
}: {
  callId: string;
  summary: Summary | null | undefined;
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
    <Card title="Summary" action={<InterestBadge summary={summary} />}>
      <div className="mb-4 rounded-md border border-blue-200 bg-accent-soft p-3">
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
          Written by AI from the call, {dateTime(summary.updated_at, zone)}. Check the words before
          you rely on them.
        </p>
      )}
    </Card>
  );
}

function CallView({ call }: { call: CallDetail }) {
  const { zone } = useMe();
  const audio = useRef<HTMLAudioElement>(null);
  const turns = useRef<(HTMLLIElement | null)[]>([]);
  const [playing, setPlaying] = useState(false);
  const [startAt, setStartAt] = useState<number | null>(null);
  const [audioFailed, setAudioFailed] = useState(false);
  const [marked, setMarked] = useState<number | null>(null);
  const customer = call.customer_name ?? "Caller";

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
      <PageHeader title={`Call with ${call.customer_name ?? "name not known"}`}>
        <p className="flex flex-wrap gap-x-3">
          <span>{dateTime(call.started_at, zone)}</span>
          <span>{words(call.direction)}</span>
          <span>{duration(call.started_at, call.ended_at)}</span>
          {call.status !== "completed" && <span>{words(call.status)}</span>}
          {call.customer_phone && (
            <a href={`tel:${call.customer_phone}`} className="link">
              {call.customer_phone}
            </a>
          )}
          {call.lead_id && (
            <Link href={`/leads/${call.lead_id}`} className="link">
              Open lead
            </Link>
          )}
        </p>
      </PageHeader>
      {call.metrics?.errors?.includes(UNHEARD) && (
        <p role="note" className="mb-4 rounded-md border border-amber-400 bg-amber-50 p-3 text-amber-950">
          <strong>Some caller words may be wrong.</strong> The transcript has words attributed to
          the caller when no sound was received. Confirm important details with the customer.
        </p>
      )}
      <div className="flex flex-col gap-4">
        <SummaryCard callId={call.id} summary={call.summary} onJump={jump} />
        <Card title="Recording">
          {!call.has_recording ? (
            <Empty>This call has no recording.</Empty>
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
            <div className="flex flex-wrap items-center gap-3">
              <Button variant="primary" onClick={() => setPlaying(true)}>
                Play recording
              </Button>
              <span className="text-stone-600">
                {startAt !== null ? `Starts at ${clock(startAt)}. ` : ""}Opening a recording is
                logged.
              </span>
            </div>
          )}
          {audioFailed && <ErrorNote error="The recording could not be played." />}
        </Card>
        <Card title="Transcript">
          {!call.transcript.length && <Empty>No words were recorded for this call.</Empty>}
          <ol className="flex flex-col gap-1">
            {call.transcript.map((turn, index) => (
              <li
                key={index}
                id={`turn-${index}`}
                ref={(node) => {
                  turns.current[index] = node;
                }}
                tabIndex={-1}
                aria-current={marked === index ? "true" : undefined}
                className={cn(
                  "grid grid-cols-[3.5rem_minmax(0,1fr)] gap-x-2 rounded-md border border-transparent px-2 py-1.5",
                  turn.speaker === "agent" && "bg-stone-50",
                  marked === index && "border-amber-500 bg-amber-100",
                )}
              >
                {turn.start_ms === null ? (
                  <span aria-hidden />
                ) : call.has_recording ? (
                  <button
                    type="button"
                    className="self-start py-0.5 text-left text-accent underline tabular-nums"
                    aria-label={`Play from ${clock(turn.start_ms)}`}
                    onClick={() => seek(turn.start_ms!)}
                  >
                    {clock(turn.start_ms)}
                  </button>
                ) : (
                  <span className="py-0.5 tabular-nums text-stone-600">{clock(turn.start_ms)}</span>
                )}
                <div
                  className={cn(call.has_recording && turn.start_ms !== null && "cursor-pointer")}
                  // The time button does the same for keyboard users.
                  onClick={() => turn.start_ms !== null && call.has_recording && seek(turn.start_ms)}
                >
                  <p className="text-xs font-semibold text-stone-600">
                    {turn.speaker === "agent" ? "AI agent" : customer}
                  </p>
                  <p className="break-words text-base leading-relaxed">{turn.text}</p>
                </div>
              </li>
            ))}
          </ol>
        </Card>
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
