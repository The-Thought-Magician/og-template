/** The blog's posts, from the content system named by CONTENT_PROVIDER. Server only. */
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import sanitize from "sanitize-html";
import type { Content } from "@/platforms/content";
import { load, type Settings } from "@/platforms/platform";

// Anything else could change the query or the path that a platform builds from it.
const SLUG = /^[\p{L}\p{N}_-]{1,200}$/u;

/** HTML that a content system sent, made safe to show: no scripts, handlers, frames or odd links. */
export function clean(html: string) {
  return sanitize(html, {
    allowedTags: [...sanitize.defaults.allowedTags, "img"],
    allowedAttributes: { a: ["href", "title"], img: ["src", "alt", "title", "width", "height"], code: ["class"] },
    allowedSchemes: ["http", "https", "mailto"],
    allowedSchemesByTag: { img: ["http", "https"] },
  });
}

async function markdownFiles() {
  const folder = path.join(process.cwd(), "content", "blog");
  const names = (await readdir(folder)).filter((name) => name.endsWith(".md"));
  return Object.fromEntries(await Promise.all(names.map(async (name) => [name.slice(0, -3), await readFile(path.join(folder, name), "utf8")])));
}

type Platform = { connect(settings: Settings, files: typeof markdownFiles): Content };

/** Null when no content system is chosen. */
export async function blog(): Promise<Content | null> {
  const api = process.env.API_URL ?? "http://127.0.0.1:8000";
  const response = await fetch(`${api}/api/config`, { cache: "no-store", signal: AbortSignal.timeout(2000) });
  if (!response.ok) throw new Error(`The API answered ${response.status}.`);
  const config = (await response.json()) as { platforms: Record<string, string>; settings: Settings };
  if (!config.platforms.content) return null;
  const platform = (await load("content", config.platforms.content)) as unknown as Platform;
  // Keys that are not for browsers are in this server's environment, never in the API's PUBLIC_ settings.
  const found = platform.connect({ ...(process.env as Settings), ...config.settings }, markdownFiles);
  return {
    list: async () => (await found.list()).filter((post) => SLUG.test(post.slug)),
    async read(slug) {
      const article = SLUG.test(slug) ? await found.read(slug) : null;
      return article && { ...article, html: clean(article.html) };
    },
  };
}
