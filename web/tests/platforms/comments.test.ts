import { expect, test } from "vitest";
import type { Comments } from "@/platforms/comments";
import { commonTest, type Sample } from "./shown";

commonTest("comments", import.meta.glob<Sample>("./samples/comments/*.json", { eager: true, import: "default" }));

test("Disqus is told which thread this is", async () => {
  const { load } = await import("@/platforms/platform");
  const disqus = (await load("comments", "disqus")) as unknown as { connect(settings: object): Comments };
  const found = disqus.connect({ PUBLIC_DISQUS_SHORTNAME: "example" }).show("post-1", "A title");
  if ("render" in found) await found.render(document.body);
  const page: Record<string, string> = {};
  (window as unknown as { disqus_config(this: object): void }).disqus_config.call({ page });
  expect(page).toEqual({ url: "http://localhost:3000/", identifier: "post-1" });
});

test("Hyvor Talk's script is a module, as documented", async () => {
  const { load } = await import("@/platforms/platform");
  const hyvor = (await load("comments", "hyvor_talk")) as unknown as { connect(settings: object): Comments };
  const found = hyvor.connect({ PUBLIC_HYVOR_TALK_WEBSITE_ID: "1" }).show("post-1", "A title");
  if ("render" in found) void found.render(document.body);
  expect(document.head.querySelector('script[src$="embed.js"]')).toHaveAttribute("type", "module");
});
