import { markdown, type Content } from ".";

export const PLATFORM = {
  name: "Our own Markdown files",
  docs: "docs/browser-platforms.md",
  tested: "live",
} as const;

export const sites = () => ({});

/** A file starts with "title:" and "date:" lines between two "---" lines. The file's name is the slug. */
function parse(slug: string, source: string) {
  const [, head = "", body = source] = /^---\r?\n([\s\S]*?)\r?\n---\r?\n([\s\S]*)$/.exec(source) ?? [];
  const field = (name: string) => new RegExp(`^${name}: *(.+?) *$`, "m").exec(head)?.[1];
  return { slug, title: field("title") ?? slug, date: field("date"), body };
}

export function connect(_: unknown, files: () => Promise<Record<string, string>>): Content {
  const posts = async () => Object.entries(await files()).map(([slug, source]) => parse(slug, source));
  return {
    list: async () => (await posts()).map(({ slug, title, date }) => ({ slug, title, date })).sort((a, b) => (b.date ?? "").localeCompare(a.date ?? "")),
    async read(slug) {
      const found = (await posts()).find((post) => post.slug === slug);
      return found ? { slug, title: found.title, date: found.date, html: markdown(found.body) } : null;
    },
  };
}
