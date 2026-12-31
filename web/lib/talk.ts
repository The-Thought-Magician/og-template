/** The longest recording Talk makes, in seconds. The server also refuses a larger file. */
export const LIMIT_SECONDS = 120;

/** The parts of a text box that Talk reads. */
export type Box = { value: string; selectionStart: number | null; selectionEnd: number | null };

/** The text with `start` to `end` replaced by `words`, and the cursor just after them. */
export function splice(value: string, start: number, end: number, words: string) {
  return { value: value.slice(0, start) + words + value.slice(end), cursor: start + words.length };
}

/** Where the cursor is in a box, or the end of its text when the box does not say. */
export function cursorOf(box: Box) {
  const start = box.selectionStart ?? box.value.length;
  return { start, end: box.selectionEnd ?? start };
}

/** A count of seconds as m:ss. */
export const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

/** How loud a stretch of sound is, from 0 to 1: the root mean square of its samples around silence (128). */
export function loudness(samples: Uint8Array) {
  let sum = 0;
  for (const sample of samples) sum += ((sample - 128) / 128) ** 2;
  return Math.min(1, Math.sqrt(sum / samples.length) * 4);
}

/** A recording's type without its codecs, which the server does not take. */
export const bareType = (type: string) => type.split(";")[0];
