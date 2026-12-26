/** Feature flags. A platform file has PLATFORM, sites and `connect(settings): Flags`. */

export type Flags = {
  /** Undefined when the platform has no such flag. */
  value(flag: string, visitor: string, fallback: boolean | string | number): Promise<unknown>;
  /** Consent was taken back: remove what was stored. */
  stop(): void;
};

export async function ask(url: string, init: RequestInit) {
  const response = await fetch(url, { ...init, credentials: "omit" });
  if (!response.ok) throw new Error(`${new URL(url).host} answered ${response.status}.`);
  return response.json();
}
