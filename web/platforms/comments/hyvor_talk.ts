import { addElement, loadScript, setting, type Settings } from "../platform";
import type { Comments } from ".";

export const PLATFORM = {
  name: "Hyvor Talk",
  docs: "https://talk.hyvor.com/docs/install/html",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://talk.hyvor.com"],
  frame: ["https://talk.hyvor.com"],
  connect: ["https://talk.hyvor.com"],
});

export function connect(settings: Settings): Comments {
  const website = setting(settings, "PUBLIC_HYVOR_TALK_WEBSITE_ID");
  return {
    show: (id) => ({
      async render(element) {
        addElement(element, "hyvor-talk-comments", { "website-id": website, "page-id": id });
        // The script registers the element, once for the page.
        await loadScript("https://talk.hyvor.com/embed/embed.js", { type: "module" });
      },
    }),
  };
}
