import { setting, type Settings } from "../platform";
import { leaflet, type Maps } from ".";

export const PLATFORM = {
  name: "Stadia Maps",
  docs: "https://docs.stadiamaps.com/raster/",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://tiles.stadiamaps.com"] });

export function connect(settings: Settings): Maps {
  const key = encodeURIComponent(setting(settings, "PUBLIC_STADIA_API_KEY"));
  return leaflet(
    `https://tiles.stadiamaps.com/tiles/alidade_smooth/{z}/{x}/{y}{r}.png?api_key=${key}`,
    '&copy; <a href="https://stadiamaps.com/">Stadia Maps</a> &copy; <a href="https://openmaptiles.org/">OpenMapTiles</a> &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  );
}
