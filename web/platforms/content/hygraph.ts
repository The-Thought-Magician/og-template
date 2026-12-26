import { setting, type Settings } from "../platform";
import { graphql, LIMIT, markdown, type Content } from ".";

export const PLATFORM = {
  name: "Hygraph",
  docs: "https://hygraph.com/docs/api-reference/content-api/queries",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://*.graphassets.com"] });

type Entry = { slug: string; title: string; date?: string; body?: string };

/** A model "Post" with slug, title, date and body, a text field in Markdown. */
export function connect(settings: Settings): Content {
  const endpoint = setting(settings, "HYGRAPH_ENDPOINT");
  const query = async (text: string, variables?: object) =>
    ((await graphql(endpoint, settings.HYGRAPH_TOKEN, text, variables)) as { data: { posts?: Entry[]; post?: Entry | null } }).data;
  return {
    list: async () => (await query(`{ posts(first: ${LIMIT}, orderBy: createdAt_DESC, stage: PUBLISHED) { slug title date } }`)).posts!,
    async read(slug) {
      const { post } = await query(`query Post($slug: String!) { post(where: { slug: $slug }, stage: PUBLISHED) { slug title date body } }`, { slug });
      return post ? { slug, title: post.title, date: post.date, html: markdown(post.body) } : null;
    },
  };
}
