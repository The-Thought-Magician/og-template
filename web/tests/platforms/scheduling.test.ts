import { expect, test } from "vitest";
import type { Scheduling } from "@/platforms/scheduling";
import { commonTest, type Sample } from "./shown";

commonTest("scheduling", import.meta.glob<Sample>("./samples/scheduling/*.json", { eager: true, import: "default" }));

test("a second Cal.com calendar joins the queue of the first", async () => {
  const { load } = await import("@/platforms/platform");
  const cal = (await load("scheduling", "cal_com")) as unknown as { connect(): Scheduling };
  for (const id of ["a/one", "a/two"]) {
    const found = cal.connect().show(id, "A title");
    if ("render" in found) await found.render(document.body.appendChild(document.createElement("div")));
  }
  expect(document.querySelectorAll("script")).toHaveLength(1);
  expect((window as unknown as { Cal: { q: unknown[] } }).Cal.q).toHaveLength(4);
});
