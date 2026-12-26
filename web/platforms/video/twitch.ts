import { framed, type Video } from ".";

export const PLATFORM = {
  name: "Twitch",
  docs: "https://dev.twitch.tv/docs/embed/video-and-clips/",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://player.twitch.tv"] });

export function connect(): Video {
  return { show: (id) => framed(`https://player.twitch.tv/?video=${encodeURIComponent(id)}&parent=${location.hostname}&autoplay=false`) };
}
