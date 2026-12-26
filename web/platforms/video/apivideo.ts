import { framed, type Video } from ".";

export const PLATFORM = {
  name: "api.video",
  docs: "https://docs.api.video/sdks/player/apivideo-player-sdk",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://embed.api.video"] });

export function connect(): Video {
  return { show: (id) => framed(`https://embed.api.video/vod/${encodeURIComponent(id)}`) };
}
