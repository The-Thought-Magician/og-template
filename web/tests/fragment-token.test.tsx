import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import { useIsClient } from "@/lib/fragment-token";

function Probe() {
  return <p>{String(useIsClient())}</p>;
}

test("the server render is not the browser, so browser-only parts wait", () => {
  expect(renderToStaticMarkup(<Probe />)).toBe("<p>false</p>");
});
