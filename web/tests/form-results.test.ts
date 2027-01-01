import { afterEach, describe, expect, test, vi } from "vitest";
import { downloadAnswers, groupWords, percentOf } from "@/lib/form-results";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the words of the results", () => {
  test("an empty cell is named, a choice by its name, and anything else as it is", () => {
    expect(groupWords(null, {})).toBe("Left empty");
    expect(groupWords(undefined, {})).toBe("Left empty");
    expect(groupWords("", {})).toBe("Left empty");
    expect(groupWords("c1", { c1: "Red" })).toBe("Red");
    expect(groupWords(7, {})).toBe("7");
  });

  test("a share is a whole percentage, and nothing answered is 0", () => {
    expect(percentOf(1, 3)).toBe(33);
    expect(percentOf(0, 0)).toBe(0);
  });
});

describe("the CSV of the answers", () => {
  test("the file is the table's title and answers, and the browser lets go of it", async () => {
    const calls: { route: string; body: unknown }[] = [];
    vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
      calls.push({ route: `${init.method} ${path}`, body: JSON.parse(init.body as string) });
      return new Response("a,b\n1,2", { headers: { "content-type": "text/csv" } });
    });
    const created = vi.fn(() => "blob:answers");
    const revoked = vi.fn();
    URL.createObjectURL = created;
    URL.revokeObjectURL = revoked;
    const clicks: HTMLAnchorElement[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
      clicks.push(this);
    });
    await downloadAnswers("k1", "Contact/us");
    expect(calls[0].route).toBe("POST /api/tables/k1/export");
    expect(calls[0].body).toMatchObject({ zone: expect.any(String) });
    expect(clicks[0].download).toBe("Contact_us answers.csv");
    expect(clicks[0].href).toBe("blob:answers");
    expect(revoked).toHaveBeenCalledWith("blob:answers");
  });
});
