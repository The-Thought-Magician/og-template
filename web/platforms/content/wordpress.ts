import { origin, setting, type Settings } from "../platform";
import { ask, base, LIMIT, type Content } from ".";

export const PLATFORM = {
  name: "WordPress",
  docs: "https://developer.wordpress.org/rest-api/reference/posts/",
  tested: "fake",
} as const;

export const sites = (settings: Settings) => ({ img: [origin(setting(settings, "PUBLIC_WORDPRESS_URL"))] });

type Entry = { slug: string; date: string; title: { rendered: string }; content?: { rendered: string } };

// Titles arrive as HTML text, such as "Tom&#8217;s".
const plain = (html: string) => html.replace(/&#(\d+);/g, (_, code) => String.fromCodePoint(Number(code))).replaceAll("&amp;", "&");

const post = ({ slug, date, title }: Entry) => ({ slug, date, title: plain(title.rendered) });

export function connect(settings: Settings): Content {
  const posts = `${base(setting(settings, "PUBLIC_WORDPRESS_URL"))}/wp-json/wp/v2/posts`;
  return {
    list: async () => ((await ask(`${posts}?per_page=${LIMIT}&_fields=slug,date,title`)) as Entry[]).map(post),
    async read(slug) {
      const [found] = (await ask(`${posts}?slug=${encodeURIComponent(slug)}&_fields=slug,date,title,content`)) as Entry[];
      return found ? { ...post(found), html: found.content!.rendered } : null;
    },
  };
}
