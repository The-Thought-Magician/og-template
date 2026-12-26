import { setting, type Settings } from "../platform";
import { ask, bearer, LIMIT, markdown, type Content } from ".";

export const PLATFORM = {
  name: "Sanity",
  docs: "https://www.sanity.io/docs/http-api/query",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://cdn.sanity.io"] });

type Entry = { slug: string; title: string; date?: string; body?: string };

const FIELDS = `"slug": slug.current, title, "date": publishedAt`;

/** Documents of the type "post" with slug, title, publishedAt and body, a text field in Markdown. */
export function connect(settings: Settings): Content {
  const project = setting(settings, "SANITY_PROJECT_ID").replace(/[^a-z0-9]/gi, "");
  const dataset = encodeURIComponent(settings.SANITY_DATASET || "production");
  const api = `https://${project}.apicdn.sanity.io/v2025-02-19/data/query/${dataset}`;
  const headers = bearer(settings.SANITY_TOKEN);
  async function query(groq: string, values: Record<string, string> = {}) {
    // GROQ parameters are JSON, so a value can never become part of the query.
    const search = new URLSearchParams({ query: groq, ...Object.fromEntries(Object.entries(values).map(([k, v]) => [`$${k}`, JSON.stringify(v)])) });
    return ((await ask(`${api}?${search}`, { headers })) as { result: unknown }).result;
  }
  return {
    list: async () => (await query(`*[_type == "post"] | order(publishedAt desc)[0...${LIMIT}]{${FIELDS}}`)) as Entry[],
    async read(slug) {
      const found = (await query(`*[_type == "post" && slug.current == $slug][0]{${FIELDS}, body}`, { slug })) as Entry | null;
      return found ? { slug, title: found.title, date: found.date, html: markdown(found.body) } : null;
    },
  };
}
