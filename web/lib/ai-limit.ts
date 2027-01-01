export type Read<T> = { value: T } | { error: string };

const REQUESTS = /^(0|[1-9]\d{0,4}|100000)$/;
// Up to 1000 dollars, with up to nine decimals, as text: no float ever sees the amount.
const DOLLARS = /^(\d{1,3}(\.\d{1,9})?|1000(\.0{1,9})?)$/;

/** A whole number of requests a day from 0 to 100000. Empty means the default. */
export function readRequests(text: string): Read<number | null> {
  const typed = text.trim();
  if (typed === "") return { value: null };
  if (!REQUESTS.test(typed)) return { error: "Write a whole number from 0 to 100000, such as 20. Leave it empty for the default." };
  return { value: Number(typed) };
}

/** Dollars a day from 0 to 1000, as text. Empty means the default. */
export function readDollars(text: string): Read<string | null> {
  const typed = text.trim();
  if (typed === "") return { value: null };
  if (!DOLLARS.test(typed)) return { error: "Write dollars from 0 to 1000, such as 0.50 or 2. Leave it empty for the default." };
  return { value: typed };
}
