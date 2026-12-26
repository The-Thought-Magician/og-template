/** Analytics. A platform file has PLATFORM, sites and `connect(settings): Analytics`. */

export type Values = Record<string, string | number | boolean>;

export type Analytics = {
  /** `url` has no query and no fragment. */
  pageView(url: string): void;
  event(name: string, values?: Values): void;
  /** The next call counts as a new visitor. */
  forget(): void;
  /** Consent was taken back: stop and remove what was stored. */
  stop(): void;
};
