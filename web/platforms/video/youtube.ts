import { framed, type Video } from ".";

export const PLATFORM = {
  name: "YouTube",
  docs: "https://developers.google.com/youtube/player_parameters",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://www.youtube.com"] });

export function connect(): Video {
  return { show: (id) => framed(`https://www.youtube.com/embed/${encodeURIComponent(id)}`) };
}
