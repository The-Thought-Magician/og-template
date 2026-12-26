import { framed, type Video } from ".";

export const PLATFORM = {
  name: "Mux",
  docs: "https://www.mux.com/docs/guides/player-mux-com",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://player.mux.com"] });

export function connect(): Video {
  return { show: (id) => framed(`https://player.mux.com/${encodeURIComponent(id)}`) };
}
