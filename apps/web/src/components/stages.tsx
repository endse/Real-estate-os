import Link from "next/link";
import { statusLabel } from "@/lib/format";
import { LEAD_STATUSES, type LeadStatus } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "./ui/badge";
import { Card } from "./ui/card";

export const OUTSIDE: LeadStatus[] = ["lost", "do_not_contact"];
export const STAGES = LEAD_STATUSES.filter((status) => !OUTSIDE.includes(status));
const COLOURS = ["#ff9d8c", "#f27a74", "#dc5a68", "#b93f61", "#8f2b57", "#5f1c47"];

/** The stage's colour beside its name. Lost and do-not-contact are not stages. */
export function StageDot({ status }: { status: LeadStatus }) {
  const colour = COLOURS[STAGES.indexOf(status)];
  return (
    <span
      aria-hidden="true"
      className={cn(
        "size-2.5 shrink-0 rounded-full ring-1 ring-sheet",
        !colour && (status === "lost" ? "bg-stone-400" : "bg-danger"),
      )}
      style={colour ? { background: colour } : undefined}
    />
  );
}

export function StageBadge({ status }: { status: LeadStatus }) {
  if (status === "do_not_contact") return <Badge tone="bad">{statusLabel(status)}</Badge>;
  return (
    <Badge>
      <StageDot status={status} />
      {statusLabel(status)}
    </Badge>
  );
}

const href = (status: LeadStatus) => `/leads?status=${status}`;

/** One stretch of the band: as thick as its count, flowing into the next one's thickness. */
function segment(h: number, next: number): string {
  const c = 66;
  return (
    `M0 ${c - h / 2}H66C88 ${c - h / 2} 84 ${c - next / 2} 106 ${c - next / 2}` +
    `V${c + next / 2}C84 ${c + next / 2} 88 ${c + h / 2} 66 ${c + h / 2}H0Z`
  );
}

/** Lead stages in working order: a flowing band from md, bars on phones. */
export function Stages({ counts }: { counts: Partial<Record<LeadStatus, number>> }) {
  const values = STAGES.map((status) => counts[status] ?? 0);
  const max = Math.max(1, ...values);
  // Zero is still a thin line.
  const height = (value: number) => Math.max(2, (value / max) * 120);
  return (
    <Card title="Where your leads are">
      <ol aria-label="Lead stages" className="mt-3 grid gap-1 md:grid-cols-6 md:gap-0">
        {STAGES.map((status, n) => (
          <li key={status} className="min-w-0">
            <Link
              href={href(status)}
              className="flex min-h-9 items-center gap-3 rounded-sm hover:bg-blush md:h-full md:flex-col md:items-stretch md:gap-0 md:pb-1"
            >
              <svg
                aria-hidden="true"
                viewBox="0 0 108 132"
                preserveAspectRatio="none"
                className="draw-in hidden h-[8.25rem] w-full md:block"
              >
                <path
                  data-testid="band"
                  d={segment(height(values[n]), height(values[Math.min(n + 1, values.length - 1)]))}
                  fill={COLOURS[n]}
                />
              </svg>
              <span className="w-28 shrink-0 md:order-2 md:w-auto md:px-1 md:text-[0.8125rem] md:leading-tight md:text-sub">
                {statusLabel(status)}
              </span>{" "}
              <span aria-hidden="true" className="min-w-0 flex-1 md:hidden">
                <span
                  className="draw-in block h-5 rounded-r-lg"
                  style={{
                    width: values[n] ? `${(values[n] / max) * 100}%` : 2,
                    background: COLOURS[n],
                  }}
                />
              </span>
              <span className="min-w-6 text-right font-bold tabular-nums md:order-1 md:px-1 md:text-left md:font-display md:text-[1.625rem]">
                {values[n]}
              </span>
            </Link>
          </li>
        ))}
      </ol>
      <ul aria-label="Other leads" className="mt-2 flex flex-wrap gap-x-6">
        {OUTSIDE.map((status) => (
          <li key={status}>
            <Link href={href(status)} className="link inline-block py-1">
              {statusLabel(status)}: <span className="tabular-nums">{counts[status] ?? 0}</span>
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  );
}
