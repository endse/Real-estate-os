import { useId } from "react";
import { cn } from "@/lib/utils";

/** The one compact bar that holds a list's search and filters. */
export const TOOLBAR = "rounded-lg bg-sheet p-3 shadow-card md:p-4";

export function Card({
  title,
  action,
  id: anchor,
  className,
  children,
}: {
  title: string;
  /** For links that jump to this card. */
  id?: string;
  action?: React.ReactNode;
  className?: string;
  children: React.ReactNode;
}) {
  const id = useId();
  return (
    <section
      id={anchor}
      aria-labelledby={id}
      className={cn(
        "flex min-w-0 flex-col rounded-lg bg-sheet p-[1.125rem] shadow-card md:p-[1.375rem]",
        className,
      )}
    >
      <div className="flex min-h-9 flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <h2 id={id} className="section-title">
          {title}
        </h2>
        {action}
      </div>
      <div className="min-w-0 flex-1 pt-2">{children}</div>
    </section>
  );
}

export function PageHeader({
  title,
  children,
  action,
}: {
  title: string;
  children?: React.ReactNode;
  action?: React.ReactNode;
}) {
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0">
        <h1 className="page-title [overflow-wrap:anywhere]">{title}</h1>
        {children && <div className="mt-1 text-stone-600">{children}</div>}
      </div>
      {action}
    </header>
  );
}
