import { fireEvent, screen, waitFor } from "@testing-library/react";
import { StrictMode } from "react";
import { expect, test, vi } from "vitest";
import { Booking, Comments, Form, PlaceMap, Video } from "@/components/embeds";
import { config, json, open } from "./server";

const drawn = vi.hoisted(() => ({ removed: 0 }));
vi.mock("leaflet", () => {
  const layer = () => ({ addTo: () => {}, bindPopup: () => layer() });
  return { map: () => ({ setView: () => ({ remove: () => (drawn.removed += 1) }) }), tileLayer: layer, circleMarker: layer };
});
vi.mock("leaflet/dist/leaflet.css", () => ({}));

const using = (platforms: Record<string, string>, settings: Record<string, string> = {}) => ({
  "GET /api/config": () => json({ ...config, platforms, settings }),
});

test("nothing shows while the features are off", async () => {
  open(
    <>
      <Video id="a" title="Film" />
      <PlaceMap title="Office" center={[0, 0]} zoom={1} />
      <Booking id="a" title="Book" />
      <Form id="a" title="Ask" />
      <Comments id="a" />
      <p>page</p>
    </>,
  );
  await screen.findByText("page");
  expect(screen.queryByRole("button")).toBeNull();
  expect(document.querySelector("iframe")).toBeNull();
});

test("another company's video waits for a click and names the company", async () => {
  open(<Video id="M7lc1UVf-VE" title="Film" />, using({ video: "youtube" }));
  expect(await screen.findByText("This loads content from YouTube, which may track you.")).toBeInTheDocument();
  expect(document.querySelector("iframe")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Show" }));
  const frame = screen.getByTitle("Film");
  expect(frame).toHaveAttribute("src", "https://www.youtube.com/embed/M7lc1UVf-VE");
  expect(frame.getAttribute("sandbox")).toContain("allow-scripts");
  expect(frame).toHaveAttribute("referrerpolicy", "strict-origin-when-cross-origin");
});

test("our own video plays at once", async () => {
  open(<Video id="/films/intro.mp4" title="Film" />, using({ video: "own" }));
  await waitFor(() => expect(document.querySelector("video")).toHaveAttribute("src", "/films/intro.mp4"));
  expect(screen.queryByRole("button")).toBeNull();
});

test("a map is drawn after a click and removed with the page", async () => {
  open(
    <StrictMode>
      <PlaceMap title="Office" center={[51.5, -0.1]} zoom={12} />
    </StrictMode>,
    using({ maps: "own" }, { PUBLIC_MAP_TILE_URL: "https://tiles.example.com/{z}/{x}/{y}.png", PUBLIC_MAP_ATTRIBUTION: "x" }),
  );
  expect(await screen.findByText("This loads content from tiles.example.com, which may track you.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Show" }));
  await waitFor(() => expect(drawn.removed).toBe(1));
});

test("comments, forms and booking each use their own setting", async () => {
  open(
    <>
      <Booking id="acme/30min" title="Book" />
      <Form id="abc" title="Ask" />
      <Comments id="post-1" />
    </>,
    using({ scheduling: "calendly", forms: "formbricks", comments: "hyvor_talk" }, { PUBLIC_HYVOR_TALK_WEBSITE_ID: "1" }),
  );
  await waitFor(() => expect(screen.getAllByRole("button", { name: "Show" })).toHaveLength(3));
});

test("a platform that cannot start or draw says so", async () => {
  open(<Video id="a" title="Film" />, using({ video: "bunny_stream" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This could not load.");
});

test("a script that does not arrive is reported", async () => {
  open(<Booking id="a" title="Book" />, using({ scheduling: "calendly" }));
  fireEvent.click(await screen.findByRole("button", { name: "Show" }));
  await waitFor(() => expect(document.querySelector("script")).not.toBeNull());
  document.querySelector("script")!.dispatchEvent(new Event("error"));
  expect(await screen.findByRole("alert")).toHaveTextContent("This could not load.");
});
