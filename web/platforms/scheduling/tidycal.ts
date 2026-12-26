import { addElement, addScript } from "../platform";
import type { Scheduling } from ".";

export const PLATFORM = {
  name: "TidyCal",
  docs: "https://help.tidycal.com/article/141-embeding-tidycal-on-your-site",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://asset-tidycal.b-cdn.net"],
  frame: ["https://tidycal.com"],
});

export function connect(): Scheduling {
  return {
    show: (id) => ({
      render(element) {
        addElement(element, "div", { class: "tidycal-embed", "data-path": id });
        addScript("https://asset-tidycal.b-cdn.net/js/embed.js", {}, undefined, element);
      },
    }),
  };
}
