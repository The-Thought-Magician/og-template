import { setting, type Settings } from "../platform";
import { leaflet, type Maps } from ".";

export const PLATFORM = {
  name: "Jawg Maps",
  docs: "https://www.jawg.io/docs/integration/leaflet/",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://tile.jawg.io"] });

export function connect(settings: Settings): Maps {
  const key = encodeURIComponent(setting(settings, "PUBLIC_JAWG_ACCESS_TOKEN"));
  return leaflet(
    `https://tile.jawg.io/jawg-sunny/{z}/{x}/{y}.png?access-token=${key}`,
    '&copy; <a href="https://jawg.io" title="Tiles Courtesy of Jawg Maps">Jawg Maps</a> &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  );
}
