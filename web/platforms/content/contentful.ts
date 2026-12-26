import { setting, type Settings } from "../platform";
import { ask, bearer, LIMIT, markdown, type Content } from ".";

export const PLATFORM = {
  name: "Contentful",
  docs: "https://www.contentful.com/developers/docs/references/content-delivery-api/",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://images.ctfassets.net"] });

type Entry = { fields: { slug: string; title: string; date?: string; body?: string } };

const post = ({ fields: { slug, title, date } }: Entry) => ({ slug, title, date });

/** The content type has the fields slug, title, date and body, a long text in Markdown. */
export function connect(settings: Settings): Content {
  const space = encodeURIComponent(setting(settings, "CONTENTFUL_SPACE_ID"));
  const environment = encodeURIComponent(settings.CONTENTFUL_ENVIRONMENT || "master");
  const type = encodeURIComponent(settings.CONTENTFUL_CONTENT_TYPE || "post");
  const headers = bearer(setting(settings, "CONTENTFUL_DELIVERY_TOKEN"));
  const entries = async (query: string) =>
    ((await ask(`https://cdn.contentful.com/spaces/${space}/environments/${environment}/entries?content_type=${type}&${query}`, { headers })) as { items: Entry[] }).items;
  return {
    list: async () => (await entries(`limit=${LIMIT}`)).map(post),
    async read(slug) {
      const [found] = await entries(`fields.slug=${encodeURIComponent(slug)}&limit=1`);
      return found ? { ...post(found), html: markdown(found.fields.body) } : null;
    },
  };
}
