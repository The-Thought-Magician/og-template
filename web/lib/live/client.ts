/** A live change. Presence messages carry more fields: see lib/presence.ts. */
export type Change = { kind: string; id: string; [field: string]: string };
/** What the server says about one connection: see GET /api/realtime. */
export type Grant = { client: string; url: string; channel: string; [name: string]: string };
export type Retry = "now" | "later" | "never";
export type Handlers = {
  /** Listening has begun. Anything that changed before this may have been missed. */
  ready: () => void;
  change: (change: Change) => void;
  /** The connection ended by itself. */
  closed: (retry: Retry) => void;
};
/** The browser half of one platform: opens one connection and returns how to close it. */
export type Client = (grant: Grant, handlers: Handlers) => () => void;
