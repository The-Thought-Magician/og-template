import { setting, type Settings } from "../platform";
import { ask, LIMIT, markdown, type Content } from ".";

export const PLATFORM = {
  name: "Storyblok",
  docs: "https://www.storyblok.com/docs/api/content-delivery/v2/stories/retrieve-multiple-stories",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://a.storyblok.com"] });

type Story = { slug: string; first_published_at?: string; content: { title?: string; body?: string } };

/** Stories in the folder "blog", with the fields title and body, in Markdown. */
export function connect(settings: Settings): Content {
  const token = encodeURIComponent(setting(settings, "STORYBLOK_TOKEN"));
  const folder = encodeURIComponent(settings.STORYBLOK_FOLDER || "blog");
  const stories = async (query: string) =>
    ((await ask(`https://api.storyblok.com/v2/cdn/stories?token=${token}&version=published&${query}`)) as { stories: Story[] }).stories;
  const post = ({ slug, first_published_at, content }: Story) => ({ slug, title: content.title ?? slug, date: first_published_at });
  return {
    list: async () => (await stories(`starts_with=${folder}/&per_page=${LIMIT}`)).map(post),
    async read(slug) {
      const [found] = await stories(`by_slugs=${folder}/${encodeURIComponent(slug)}`);
      return found ? { ...post(found), html: markdown(found.content.body) } : null;
    },
  };
}
