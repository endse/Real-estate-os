import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

export const buttonVariants = cva(
  "inline-flex min-h-9 items-center justify-center gap-2 rounded-md border px-3 py-1.5 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-60",
  {
    variants: {
      variant: {
        primary: "border-accent bg-accent text-white hover:bg-accent-hover",
        outline: "border-stone-400 bg-white text-stone-900 hover:bg-stone-100",
        danger: "border-red-700 bg-white text-red-800 hover:bg-red-50",
        link: "min-h-0 border-0 p-0 text-left text-accent underline underline-offset-2",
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
