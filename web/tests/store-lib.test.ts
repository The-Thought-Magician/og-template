import { describe, expect, test } from "vitest";
import {
  canRemove,
  canStart,
  canStop,
  canUpdate,
  catalogueApp,
  cataloguePage,
  groupLabel,
  install,
  installed,
  type Install,
  licenceWords,
  pageQuery,
  portWords,
  removeInstall,
  startInstall,
  stopInstall,
  updateInstall,
  working,
} from "@/lib/store";
import { json, serve } from "./server";

const row = (status: Install["status"]): Install => ({
  id: "i1",
  slug: "twenty",
  name: "Twenty",
  status,
  services: ["twenty-server"],
  volumes: ["twenty-data"],
  images: ["twentyhq/twenty:1"],
  ports: { "twenty-server": 20000 },
  addresses: [],
  last_error: null,
  created_at: "2027-01-01T00:00:00Z",
  updated_at: new Date().toISOString(),
});

describe("the words and the buttons", () => {
  test("a busy row left by a crash gets its buttons back after thirty minutes", () => {
    const minutesAgo = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
    const fresh = { ...row("installing"), updated_at: minutesAgo(5) };
    const old = { ...row("installing"), updated_at: minutesAgo(31) };
    expect(working(fresh)).toBe(true);
    expect(canRemove(fresh)).toBe(false);
    expect(working(old)).toBe(false);
    expect(canRemove(old)).toBe(true);
    expect(canUpdate(old)).toBe(true);
  });

  test("a known group has its label, and an unknown key is shown as it is", () => {
    expect(groupLabel("chat_meetings")).toBe("Chat and meetings");
    expect(groupLabel("made_up")).toBe("made_up");
  });

  test("licences are joined in words, and a port is named as this machine's", () => {
    expect(licenceWords(["MIT", "Apache-2.0"])).toBe("MIT and Apache-2.0");
    expect(licenceWords(["AGPL-3.0"])).toBe("AGPL-3.0");
    expect(portWords(18000)).toBe("127.0.0.1:18000");
  });

  test("a running app can stop, a stopped one can start, and a working one gets no button", () => {
    expect(canStop(row("running"))).toBe(true);
    expect(canStop(row("stopped"))).toBe(false);
    expect(canStart(row("stopped"))).toBe(true);
    expect(canStart(row("running"))).toBe(false);
    for (const status of ["installing", "updating", "removing"] as const) {
      expect(working(row(status))).toBe(true);
      expect(canUpdate(row(status))).toBe(false);
      expect(canRemove(row(status))).toBe(false);
    }
  });

  test("a failed app can be updated or removed, and a removed one cannot be touched", () => {
    expect(working(row("failed"))).toBe(false);
    expect(canUpdate(row("failed"))).toBe(true);
    expect(canRemove(row("failed"))).toBe(true);
    expect(canUpdate(row("removed"))).toBe(false);
    expect(canRemove(row("removed"))).toBe(false);
  });
});

describe("the page query", () => {
  test("an empty filter asks for the first page of 50", () => {
    expect(pageQuery({ group: "", q: "" }, null)).toBe("limit=50");
  });

  test("the group, the trimmed search and the cursor are added when given", () => {
    expect(pageQuery({ group: "shops_websites", q: "  shop  " }, "medusa")).toBe("limit=50&group=shops_websites&q=shop&after=medusa");
  });

  test("a search of only spaces is left out", () => {
    expect(pageQuery({ group: "", q: "   " }, null)).toBe("limit=50");
  });
});

describe("the calls", () => {
  test("the catalogue page, one app and the installs are read from the store's routes", async () => {
    const calls = serve({
      "GET /api/store/catalogue?limit=50&group=chat_meetings&q=chat": () => json({ apps: [], next: null }),
      "GET /api/store/catalogue/twenty": () => json({ slug: "twenty" }),
      "GET /api/store/installed": () => json({ apps: [] }),
    });
    expect(await cataloguePage({ group: "chat_meetings", q: "chat" }, null)).toEqual({ apps: [], next: null });
    expect(await catalogueApp("twenty")).toEqual({ slug: "twenty" });
    expect(await installed()).toEqual({ apps: [] });
    expect(calls.map((call) => call.route)).toEqual([
      "GET /api/store/catalogue?limit=50&group=chat_meetings&q=chat",
      "GET /api/store/catalogue/twenty",
      "GET /api/store/installed",
    ]);
  });

  test("an install is sent with its slug, and each step goes to its own route", async () => {
    const calls = serve({
      "POST /api/store/installed": () => json(row("running"), 201),
      "POST /api/store/installed/i1/update": () => json(row("running")),
      "POST /api/store/installed/i1/stop": () => json(row("stopped")),
      "POST /api/store/installed/i1/start": () => json(row("running")),
      "DELETE /api/store/installed/i1?erase_data=false": () => json(row("removed")),
      "DELETE /api/store/installed/i1?erase_data=true": () => json(row("removed")),
    });
    expect((await install("twenty")).status).toBe("running");
    expect((await updateInstall("i1")).status).toBe("running");
    expect((await stopInstall("i1")).status).toBe("stopped");
    expect((await startInstall("i1")).status).toBe("running");
    expect((await removeInstall("i1", false)).status).toBe("removed");
    expect((await removeInstall("i1", true)).status).toBe("removed");
    expect(calls[0]?.body).toEqual({ slug: "twenty" });
  });

  test("a slug with a slash is encoded in the address, so it stays one part of it", async () => {
    const calls = serve({ "GET /api/store/catalogue/a%2Fb": () => json({ slug: "a/b" }) });
    await catalogueApp("a/b");
    expect(calls[0]?.route).toBe("GET /api/store/catalogue/a%2Fb");
  });
});
