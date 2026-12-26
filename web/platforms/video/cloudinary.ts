import { setting, type Settings } from "../platform";
import { framed, type Video } from ".";

export const PLATFORM = {
  name: "Cloudinary",
  docs: "https://cloudinary.com/documentation/video_player_how_to_embed",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://player.cloudinary.com"] });

export function connect(settings: Settings): Video {
  const cloud = encodeURIComponent(setting(settings, "PUBLIC_CLOUDINARY_CLOUD_NAME"));
  return { show: (id) => framed(`https://player.cloudinary.com/embed/?cloud_name=${cloud}&public_id=${encodeURIComponent(id)}`) };
}
