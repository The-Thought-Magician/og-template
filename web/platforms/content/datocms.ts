import { setting, type Settings } from "../platform";
import { graphql, LIMIT, markdown, type Content } from ".";

export const PLATFORM = {
  name: "DatoCMS",
  docs: "https://www.datocms.com/docs/content-delivery-api/your-first-request",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://www.datocms-assets.com"] });

type Entry = { slug: string; title: string; date?: string; body?: string };

/** A model "Post" with slug, title, date and body, a text field in Markdown. */
export function connect(settings: Settings): Content {
  const token = setting(settings, "DATOCMS_API_TOKEN");
  const query = async (text: string, variables?: object) =>
    ((await graphql("https://graphql.datocms.com/", token, text, variables)) as { data: { allPosts: Entry[] } }).data.allPosts;
  return {
    list: () => query(`{ allPosts(first: ${LIMIT}) { slug title date } }`),
    async read(slug) {
      const [found] = await query(`query Post($slug: String!) { allPosts(filter: { slug: { eq: $slug } }) { slug title date body } }`, { slug });
      return found ? { slug, title: found.title, date: found.date, html: markdown(found.body) } : null;
    },
  };
}
