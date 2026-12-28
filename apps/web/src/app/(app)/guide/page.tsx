"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { notFound } from "next/navigation";
import { TalkToAgent } from "@/components/talk-dialog";
import { buttonVariants } from "@/components/ui/button";
import { Card, PageHeader } from "@/components/ui/card";
import { ErrorNote, Loading } from "@/components/ui/states";
import { api, ApiError } from "@/lib/api";
import { pollPending, usePaged } from "@/lib/queries";
import { useMe } from "@/lib/session";
import type { CallItem, DemoGuide, OrgSettings } from "@/lib/types";

const CALLS_OFF = "Phone calls are switched off on this system.";

function Step({
  number,
  title,
  action,
  children,
}: {
  number: number;
  title: string;
  action?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <li className="flex flex-col items-start gap-3 rounded-lg bg-sheet p-[1.125rem] shadow-card md:flex-row md:items-center md:gap-[1.125rem] md:p-[1.375rem]">
      <div className="flex min-w-0 flex-1 gap-3.5">
        <span
          aria-hidden
          className="grid size-9 shrink-0 place-items-center rounded-full bg-coral-soft font-display font-bold"
        >
          {number}
        </span>
        <div className="min-w-0 flex-1">
          <h2 className="section-title">{title}</h2>
          <div className="mt-1 flex flex-col gap-1 text-stone-700">{children}</div>
        </div>
      </div>
      {/* On phones the button lines up under the text; from md, at the right. */}
      {action && (
        <div className="flex shrink-0 pl-[3.125rem] md:w-52 md:justify-end md:pl-0">{action}</div>
      )}
    </li>
  );
}

/** The browser call, or in words why it cannot be started here. */
function useTalk() {
  const { isAdmin } = useMe();
  // The same query as TalkToAgent, which shows its button only when this allows it.
  const settings = useQuery({
    queryKey: ["org-settings"],
    queryFn: () => api<OrgSettings>("/org-settings"),
    enabled: isAdmin,
  });
  if (!isAdmin) return { why: "Sign in with the admin login to talk to it from the browser." };
  if (settings.data?.browser_calls) return { button: <TalkToAgent /> };
  if (settings.data) return { why: "Talking from the browser is switched off on this system." };
  if (settings.error) {
    return { why: <ErrorNote error={settings.error} retry={() => void settings.refetch()} /> };
  }
  return { why: <Loading what="Checking the browser call" /> };
}

function Steps({ guide }: { guide: DemoGuide }) {
  const { ai_calls } = useMe();
  const talk = useTalk();
  const calls = usePaged<CallItem>(["calls", "all"], "/calls", {}, pollPending);
  // Newest first: the first finished call that is not a sample is the reviewer's latest.
  const real = calls.items.find((call) => !call.sample && call.status !== "in_progress");
  const callId = real?.id ?? guide.call_id;
  // Never the guide's lead: it is a sample, and its number cannot be rung.
  const leadId = real?.lead_id;
  const looking = calls.isLoading;

  return (
    <ol className="flex flex-col gap-3 md:gap-4">
      <Step number={1} title="Talk to the agent" action={talk.button}>
        <p>Opens a call in your browser. You need a microphone.</p>
        {/* The price is kept on one line. */}
        <p>Ask for a 2 BHK in Noida under ₹90&nbsp;lakh. Interrupt it. Book a visit.</p>
        {talk.why && (typeof talk.why === "string" ? <p className="font-semibold">{talk.why}</p> : talk.why)}
      </Step>
      <Step
        number={2}
        title="See what it wrote down"
        action={
          !looking &&
          callId && (
            <Link href={`/calls/${callId}`} className={buttonVariants()}>
              Open the call
            </Link>
          )
        }
      >
        <p>The words of the call, a summary, and what to do next.</p>
        {looking ? (
          <Loading what="Looking for your calls" />
        ) : (
          <p className="font-semibold">
            {real
              ? "This opens your newest call."
              : callId
                ? "You have not finished a call yet, so this opens a sample call."
                : "There is no call to show yet. Do step 1 first."}
          </p>
        )}
        <ErrorNote error={calls.error} retry={() => void calls.refetch()} />
      </Step>
      <Step
        number={3}
        title="Get a call on your phone"
        action={
          ai_calls &&
          guide.enquiry_key && (
            <a
              href={`/enquire/${encodeURIComponent(guide.enquiry_key)}`}
              target="_blank"
              rel="noopener"
              className={buttonVariants()}
            >
              Open the form
              <span className="sr-only"> (opens in a new tab)</span>
            </a>
          )
        }
      >
        {!ai_calls ? (
          <p className="font-semibold">{CALLS_OFF}</p>
        ) : (
          <>
            <p>Send the public enquiry form with your own number. It opens in a new tab.</p>
            <p className="font-semibold">It rings only phones the host has added to the test list.</p>
            {!guide.enquiry_key && <p>There is no enquiry form to open yet.</p>}
          </>
        )}
      </Step>
      <Step
        number={4}
        title="Ask it to call back"
        action={
          ai_calls &&
          leadId && (
            <Link href={`/leads/${leadId}`} className={buttonVariants()}>
              Open the lead
            </Link>
          )
        }
      >
        {!ai_calls ? (
          <p className="font-semibold">{CALLS_OFF}</p>
        ) : (
          <>
            <p>On the lead&apos;s page, add a follow-up for the AI agent.</p>
            {looking ? (
              <Loading what="Looking for your lead" />
            ) : (
              !leadId && (
                <p className="font-semibold">
                  First do step 1 (with your phone number) or step 3. The sample people have numbers
                  that cannot be rung.
                </p>
              )
            )}
          </>
        )}
      </Step>
      <Step
        number={5}
        title="Look at the team's side"
        action={
          <Link href="/" className={buttonVariants()}>
            Open the dashboard
          </Link>
        }
      >
        <p>See the dashboard, then open Visits and Properties from the menu.</p>
      </Step>
    </ol>
  );
}

export default function GuidePage() {
  const { demo } = useMe();
  const guide = useQuery({
    queryKey: ["demo-guide"],
    queryFn: () => api<DemoGuide>("/demo-guide"),
    enabled: demo,
  });
  if (!demo || (guide.error instanceof ApiError && guide.error.status === 404)) notFound();

  return (
    <div className="mx-auto flex max-w-3xl flex-col">
      <PageHeader title="Demo guide">
        <p className="text-base">
          An AI agent answers property enquiries, writes down what the caller wants and books site
          visits for your team.
        </p>
      </PageHeader>
      {guide.isLoading && <Loading what="Loading the guide" />}
      <ErrorNote error={guide.error} retry={() => void guide.refetch()} />
      {guide.data && (
        <div className="flex flex-col gap-4 md:gap-[1.375rem]">
          <Steps guide={guide.data} />
          <Card title="What is real here">
            <p>
              The homes, sample leads and sample calls are made up. Calls you make yourself are real,
              recorded, and seen by everyone with a login to this company.
            </p>
          </Card>
        </div>
      )}
    </div>
  );
}
