/** The common test of the map platforms. */
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { text, type Maps, type View } from "@/platforms/maps";
import { allowed, arrive, checkPlatform, namesIn, vendor, type Common } from "./vendor";

type Sample = Common & {
  from?: string | null;
  scripts: string[];
  styles: string[];
  globals: string[];
  calls: unknown[][];
  /** A tile or style address, which the declared sites must cover. */
  tiles?: string;
};

const leaflet = vi.hoisted(() => ({ fake: (path: string) => path as unknown }));
vi.mock("leaflet", () => ({
  map: (...args: unknown[]) => (leaflet.fake("L.map") as (...a: unknown[]) => unknown)(...args),
  tileLayer: (...args: unknown[]) => (leaflet.fake("L.tileLayer") as (...a: unknown[]) => unknown)(...args),
  circleMarker: (...args: unknown[]) => (leaflet.fake("L.circleMarker") as (...a: unknown[]) => unknown)(...args),
}));
vi.mock("leaflet/dist/leaflet.css", () => ({}));

const samples = import.meta.glob<Sample>("./samples/maps/*.json", { eager: true, import: "default" });
const view: View = { center: [51.5, -0.1], zoom: 12, markers: [{ lat: 51.51, lng: -0.11, text: "<b>Here</b>" }] };
const added: string[] = [];

beforeEach(() => vi.resetModules());

afterEach(() => {
  document.head.innerHTML = "";
  document.body.innerHTML = "";
  for (const name of added.splice(0)) delete (window as unknown as Record<string, unknown>)[name];
});

test.each(namesIn("maps", samples))("%s refuses to start without its settings", async (name, sample) => {
  const file = await checkPlatform("maps", name, sample);
  expect(() => file.connect({})).toThrow(/Set PUBLIC_/);
});

test.each(namesIn("maps", samples))("%s draws the view and its markers as documented", async (name, sample) => {
  const file = await checkPlatform("maps", name, sample);
  const library = vendor();
  leaflet.fake = library.fake;
  for (const global of sample.globals) {
    added.push(global);
    (window as unknown as Record<string, unknown>)[global] = library.fake(global);
  }
  const platform = file.connect(sample.settings) as unknown as Maps;
  expect(platform.from).toEqual(sample.from);
  const element = document.body.appendChild(document.createElement("div"));
  const drawn = platform.render(element, view);
  await arrive();
  const remove = await drawn;
  expect([...document.querySelectorAll("script")].map((script) => script.getAttribute("src"))).toEqual(sample.scripts);
  expect([...document.querySelectorAll("link")].map((link) => link.getAttribute("href"))).toEqual(sample.styles);
  for (const script of sample.scripts) expect(allowed(script, sample.sites.script)).toBe(true);
  if (sample.tiles) expect(allowed(sample.tiles, sample.sites.img)).toBe(true);
  expect(library.calls).toEqual(sample.calls);
  remove();
  expect(library.calls.length).toBe(sample.calls.length + 1);
});

test("marker text is never read as HTML", () => {
  expect(text("<img src=x onerror=alert(1)>").innerHTML).toBe("&lt;img src=x onerror=alert(1)&gt;");
});

test("Azure Maps opens a marker's text on a click, and one style sheet is added once", async () => {
  const { load } = await import("@/platforms/platform");
  const open = vi.fn();
  const clicks: (() => void)[] = [];
  added.push("atlas");
  (window as unknown as Record<string, unknown>).atlas = {
    Map: class {
      events = { add: (_: string, __: unknown, click: () => void) => clicks.push(click) };
      markers = { add: () => {} };
    },
    HtmlMarker: class {
      togglePopup = open;
    },
    Popup: class {},
  };
  const azure = (await load("maps", "azure_maps")) as unknown as { connect(settings: object): Maps };
  const platform = azure.connect({ PUBLIC_AZURE_MAPS_KEY: "test-key" });
  for (let time = 0; time < 2; time += 1) {
    const drawn = platform.render(document.body.appendChild(document.createElement("div")), view);
    await arrive();
    await drawn;
  }
  expect(document.querySelectorAll("link")).toHaveLength(1);
  clicks[0]();
  expect(open).toHaveBeenCalledOnce();
});

test("our own map allows every subdomain of a tile address with {s}", async () => {
  const { load } = await import("@/platforms/platform");
  const own = await load("maps", "own");
  expect(own.sites({ PUBLIC_MAP_TILE_URL: "https://{s}.tiles.example.com/{z}/{x}/{y}.png" }).img).toEqual(["https://*.tiles.example.com"]);
});
