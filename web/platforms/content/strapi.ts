import { origin, setting, type Settings } from "../platform";
import { ask, base, bearer, LIMIT, markdown, type Content } from ".";

export const PLATFORM = {
  name: "Strapi",
  docs: "https://docs.strapi.io/cms/api/rest",
  tested: "fake",
} as const;

export const sites = (settings: Settings) => ({ img: [origin(setting(settings, "PUBLIC_STRAPI_URL"))] });

type Entry = { slug: string; title: string; publishedAt?: string; content?: string };

const post = ({ slug, title, publishedAt }: Entry) => ({ slug, title, date: publishedAt });

/** The collection has the fields slug, title and content, in Markdown. */
export function connect(settings: Settings): Content {
  const collection = encodeURIComponent(settings.STRAPI_COLLECTION || "posts");
  const api = `${base(setting(settings, "PUBLIC_STRAPI_URL"))}/api/${collection}`;
  const headers = bearer(settings.STRAPI_API_TOKEN);
  const entries = async (query: string) => ((await ask(`${api}?${query}`, { headers })) as { data: Entry[] }).data;
  return {
    list: async () => (await entries(`sort=publishedAt:desc&pagination[pageSize]=${LIMIT}`)).map(post),
    async read(slug) {
      const [found] = await entries(`filters[slug][$eq]=${encodeURIComponent(slug)}`);
      return found ? { ...post(found), html: markdown(found.content) } : null;
    },
  };
}
