import { framed, type Video } from ".";

export const PLATFORM = {
  name: "Wistia",
  docs: "https://wistia.com/support/developers/embed-options",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://fast.wistia.net"] });

export function connect(): Video {
  return { show: (id) => framed(`https://fast.wistia.net/embed/iframe/${encodeURIComponent(id)}`) };
}
