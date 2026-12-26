import { addElement, addStyle, loadScript, setting, type Settings } from "../platform";
import { text, type Maps } from ".";

export const PLATFORM = {
  name: "Azure Maps",
  docs: "https://learn.microsoft.com/en-us/azure/azure-maps/how-to-use-map-control",
  tested: "fake",
} as const;

const LIBRARY = "https://atlas.microsoft.com/sdk/javascript/mapcontrol/3/atlas.min";

export const sites = () => ({
  script: ["https://atlas.microsoft.com"],
  style: ["https://atlas.microsoft.com"],
  connect: ["https://atlas.microsoft.com"],
  img: ["https://atlas.microsoft.com", "blob:"],
  worker: ["blob:"],
});

type Atlas = {
  Map: new (element: HTMLElement, options: object) => {
    events: { add(event: string, target: unknown, handler: () => void): void };
    markers: { add(marker: unknown): void };
    dispose(): void;
  };
  HtmlMarker: new (options: { position: [number, number]; popup: unknown }) => { togglePopup(): void };
  Popup: new (options: { content: HTMLElement }) => unknown;
};

export function connect(settings: Settings): Maps {
  const subscriptionKey = setting(settings, "PUBLIC_AZURE_MAPS_KEY");
  return {
    async render(element, { center, zoom, markers = [] }) {
      addStyle(`${LIBRARY}.css`);
      await loadScript(`${LIBRARY}.js`);
      const atlas = (window as unknown as { atlas: Atlas }).atlas;
      const container = addElement(element, "div", { style: "height:100%" });
      const map = new atlas.Map(container, { center: [center[1], center[0]], zoom, authOptions: { authType: "subscriptionKey", subscriptionKey } });
      for (const { lat, lng, text: label } of markers) {
        const marker = new atlas.HtmlMarker({ position: [lng, lat], popup: new atlas.Popup({ content: text(label) }) });
        map.events.add("click", marker, () => marker.togglePopup());
        map.markers.add(marker);
      }
      return () => map.dispose();
    },
  };
}
