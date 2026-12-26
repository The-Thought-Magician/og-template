import { render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import Post from "@/app/blog/[slug]/page";
import Blog from "@/app/blog/page";
import { blog, clean } from "@/lib/content";
import { config, json, notFoundDigest, serve } from "./server";

function provider(content: string | undefined, settings: Record<string, string> = {}) {
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.endsWith("/api/config")) return json({ ...config, platforms: content ? { content } : {}, settings });
    return json([{ slug: "bad/../slug", date: "2026-01-01", title: { rendered: "Bad" }, content: { rendered: '<p>ok</p><script>x()</script>' } }]);
  });
}

const page = async (slug: string) => render(await Post({ params: Promise.resolve({ slug }) }));

test.each([
  ["a script", "<p>a</p><script>alert(1)</script>", "<p>a</p>"],
  ["an event handler", '<img src="https://x.test/a.png" onerror="alert(1)">', '<img src="https://x.test/a.png" />'],
  ["a javascript link", '<a href="javascript:alert(1)">a</a>', "<a>a</a>"],
  ["a disguised javascript link", '<a href="jav&#x09;ascript:alert(1)">a</a>', "<a>a</a>"],
  ["a frame", '<iframe src="https://evil.test"></iframe><p>a</p>', "<p>a</p>"],
  ["a style and a form", '<style>p{}</style><form action="x"><input></form><p style="x:y">a</p>', "<p>a</p>"],
  ["a data image", '<img src="data:image/svg+xml,x">', "<img />"],
])("%s is taken out", (_, dirty, safe) => {
  expect(clean(dirty)).toBe(safe);
});

test("both pages are not found while no content system is chosen", async () => {
  provider(undefined);
  await expect(Blog()).rejects.toMatchObject({ digest: notFoundDigest });
  await expect(page("hello")).rejects.toMatchObject({ digest: notFoundDigest });
});

test("our own posts are listed and read", async () => {
  provider("own");
  render(await Blog());
  expect(screen.getByRole("link", { name: "Hello" })).toHaveAttribute("href", "/blog/hello");
  await page("hello");
  expect(screen.getByRole("heading", { name: "Hello" })).toBeInTheDocument();
  expect(screen.getByText("web/content/blog/")).toBeInTheDocument();
  await expect(page("missing")).rejects.toMatchObject({ digest: notFoundDigest });
  await expect(page("..%2F..%2Fpackage")).rejects.toMatchObject({ digest: notFoundDigest });
});

test("what a content system sends is sanitised, and odd slugs are dropped", async () => {
  provider("wordpress", { PUBLIC_WORDPRESS_URL: "https://cms.example.com" });
  const content = (await blog())!;
  expect(await content.list()).toEqual([]);
  expect((await content.read("fine"))!.html).toBe("<p>ok</p>");
  expect(await content.read("a?b")).toBeNull();
});

test("an empty blog says so, and an API that fails is an error", async () => {
  vi.stubGlobal("fetch", async (url: string) =>
    url.endsWith("/api/config") ? json({ ...config, platforms: { content: "wordpress" }, settings: { PUBLIC_WORDPRESS_URL: "https://cms.example.com" } }) : json([]),
  );
  render(await Blog());
  expect(screen.getByText("No posts yet.")).toBeInTheDocument();
  serve({});
  vi.stubGlobal("fetch", async () => json({}, 500));
  await expect(blog()).rejects.toThrow("The API answered 500.");
});

test("a post without a date shows none", async () => {
  vi.stubGlobal("fetch", async (url: string) =>
    url.endsWith("/api/config")
      ? json({ ...config, platforms: { content: "airtable" }, settings: {} })
      : json({ records: [{ id: "recAbc123", fields: { Title: "No day" } }] }),
  );
  vi.stubEnv("AIRTABLE_BASE_ID", "appTest");
  vi.stubEnv("AIRTABLE_TOKEN", "test-token");
  render(await Blog());
  await page("recAbc123");
  expect(screen.getByRole("heading", { name: "No day" })).toBeInTheDocument();
  vi.unstubAllEnvs();
});
