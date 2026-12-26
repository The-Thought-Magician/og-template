import { addElement, origin, outside, type Settings } from "../platform";
import type { Video } from ".";

export const PLATFORM = {
  name: "Our own video player",
  docs: "https://github.com/video-dev/hls.js",
  tested: "live",
} as const;

export function sites(settings: Settings) {
  const host = settings.PUBLIC_VIDEO_HOST ? [origin(settings.PUBLIC_VIDEO_HOST)] : [];
  // hls.js plays through a blob address and does its work in a blob worker.
  return { connect: host, media: [...host, "blob:"], worker: ["blob:"] };
}

/** `id` is the address of a video file or of an HLS stream. */
export function connect(): Video {
  return {
    show: (id, title) => ({
      from: outside(id),
      async render(element) {
        const video = addElement<HTMLVideoElement>(element, "video", { controls: "", playsinline: "", preload: "metadata", title, class: "h-full w-full" });
        if (!/\.m3u8($|[?#])/.test(id)) {
          video.src = id;
          return;
        }
        const { default: Hls } = await import("hls.js");
        if (!Hls.isSupported()) {
          video.src = id;
          return;
        }
        const hls = new Hls();
        hls.loadSource(id);
        hls.attachMedia(video);
        return () => hls.destroy();
      },
    }),
  };
}
