"use client";

import { useState } from "react";
import { dayLabel, shortDate, shortDay } from "@/lib/format";
import type { Counts, Dashboard } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Card } from "./ui/card";

const SERIES = [
  ["calls", "Calls"],
  ["new_leads", "New leads"],
  ["visits_booked", "Visits booked"],
] as const;

const WIDTH = 700;
const HEIGHT = 150;

/**
 * A curve through the values. Each piece leaves and arrives level, so between two days it never
 * passes above the higher or below the lower of them.
 */
function curve(values: number[], max: number) {
  const x = (n: number) => ((n + 0.5) / values.length) * WIDTH;
  const y = (value: number) => HEIGHT - 2 - (value / max) * (HEIGHT - 32);
  let line = `M${x(0)} ${y(values[0])}`;
  for (let n = 1; n < values.length; n += 1) {
    const middle = (x(n - 1) + x(n)) / 2;
    line += `C${middle} ${y(values[n - 1])} ${middle} ${y(values[n])} ${x(n)} ${y(values[n])}`;
  }
  const area = `${line}L${x(values.length - 1)} ${HEIGHT}L${x(0)} ${HEIGHT}Z`;
  return { line, area, x, y };
}

function Curve({ days, series }: { days: NonNullable<Dashboard["daily"]>; series: keyof Counts }) {
  const [active, setActive] = useState<number | null>(null);
  const values = days.map((day) => day[series]);
  const peak = Math.max(...values);
  const { line, area, x, y } = curve(values, peak || 1);
  const last = values.length - 1;
  const marked = new Set([last, ...(peak > 0 ? [values.lastIndexOf(peak)] : [])]);
  if (active !== null) marked.add(active);
  const left = (n: number) => `${(x(n) / WIDTH) * 100}%`;
  const label = SERIES.find(([key]) => key === series)![1].toLowerCase();

  return (
    <div className="mt-2">
      <div className="relative h-40" onMouseLeave={() => setActive(null)}>
        <svg
          data-testid="curve"
          aria-hidden="true"
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          preserveAspectRatio="none"
          className="draw-in absolute inset-0 size-full overflow-visible"
        >
          <defs>
            <linearGradient id="trend-fill" x2="0" y2="1">
              <stop stopColor="#ff7d68" stopOpacity="0.55" />
              <stop offset="1" stopColor="#ff7d68" stopOpacity="0.03" />
            </linearGradient>
          </defs>
          <path d={`M${x(0)} ${HEIGHT}H${x(last)}`} stroke="#f0dcd8" vectorEffect="non-scaling-stroke" />
          <path d={area} fill="url(#trend-fill)" />
          <path
            d={line}
            fill="none"
            stroke="#e8475f"
            strokeWidth="3"
            strokeLinecap="round"
            vectorEffect="non-scaling-stroke"
          />
        </svg>
        {[...marked].map((n) => (
          <span
            key={n}
            aria-hidden="true"
            className="pointer-events-none absolute w-0"
            style={{ left: left(n), top: `${(y(values[n]) / HEIGHT) * 100}%` }}
          >
            <span className="absolute size-3.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-[3px] border-sheet bg-rose" />
            <span
              data-testid="curve-value"
              className="absolute bottom-2 -translate-x-1/2 font-bold tabular-nums"
            >
              {values[n]}
            </span>
          </span>
        ))}
        <div className="absolute inset-0 grid grid-cols-7">
          {days.map((day, n) => (
            <button
              key={day.date}
              type="button"
              aria-label={`${dayLabel(day.date)}: ${values[n]} ${label}`}
              className="cursor-pointer rounded-sm"
              onMouseEnter={() => setActive(n)}
              onFocus={() => setActive(n)}
              onBlur={() => setActive(null)}
              onClick={() => setActive(n)}
            />
          ))}
        </div>
      </div>
      <div aria-hidden="true" className="mt-1.5 grid grid-cols-7 text-center text-[0.8125rem] text-sub">
        {days.map((day, n) => (
          <span key={day.date} className={cn(n === last && "font-bold")}>
            {n === last ? "Today" : shortDay(day.date)}
          </span>
        ))}
      </div>
    </div>
  );
}

/** The last 7 days: three numbers, and the chosen one drawn day by day. */
export function Trend({ data }: { data: Dashboard }) {
  const [series, setSeries] = useState<keyof Counts>("calls");
  const days = data.daily;
  return (
    <Card title="This week">
      <ul className="grid grid-cols-3 gap-2">
        {SERIES.map(([key, label]) => {
          const content = (
            <>
              <span className="text-[0.8125rem] font-semibold leading-tight">{label}</span>{" "}
              <span className="figure mt-auto">{data.last_7_days[key]}</span>{" "}
              <span className="text-[0.8125rem] text-sub">{data.today[key]} today</span>
            </>
          );
          const tile = "flex h-full w-full min-w-0 flex-col items-start gap-1 rounded-md p-2.5 text-left";
          return (
            <li key={key} className="min-w-0">
              {days?.length ? (
                <button
                  type="button"
                  aria-pressed={series === key}
                  onClick={() => setSeries(key)}
                  className={cn(
                    tile,
                    "border-2",
                    series === key ? "border-rose bg-blush" : "border-transparent hover:bg-blush",
                  )}
                >
                  {content}
                </button>
              ) : (
                <div className={cn(tile, "bg-blush")}>{content}</div>
              )}
            </li>
          );
        })}
      </ul>
      {days?.length ? (
        <>
          <Curve days={days} series={series} />
          <div className="sr-only">
            {/* A fixed layout keeps the hidden cells inside the page, not only unseen. */}
            <table className="w-px table-fixed">
              <caption>Each of the last 7 days</caption>
              <thead>
                <tr>
                  <th scope="col">Day</th>
                  {SERIES.map(([key, label]) => (
                    <th key={key} scope="col">
                      {label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {days.map((day) => (
                  <tr key={day.date}>
                    <th scope="row">{`${shortDay(day.date)} ${shortDate(day.date)}`}</th>
                    {SERIES.map(([key]) => (
                      <td key={key}>{day[key]}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
    </Card>
  );
}
