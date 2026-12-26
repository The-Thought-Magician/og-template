/** Maps. A platform file has PLATFORM, sites and `connect(settings): Maps`. */
import { addElement, loadScript } from "../platform";

export type Marker = { lat: number; lng: number; text: string };
export type View = { center: [lat: number, lng: number]; zoom: number; markers?: Marker[] };

export type Maps = {
  /** Who the map comes from, when it is not the platform's name. null: our own site. */
  from?: string | null;
  /** Draws into `element`, which has a size. Returns how to remove the map. */
  render(element: HTMLElement, view: View): Promise<() => void>;
};

/** Markers are text, never HTML. */
export function text(value: string) {
  const element = document.createElement("span");
  element.textContent = value;
  return element;
}

/** A Leaflet map over the raster tiles at `tiles`, with the credit the provider requires. */
export function leaflet(tiles: string, attribution: string, options: Record<string, unknown> = {}): Maps {
  return {
    async render(element, { center, zoom, markers = [] }) {
      const library = await import("@/lib/leaflet");
      const map = library.map(element).setView(center, zoom);
      library.tileLayer(tiles, { attribution, ...options }).addTo(map);
      // Circles need no image files, which a bundler would move.
      for (const marker of markers) library.circleMarker([marker.lat, marker.lng], { radius: 8 }).bindPopup(text(marker.text)).addTo(map);
      return () => void map.remove();
    },
  };
}

type Placed = { setLngLat(at: [number, number]): Placed; setPopup(popup: unknown): Placed; addTo(map: unknown): Placed };
type Library = {
  Map: new (options: object) => { remove(): void };
  Marker: new () => Placed;
  Popup: new () => { setText(value: string): unknown };
};

/** The vector maps of Mapbox and MapTiler, whose libraries share these calls. */
export function vector(script: string, global: string, prepare: (library: Library) => object): Maps {
  return {
    async render(element, { center, zoom, markers = [] }) {
      await loadScript(script);
      const library = (window as unknown as Record<string, Library>)[global];
      const container = addElement(element, "div", { style: "height:100%" });
      const map = new library.Map({ ...prepare(library), container, center: [center[1], center[0]], zoom });
      for (const marker of markers) {
        new library.Marker().setLngLat([marker.lng, marker.lat]).setPopup(new library.Popup().setText(marker.text)).addTo(map);
      }
      return () => map.remove();
    },
  };
}
