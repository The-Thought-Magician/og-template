import { setting, type Settings } from "../platform";
import { framed, type Video } from ".";

export const PLATFORM = {
  name: "Bunny Stream",
  docs: "https://docs.bunny.net/docs/stream-embedding-videos",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://player.mediadelivery.net"] });

export function connect(settings: Settings): Video {
  const library = encodeURIComponent(setting(settings, "PUBLIC_BUNNY_STREAM_LIBRARY_ID"));
  return { show: (id) => framed(`https://player.mediadelivery.net/embed/${library}/${encodeURIComponent(id)}`) };
}
