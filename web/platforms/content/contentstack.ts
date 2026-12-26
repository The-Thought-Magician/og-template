import { setting, type Settings } from "../platform";
import { ask, LIMIT, markdown, type Content } from ".";

export const PLATFORM = {
  name: "Contentstack",
  docs: "https://www.contentstack.com/docs/developers/apis/content-delivery-api",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://images.contentstack.io"] });

type Entry = { uid: string; title: string; date?: string; body?: string };

const post = ({ uid, title, date }: Entry) => ({ slug: uid, title, date });

/** A content type with title, date and body, in Markdown. The entry's uid is the slug. */
export function connect(settings: Settings): Content {
  const type = encodeURIComponent(settings.CONTENTSTACK_CONTENT_TYPE || "blog_post");
  const environment = encodeURIComponent(setting(settings, "CONTENTSTACK_ENVIRONMENT"));
  // Europe and Australia have their own addresses.
  const host = settings.CONTENTSTACK_API_URL || "https://cdn.contentstack.io";
  const entries = `${host}/v3/content_types/${type}/entries`;
  const headers = { api_key: setting(settings, "CONTENTSTACK_API_KEY"), access_token: setting(settings, "CONTENTSTACK_DELIVERY_TOKEN") };
  return {
    list: async () => ((await ask(`${entries}?environment=${environment}&limit=${LIMIT}`, { headers })) as { entries: Entry[] }).entries.map(post),
    async read(slug) {
      const found = (await ask(`${entries}/${encodeURIComponent(slug)}?environment=${environment}`, { headers })) as { entry: Entry } | null;
      return found ? { ...post(found.entry), html: markdown(found.entry.body) } : null;
    },
  };
}
