import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

export const buttonVariants = cva(
  "inline-flex min-h-10 max-md:min-h-11 items-center justify-center gap-2 rounded-full border border-transparent px-4 py-1.5 text-[0.9375rem] font-semibold disabled:cursor-not-allowed disabled:opacity-60",
  {
    variants: {
      variant: {
        // The one main action of a view.
        primary: "bg-coral text-ink enabled:hover:bg-coral-hover [a&]:hover:bg-coral-hover",
        outline: "bg-coral-soft text-ink hover:bg-[#ffd6d0]",
        selected: "bg-ink text-sheet",
        danger: "border-danger bg-sheet text-danger hover:bg-red-50",
        link: "min-h-0 max-md:min-h-0 rounded-none border-0 p-0 text-left font-medium text-accent underline underline-offset-2",
      },
    },
    defaultVariants: { variant: "outline" },
  },
);

export function Button({
  className,
  variant,
  type = "button",
  ...props
}: React.ComponentProps<"button"> & VariantProps<typeof buttonVariants>) {
  return <button type={type} className={cn(buttonVariants({ variant }), className)} {...props} />;
}
