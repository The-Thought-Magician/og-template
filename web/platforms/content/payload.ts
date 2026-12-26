import { origin, setting, type Settings } from "../platform";
import { ask, base, LIMIT, markdown, type Content } from ".";

export const PLATFORM = {
  name: "Payload",
  docs: "https://payloadcms.com/docs/rest-api/overview",
  tested: "fake",
} as const;

export const sites = (settings: Settings) => ({ img: [origin(setting(settings, "PUBLIC_PAYLOAD_URL"))] });

type Entry = { slug: string; title: string; publishedAt?: string; content?: string };

const post = ({ slug, title, publishedAt }: Entry) => ({ slug, title, date: publishedAt });

/** The collection has the fields slug, title, publishedAt and content, a text field in Markdown. */
export function connect(settings: Settings): Content {
  const collection = encodeURIComponent(settings.PAYLOAD_COLLECTION || "posts");
  const api = `${base(setting(settings, "PUBLIC_PAYLOAD_URL"))}/api/${collection}`;
  const headers: Record<string, string> = settings.PAYLOAD_API_KEY ? { Authorization: `users API-Key ${settings.PAYLOAD_API_KEY}` } : {};
  const docs = async (query: string) => ((await ask(`${api}?${query}`, { headers })) as { docs: Entry[] }).docs;
  return {
    list: async () => (await docs(`sort=-publishedAt&limit=${LIMIT}`)).map(post),
    async read(slug) {
      const [found] = await docs(`where[slug][equals]=${encodeURIComponent(slug)}&limit=1`);
      return found ? { ...post(found), html: markdown(found.content) } : null;
    },
  };
}
