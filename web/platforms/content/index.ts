/** Posts from a content system. These files run on the web server only, so they may get its secret keys. */
import { marked } from "marked";

export type Post = { slug: string; title: string; date?: string };
/** `html` is as the content system sent it. lib/content.ts sanitises it before it is shown. */
export type Article = Post & { html: string };

export type Content = {
  list(): Promise<Post[]>;
  read(slug: string): Promise<Article | null>;
};

export const LIMIT = 50;

export const markdown = (text = "") => marked.parse(text, { async: false });

/** Null when the content system has no such thing. */
export async function ask(url: string, init: RequestInit = {}) {
  const response = await fetch(url, { cache: "no-store", signal: AbortSignal.timeout(5000), ...init });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`${new URL(url).host} answered ${response.status}.`);
  return response.json();
}

export const bearer = (token?: string): Record<string, string> => (token ? { Authorization: `Bearer ${token}` } : {});

/** A content system's address from a setting, without a slash at the end. */
export const base = (address: string) => address.replace(/\/$/, "");

export function graphql(url: string, token: string | undefined, query: string, variables: object = {}) {
  return ask(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json", ...bearer(token) },
    body: JSON.stringify({ query, variables }),
  });
}
