import { addElement, addScript } from "../platform";
import type { Video } from ".";

export const PLATFORM = {
  name: "Vidyard",
  docs: "https://knowledge.vidyard.com/hc/en-us/articles/360009879754",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://play.vidyard.com"],
  frame: ["https://play.vidyard.com"],
  img: ["https://play.vidyard.com"],
  connect: ["https://play.vidyard.com"],
});

export function connect(): Video {
  return {
    show: (id, title) => ({
      render(element) {
        const uuid = encodeURIComponent(id);
        addElement(element, "img", {
          class: "vidyard-player-embed",
          style: "width:100%",
          src: `https://play.vidyard.com/${uuid}.jpg`,
          alt: title,
          "data-uuid": id,
          "data-v": "4",
          "data-type": "inline",
        });
        // The script turns the images on the page into players, so each one needs its own run.
        addScript("https://play.vidyard.com/embed/v4.js", {}, undefined, element);
      },
    }),
  };
}
