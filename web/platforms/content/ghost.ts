import { origin, setting, type Settings } from "../platform";
import { ask, base, LIMIT, type Content } from ".";

export const PLATFORM = {
  name: "Ghost",
  docs: "https://docs.ghost.org/content-api",
  tested: "fake",
} as const;

export const sites = (settings: Settings) => ({ img: [origin(setting(settings, "PUBLIC_GHOST_URL"))] });

type Entry = { slug: string; title: string; published_at: string; html?: string };

const post = ({ slug, title, published_at }: Entry) => ({ slug, title, date: published_at });

export function connect(settings: Settings): Content {
  const api = `${base(setting(settings, "PUBLIC_GHOST_URL"))}/ghost/api/content/posts`;
  const key = encodeURIComponent(setting(settings, "GHOST_CONTENT_KEY"));
  const get = (path: string) => ask(`${api}${path}`, { headers: { "Accept-Version": "v6.0" } });
  return {
    list: async () => ((await get(`/?key=${key}&limit=${LIMIT}&fields=slug,title,published_at`)) as { posts: Entry[] }).posts.map(post),
    async read(slug) {
      const found = (await get(`/slug/${encodeURIComponent(slug)}/?key=${key}`)) as { posts: Entry[] } | null;
      return found ? { ...post(found.posts[0]), html: found.posts[0].html ?? "" } : null;
    },
  };
}
