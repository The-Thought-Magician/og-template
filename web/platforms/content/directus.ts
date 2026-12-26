import { origin, setting, type Settings } from "../platform";
import { ask, base, bearer, LIMIT, type Content } from ".";

export const PLATFORM = {
  name: "Directus",
  docs: "https://docs.directus.io/reference/items.html",
  tested: "fake",
} as const;

export const sites = (settings: Settings) => ({ img: [origin(setting(settings, "PUBLIC_DIRECTUS_URL"))] });

type Entry = { slug: string; title: string; date?: string; body?: string };

/** The collection has the fields slug, title, date and body, in HTML. */
export function connect(settings: Settings): Content {
  const collection = encodeURIComponent(settings.DIRECTUS_COLLECTION || "posts");
  const items = `${base(setting(settings, "PUBLIC_DIRECTUS_URL"))}/items/${collection}`;
  const headers = bearer(settings.DIRECTUS_TOKEN);
  const get = async (query: string) => ((await ask(`${items}?${query}`, { headers })) as { data: Entry[] }).data;
  return {
    list: () => get(`fields=slug,title,date&sort=-date&limit=${LIMIT}`),
    async read(slug) {
      const [found] = await get(`filter[slug][_eq]=${encodeURIComponent(slug)}&fields=slug,title,date,body&limit=1`);
      return found ? { slug: found.slug, title: found.title, date: found.date, html: found.body ?? "" } : null;
    },
  };
}
