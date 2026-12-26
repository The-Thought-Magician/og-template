import { addElement, addScript, outside, setting, type Settings } from "../platform";
import type { Comments } from ".";

export const PLATFORM = {
  name: "Isso",
  docs: "https://isso-comments.de/docs/reference/client-config/",
  tested: "fake",
} as const;

/** The address of the Isso server, without a slash at the end. */
const server = (settings: Settings) => setting(settings, "PUBLIC_ISSO_URL").replace(/\/$/, "");

export function sites(settings: Settings) {
  const source = [new URL(server(settings)).origin];
  return { script: source, connect: source, style: source, img: source };
}

export function connect(settings: Settings): Comments {
  const url = server(settings);
  return {
    show: (id, title) => ({
      from: outside(url),
      render(element) {
        addElement(element, "section", { id: "isso-thread", "data-title": title, "data-isso-id": id });
        addScript(`${url}/js/embed.js`, { "data-isso": `${url}/` }, undefined, element);
      },
    }),
  };
}
