import { addElement, loadScript, setting, type Settings } from "../platform";
import type { Comments } from ".";

export const PLATFORM = {
  name: "CommentBox.io",
  docs: "https://www.commentbox.io/docs",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://unpkg.com"],
  frame: ["https://commentbox.io"],
});

export function connect(settings: Settings): Comments {
  const project = setting(settings, "PUBLIC_COMMENTBOX_PROJECT_ID");
  return {
    show: () => ({
      async render(element) {
        addElement(element, "div", { class: "commentbox" });
        await loadScript("https://unpkg.com/commentbox.io/dist/commentBox.min.js");
        (window as unknown as { commentBox(project: string): void }).commentBox(project);
      },
    }),
  };
}
