import { cn } from "@/lib/utils";

const COLOURS = [
  ["#ffb199", "#4a1408"],
  ["#f7a8c4", "#4a0f2c"],
  ["#d9b8f2", "#3a1458"],
  ["#ffd08a", "#4a2c00"],
  ["#c9c3f5", "#231a5c"],
  ["#ffdca0", "#4a2c00"],
] as const;

const graphemes = new Intl.Segmenter("en", { granularity: "grapheme" });
const first = (word: string) => graphemes.segment(word)[Symbol.iterator]().next().value?.segment ?? "";

export function initialsOf(name: string | null | undefined): string {
  const words = name?.trim().split(/\s+/).filter(Boolean) ?? [];
  if (!words.length) return "?";
  // One Devanagari cluster is already as wide as two Latin letters.
  if (/^\p{Script=Devanagari}/u.test(words[0])) return first(words[0]);
  return words
    .slice(0, 2)
    .map((word) => first(word).toUpperCase())
    .join("");
}

/** A single word too long for a narrow space is set smaller before it is broken. */
export const hasLongWord = (name: string, length = 14) =>
  name.split(/\s+/).some((word) => word.length > length);

/** A person's initials on a colour that stays the same for their lead. */
export function Initials({
  name,
  leadId,
  size = 40,
  className,
}: {
  name: string | null | undefined;
  leadId: string | null;
  size?: number;
  className?: string;
}) {
  const hash = [...(leadId ?? "")].reduce((sum, c) => (sum * 31 + c.charCodeAt(0)) >>> 0, 0);
  const [background, color] = COLOURS[hash % COLOURS.length];
  return (
    <span
      aria-hidden="true"
      className={cn("grid shrink-0 place-items-center rounded-full font-bold leading-none", className)}
      style={{ width: size, height: size, fontSize: size * 0.36, background, color }}
    >
      {initialsOf(name)}
    </span>
  );
}
