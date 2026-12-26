import { addElement, loadScript } from "../platform";
import type { Forms } from ".";

export const PLATFORM = {
  name: "Tally",
  docs: "https://developers.tally.so/widgets/embeds.md",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://tally.so"],
  frame: ["https://tally.so"],
});

export function connect(): Forms {
  return {
    show: (id, title) => ({
      async render(element) {
        addElement(element, "iframe", {
          "data-tally-src": `https://tally.so/embed/${encodeURIComponent(id)}?dynamicHeight=1`,
          width: "100%",
          height: "500",
          title,
          sandbox: "allow-scripts allow-same-origin allow-forms allow-popups",
          referrerpolicy: "strict-origin-when-cross-origin",
        });
        await loadScript("https://tally.so/widgets/embed.js");
        (window as unknown as { Tally: { loadEmbeds(): void } }).Tally.loadEmbeds();
      },
    }),
  };
}
