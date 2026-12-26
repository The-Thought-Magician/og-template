import { addElement, addStyle, loadScript, setting, type Settings } from "../platform";
import type { Maps } from ".";

export const PLATFORM = {
  name: "Radar",
  docs: "https://docs.radar.com/maps/maps",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://js.radar.com"],
  style: ["https://js.radar.com"],
  connect: ["https://api.radar.io"],
  img: ["https://api.radar.io", "blob:"],
  worker: ["blob:"],
});

type Placed = { setLngLat(at: [number, number]): Placed; addTo(map: unknown): Placed };
type Radar = {
  initialize(key: string): void;
  ui: { map(options: object): { remove(): void }; marker(options: { popup: { text: string } }): Placed };
};

export function connect(settings: Settings): Maps {
  const key = setting(settings, "PUBLIC_RADAR_PUBLISHABLE_KEY", "prj_");
  return {
    async render(element, { center, zoom, markers = [] }) {
      addStyle("https://js.radar.com/maps/v1.2.0/radar-maps.css");
      await loadScript("https://js.radar.com/v5.3.0/radar.min.js");
      await loadScript("https://js.radar.com/maps/v1.2.0/radar-maps.min.js");
      const radar = (window as unknown as { Radar: Radar }).Radar;
      radar.initialize(key);
      const container = addElement(element, "div", { style: "height:100%" });
      const map = radar.ui.map({ container, style: "radar-default-v1", center: [center[1], center[0]], zoom });
      for (const marker of markers) radar.ui.marker({ popup: { text: marker.text } }).setLngLat([marker.lng, marker.lat]).addTo(map);
      return () => map.remove();
    },
  };
}
