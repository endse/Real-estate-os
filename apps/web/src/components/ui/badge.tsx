import { cn } from "@/lib/utils";

const tones = {
  neutral: "bg-stone-100 text-stone-800",
  accent: "bg-coral-soft text-ink",
  good: "bg-green-100 text-green-900",
  warn: "bg-amber-100 text-amber-950",
  // Overdue, danger and do-not-contact only.
  bad: "bg-danger text-white",
  hot: "bg-[#ffe1d6] text-[#8a2500]",
  warm: "bg-[#fff0c2] text-[#6b4700]",
  cold: "bg-[#dfeafd] text-[#1d4380]",
};

export type Tone = keyof typeof tones;

export function Badge({ tone = "neutral", children }: { tone?: Tone; children: React.ReactNode }) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-0.5 text-[0.8125rem] font-semibold",
        tones[tone],
      )}
    >
      {children}
    </span>
  );
}
