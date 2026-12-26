import { framed, type Video } from ".";

export const PLATFORM = {
  name: "SproutVideo",
  docs: "https://sproutvideo.com/docs/api.html",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://videos.sproutvideo.com"] });

export function connect(): Video {
  // The id is the video's id and its security token, as in the embed code: "id/token".
  return { show: (id) => framed(`https://videos.sproutvideo.com/embed/${id.split("/").map(encodeURIComponent).join("/")}`) };
}
