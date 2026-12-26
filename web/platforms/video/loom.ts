import { framed, type Video } from ".";

export const PLATFORM = {
  name: "Loom",
  docs: "https://support.atlassian.com/loom/docs/embed-your-video-into-a-webpage/",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://www.loom.com"] });

export function connect(): Video {
  return { show: (id) => framed(`https://www.loom.com/embed/${encodeURIComponent(id)}`) };
}
