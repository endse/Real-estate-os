/**
 * Lays out equal boxes along a line. Each would like its `offset` to sit on its true position;
 * they are pushed apart in the order given (ascending) and kept between `min` and `max`.
 * Returns their left edges. When they cannot all fit, `min` wins.
 */
export function place(
  positions: number[],
  { size, offset, gap, min, max }: Record<"size" | "offset" | "gap" | "min" | "max", number>,
): number[] {
  const lefts = positions.map((at) => at - offset);
  // From the right: nothing passes the far edge or overlaps the one after it.
  for (let n = lefts.length - 1; n >= 0; n -= 1) {
    const limit = n === lefts.length - 1 ? max - size : lefts[n + 1] - gap - size;
    lefts[n] = Math.min(lefts[n], limit);
  }
  // From the left: the same against the near edge and the one before.
  for (let n = 0; n < lefts.length; n += 1) {
    const limit = n === 0 ? min : lefts[n - 1] + size + gap;
    lefts[n] = Math.max(lefts[n], limit);
  }
  return lefts;
}
