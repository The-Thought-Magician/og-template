/** Chat widgets. A platform file has PLATFORM, sites and `connect(settings): Chat`, which starts it. */

export type Chat = {
  open(): void;
  close(): void;
  /** Consent was taken back: stop and remove what was stored. */
  stop(): void;
};
