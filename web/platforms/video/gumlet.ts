import { framed, type Video } from ".";

export const PLATFORM = {
  name: "Gumlet",
  docs: "https://docs.gumlet.com/video/embed-stream/index.md",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://play.gumlet.io"] });

export function connect(): Video {
  return { show: (id) => framed(`https://play.gumlet.io/embed/${encodeURIComponent(id)}`) };
}
