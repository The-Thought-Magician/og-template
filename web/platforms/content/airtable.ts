import { setting, type Settings } from "../platform";
import { ask, bearer, LIMIT, markdown, type Content } from ".";

export const PLATFORM = {
  name: "Airtable",
  docs: "https://airtable.com/developers/web/api/list-records",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://*.airtableusercontent.com"] });

type Entry = { id: string; fields: { Title?: string; Date?: string; Body?: string } };

const post = ({ id, fields }: Entry) => ({ slug: id, title: fields.Title ?? id, date: fields.Date });

/** A table with the columns Title, Date and Body, in Markdown. The record id is the slug. */
export function connect(settings: Settings): Content {
  const base = encodeURIComponent(setting(settings, "AIRTABLE_BASE_ID"));
  const table = encodeURIComponent(settings.AIRTABLE_TABLE || "Posts");
  const records = `https://api.airtable.com/v0/${base}/${table}`;
  const headers = bearer(setting(settings, "AIRTABLE_TOKEN"));
  const get = async (query: string) => ((await ask(`${records}?${query}`, { headers })) as { records: Entry[] }).records;
  return {
    list: async () => (await get(`maxRecords=${LIMIT}`)).map(post),
    async read(slug) {
      // The formula is built from the slug, so only an id of the documented shape gets into it.
      if (!/^rec[A-Za-z0-9]+$/.test(slug)) return null;
      const [found] = await get(`filterByFormula=${encodeURIComponent(`RECORD_ID()='${slug}'`)}&maxRecords=1`);
      return found ? { ...post(found), html: markdown(found.fields.Body) } : null;
    },
  };
}
