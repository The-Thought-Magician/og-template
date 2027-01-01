/** A pie shows at most this many slices: the largest ones, and one "Others" slice for the rest. */
export const PIE_SLICES = 12;

export type Slice = { label: string; value: number };

/** The slices of a pie, largest first. Past PIE_SLICES the smallest are added up into "Others", and `others` counts them. */
export function pieSlices(items: Slice[]): { slices: Slice[]; others: number } {
  const sorted = [...items].sort((a, b) => b.value - a.value);
  if (sorted.length <= PIE_SLICES) return { slices: sorted, others: 0 };
  const rest = sorted.slice(PIE_SLICES - 1);
  const total = rest.reduce((sum, item) => sum + item.value, 0);
  return { slices: [...sorted.slice(0, PIE_SLICES - 1), { label: "Others", value: total }], others: rest.length };
}

/** The path of a slice from `start` to `end`, in radians clockwise from the top. */
export function slicePath(cx: number, cy: number, radius: number, start: number, end: number): string {
  const point = (angle: number) => `${cx + radius * Math.sin(angle)} ${cy - radius * Math.cos(angle)}`;
  const wide = end - start > Math.PI ? 1 : 0;
  return `M ${cx} ${cy} L ${point(start)} A ${radius} ${radius} 0 ${wide} 1 ${point(end)} Z`;
}

/**
 * Five evenly spaced values from `low` up to `high`. When the two are the same, the top is one more than the bottom.
 * Whole numbers get whole steps, so that a count is never shown twice on the scale (0.25 rounds to 0, 0.5 to 1).
 */
export function ticksOf(low: number, high: number): number[] {
  const top = high > low ? high : low + 1;
  const step = Number.isInteger(low) && Number.isInteger(top) ? Math.ceil((top - low) / 4) : (top - low) / 4;
  return [0, 1, 2, 3, 4].map((index) => low + step * index);
}
