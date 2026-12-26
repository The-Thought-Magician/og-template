import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import RootLayout from "@/app/layout";
import Home from "@/app/page";

test("the layout wraps the home page", () => {
  const html = renderToStaticMarkup(<RootLayout><Home /></RootLayout>);
  expect(html).toContain('<html lang="en">');
  expect(html).toContain("<h1>OG Template</h1>");
});
