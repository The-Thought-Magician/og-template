import { addElement, addScript } from "../platform";
import type { Forms } from ".";

export const PLATFORM = {
  name: "Typeform",
  docs: "https://www.typeform.com/developers/embed/vanilla/",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://embed.typeform.com"],
  style: ["https://embed.typeform.com"],
  frame: ["https://form.typeform.com"],
});

export function connect(): Forms {
  return {
    show: (id) => ({
      render(element) {
        addElement(element, "div", { "data-tf-widget": id, style: "height:100%" });
        addScript("https://embed.typeform.com/next/embed.js", {}, undefined, element);
      },
    }),
  };
}
