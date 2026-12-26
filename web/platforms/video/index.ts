/** Video. A platform file has PLATFORM, sites and `connect(settings): Video`. */
import type { Shown } from "../platform";

export type Video = {
  /** `id` is the vendor's id of one video. */
  show(id: string, title: string): Shown;
};

export const ALLOW = "accelerometer; autoplay; encrypted-media; gyroscope; picture-in-picture; fullscreen";

export const framed = (frame: string): Shown => ({ frame, allow: ALLOW });
