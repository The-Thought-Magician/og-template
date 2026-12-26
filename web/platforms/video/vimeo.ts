import { framed, type Video } from ".";

export const PLATFORM = {
  name: "Vimeo",
  docs: "https://github.com/vimeo/player.js",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://player.vimeo.com"] });

export function connect(): Video {
  return { show: (id) => framed(`https://player.vimeo.com/video/${encodeURIComponent(id)}`) };
}
