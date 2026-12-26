import { setting, type Settings } from "../platform";
import { framed, type Video } from ".";

export const PLATFORM = {
  name: "Cloudflare Stream",
  docs: "https://developers.cloudflare.com/stream/viewing-videos/using-the-stream-player/",
  tested: "fake",
} as const;

const host = (settings: Settings) => `https://customer-${setting(settings, "PUBLIC_CLOUDFLARE_STREAM_CUSTOMER_CODE").replace(/[^a-z0-9]/gi, "")}.cloudflarestream.com`;

export const sites = (settings: Settings) => ({ frame: [host(settings)] });

export function connect(settings: Settings): Video {
  const origin = host(settings);
  return { show: (id) => framed(`${origin}/${encodeURIComponent(id)}/iframe`) };
}
