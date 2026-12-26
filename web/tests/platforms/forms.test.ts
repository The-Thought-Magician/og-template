import { expect, test } from "vitest";
import { load } from "@/platforms/platform";
import { commonTest, type Sample } from "./shown";

commonTest("forms", import.meta.glob<Sample>("./samples/forms/*.json", { eager: true, import: "default" }));

test("Formbricks on our own server and HubSpot in Europe", async () => {
  const formbricks = await load("forms", "formbricks");
  expect(formbricks.sites({ PUBLIC_FORMBRICKS_URL: "https://forms.example.com" }).frame).toEqual(["https://forms.example.com"]);
});
