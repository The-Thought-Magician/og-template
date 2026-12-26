/** The common test of the content systems. */
import { beforeEach, expect, test, vi } from "vitest";
import type { Content } from "@/platforms/content";
import { checkPlatform, namesIn, type Common } from "./vendor";

type Request = { url: string; method?: string; headers?: Record<string, string>; body?: unknown };

type Sample = Common & {
  /** Our own posts are files, and no request is made for them. */
  files?: Record<string, string>;
  list: { request?: Request; response?: unknown; posts: unknown };
  read: { slug: string; request?: Request; response?: unknown; article: unknown };
  /** Only the settings that must be there, and what a system answers for a post without a text. */
  bare: { settings?: Record<string, string>; response: unknown; article: unknown };
  /** What the system answers when there is no such post. */
  missing?: { response: unknown; status?: number; slug?: string };
};

const samples = import.meta.glob<Sample>("./samples/content/*.json", { eager: true, import: "default" });
const all = namesIn("content", samples);
const fetch = vi.fn();

beforeEach(() => vi.stubGlobal("fetch", fetch.mockReset()));

async function connect(name: string, sample: Sample) {
  const file = await checkPlatform("content", name, sample);
  const start = file.connect as unknown as (settings: object, files: () => Promise<Record<string, string>>) => Content;
  return start(sample.settings, async () => sample.files ?? {});
}

function answer(response: unknown, status = 200) {
  fetch.mockImplementation(async () => new Response(JSON.stringify(response), { status }));
}

function asked() {
  const [url, init] = fetch.mock.calls[0];
  return { url, ...(init.method && { method: init.method }), ...(init.headers && Object.keys(init.headers).length && { headers: init.headers }), ...(init.body && { body: JSON.parse(init.body) }) };
}

test.each(all.filter(([, sample]) => Object.keys(sample.settings).length))("%s refuses to start without its settings", async (name, sample) => {
  const file = await checkPlatform("content", name, sample);
  expect(() => file.connect({})).toThrow(/Set \w+\./);
});

test.each(all)("%s lists posts as documented", async (name, sample) => {
  const content = await connect(name, sample);
  answer(sample.list.response);
  expect(await content.list()).toEqual(sample.list.posts);
  if (sample.list.request) expect(asked()).toEqual(sample.list.request);
});

test.each(all)("%s reads one post as documented", async (name, sample) => {
  const content = await connect(name, sample);
  answer(sample.read.response);
  expect(await content.read(sample.read.slug)).toEqual(sample.read.article);
  if (sample.read.request) expect(asked()).toEqual(sample.read.request);
});

test.each(all.filter(([, sample]) => !sample.files))("%s reports a system that refuses", async (name, sample) => {
  const content = await connect(name, sample);
  answer({}, 401);
  await expect(content.list()).rejects.toThrow("answered 401");
});

test.each(all.filter(([, sample]) => sample.bare))("%s reads a post without its optional parts", async (name, sample) => {
  const content = await connect(name, { ...sample, settings: sample.bare.settings ?? sample.settings });
  answer(sample.bare.response);
  expect(await content.read(sample.read.slug)).toEqual(sample.bare.article);
});

test.each(all.filter(([, sample]) => sample.missing))("%s has no post for an unknown slug", async (name, sample) => {
  const content = await connect(name, sample);
  answer(sample.missing!.response, sample.missing!.status);
  expect(await content.read(sample.missing!.slug ?? sample.read.slug)).toBeNull();
});

test("Airtable has no post for a record that is gone", async () => {
  const content = await connect("content/airtable", samples["./samples/content/airtable.json"]);
  answer({ records: [] });
  expect(await content.read("recGone1")).toBeNull();
});

test("our own posts without a date come last", async () => {
  const own = samples["./samples/content/own.json"];
  const content = await connect("content/own", { ...own, files: { b: "No head.", a: "No head.", c: "---\ndate: 2026-01-01\n---\nx" } });
  expect((await content.list()).map((post) => post.slug)).toEqual(["c", "b", "a"]);
});

test.each([
  ["airtable", { AIRTABLE_TABLE: "Notes" }, "/Notes?"],
  ["contentful", { CONTENTFUL_ENVIRONMENT: "staging" }, "/environments/staging/"],
  ["contentful", { CONTENTFUL_CONTENT_TYPE: "note" }, "content_type=note"],
  ["contentstack", { CONTENTSTACK_CONTENT_TYPE: "note" }, "/content_types/note/"],
  ["contentstack", { CONTENTSTACK_API_URL: "https://eu-cdn.contentstack.com" }, "https://eu-cdn.contentstack.com/v3/"],
  ["directus", { DIRECTUS_COLLECTION: "notes" }, "/items/notes?"],
  ["microcms", { MICROCMS_ENDPOINT: "notes" }, "/api/v1/notes?"],
  ["payload", { PAYLOAD_COLLECTION: "notes" }, "/api/notes?"],
  ["sanity", { SANITY_DATASET: "staging" }, "/query/staging?"],
  ["storyblok", { STORYBLOK_FOLDER: "notes" }, "starts_with=notes/"],
  ["strapi", { STRAPI_COLLECTION: "notes" }, "/api/notes?"],
])("%s uses its optional setting %o", async (name, extra, part) => {
  const sample = samples[`./samples/content/${name}.json`];
  const content = await connect(`content/${name}`, { ...sample, sites: sample.sites, settings: { ...sample.settings, ...extra } as Record<string, string> });
  answer(sample.list.response);
  await content.list();
  expect(fetch.mock.calls[0][0]).toContain(part);
});

test.each(["hygraph", "sanity"])("%s sends a token when there is one", async (name) => {
  const sample = samples[`./samples/content/${name}.json`];
  const key = `${name.toUpperCase()}_TOKEN`;
  const content = await connect(`content/${name}`, { ...sample, settings: { ...sample.settings, [key]: "test-token" } });
  answer(sample.list.response);
  await content.list();
  expect(fetch.mock.calls[0][1].headers).toMatchObject({ Authorization: "Bearer test-token" });
});
