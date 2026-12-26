import { expect, test, vi } from "vitest";
import type { Video } from "@/platforms/video";
import { commonTest, type Sample } from "./shown";

commonTest("video", import.meta.glob<Sample>("./samples/video/*.json", { eager: true, import: "default" }));

const hls = vi.hoisted(() => ({ supported: true, calls: [] as unknown[][] }));
vi.mock("hls.js", () => ({
  default: class {
    static isSupported = () => hls.supported;
    loadSource = (address: string) => hls.calls.push(["load", address]);
    attachMedia = (video: Element) => hls.calls.push(["attach", video.localName]);
    destroy = () => hls.calls.push(["destroy"]);
  },
}));

test("a stream plays through hls.js where it is supported, and natively elsewhere", async () => {
  const { load } = await import("@/platforms/platform");
  const own = (await load("video", "own")) as unknown as { connect(): Video; sites(settings: object): object };
  const address = "https://cdn.example.com/film/index.m3u8";
  expect(own.sites({ PUBLIC_VIDEO_HOST: "https://cdn.example.com" })).toEqual({
    connect: ["https://cdn.example.com"],
    media: ["https://cdn.example.com", "blob:"],
    worker: ["blob:"],
  });
  const play = async () => {
    const found = own.connect().show(address, "A title");
    expect(found.from).toBe("cdn.example.com");
    const element = document.body.appendChild(document.createElement("div"));
    const remove = "render" in found ? await found.render(element) : undefined;
    return { video: element.querySelector("video")!, remove };
  };
  const streamed = await play();
  streamed.remove!();
  expect(hls.calls).toEqual([["load", address], ["attach", "video"], ["destroy"]]);
  hls.supported = false;
  expect((await play()).video.getAttribute("src")).toBe(address);
});
