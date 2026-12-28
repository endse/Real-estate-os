import { useId } from "react";
import { cn } from "@/lib/utils";

const control =
  "w-full min-h-10 max-md:min-h-11 rounded-[0.75rem] border border-stone-400 bg-sheet px-3 py-1.5 text-base text-ink md:text-[0.9375rem]";

/** A label tied to its control. The hint is read out with it. */
export function Field({
  label,
  hint,
  className,
  children,
}: {
  label: string;
  hint?: string;
  className?: string;
  children: (props: { id: string; className: string; "aria-describedby"?: string }) => React.ReactNode;
}) {
  const id = useId();
  return (
    <div className={cn("flex min-w-0 flex-col gap-1", className)}>
      <label htmlFor={id} className="text-[0.8125rem] font-semibold text-stone-700">
        {label}
      </label>
      {children({ id, className: control, "aria-describedby": hint ? `${id}-hint` : undefined })}
      {hint && (
        <p id={`${id}-hint`} className="text-xs text-stone-600">
          {hint}
        </p>
      )}
    </div>
  );
}

export function Check({ label, ...props }: React.ComponentProps<"input"> & { label: string }) {
  return (
    <label className="flex min-h-9 items-center gap-2 max-md:min-h-11">
      <input type="checkbox" className="size-4 accent-accent" {...props} />
      {label}
    </label>
  );
}
