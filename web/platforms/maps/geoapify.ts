import { setting, type Settings } from "../platform";
import { leaflet, type Maps } from ".";

export const PLATFORM = {
  name: "Geoapify",
  docs: "https://apidocs.geoapify.com/docs/maps/map-tiles/",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://maps.geoapify.com"] });

export function connect(settings: Settings): Maps {
  const key = encodeURIComponent(setting(settings, "PUBLIC_GEOAPIFY_API_KEY"));
  return leaflet(
    `https://maps.geoapify.com/v1/tile/osm-bright/{z}/{x}/{y}.png?apiKey=${key}`,
    'Powered by <a href="https://www.geoapify.com/">Geoapify</a> | <a href="https://openmaptiles.org/">&copy; OpenMapTiles</a> <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  );
}
