import { origin, outside, setting, type Settings } from "../platform";
import { framed, type Video } from ".";

export const PLATFORM = {
  name: "PeerTube",
  docs: "https://docs.joinpeertube.org/support/doc/api/embeds",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(setting(settings, "PUBLIC_PEERTUBE_URL"));

export const sites = (settings: Settings) => ({ frame: [host(settings)] });

export function connect(settings: Settings): Video {
  const instance = host(settings);
  // A PeerTube instance has its own name, which is what a visitor needs to see.
  return { show: (id) => ({ ...framed(`${instance}/videos/embed/${encodeURIComponent(id)}`), from: outside(instance) }) };
}
