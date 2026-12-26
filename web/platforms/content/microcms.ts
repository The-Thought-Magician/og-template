import { setting, type Settings } from "../platform";
import { ask, LIMIT, type Content } from ".";

export const PLATFORM = {
  name: "microCMS",
  docs: "https://document.microcms.io/content-api/get-list-contents",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://images.microcms-assets.io"] });

type Entry = { id: string; title: string; publishedAt?: string; body?: string };

const post = ({ id, title, publishedAt }: Entry) => ({ slug: id, title, date: publishedAt });

/** An API of the list kind with title and body, a rich editor field. The content id is the slug. */
export function connect(settings: Settings): Content {
  const service = setting(settings, "MICROCMS_SERVICE_DOMAIN").replace(/[^a-z0-9-]/gi, "");
  const endpoint = encodeURIComponent(settings.MICROCMS_ENDPOINT || "blog");
  const api = `https://${service}.microcms.io/api/v1/${endpoint}`;
  const headers = { "X-MICROCMS-API-KEY": setting(settings, "MICROCMS_API_KEY") };
  return {
    list: async () => ((await ask(`${api}?limit=${LIMIT}`, { headers })) as { contents: Entry[] }).contents.map(post),
    async read(slug) {
      const found = (await ask(`${api}/${encodeURIComponent(slug)}`, { headers })) as Entry | null;
      return found ? { ...post(found), html: found.body ?? "" } : null;
    },
  };
}
