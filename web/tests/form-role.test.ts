import { describe, expect, test, vi, afterEach } from "vitest";
import { canChange, canShare, roleOf } from "@/lib/form-role";
import { json, serve } from "./server";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the role of the caller in a form's team", () => {
  test("the team that holds the form gives its role, and the teams before it are asked first", async () => {
    const calls = serve({
      "GET /api/teams": () => json([{ id: "t1", name: "Home", role: "owner", pro: false }, { id: "t2", name: "Work", role: "viewer", pro: false }]),
      "GET /api/teams/t1/form-apps": () => json([{ id: "f1" }]),
      "GET /api/teams/t2/form-apps": () => json([{ id: "f2" }]),
    });
    expect(await roleOf("f2")).toBe("viewer");
    expect(calls.map((call) => call.route)).toEqual(["GET /api/teams", "GET /api/teams/t1/form-apps", "GET /api/teams/t2/form-apps"]);
  });

  test("a form in no team of the caller has no role", async () => {
    serve({ "GET /api/teams": () => json([]) });
    expect(await roleOf("nope")).toBeNull();
  });

  test("only an owner or a member may change, and only an owner may share", () => {
    expect(canChange("owner")).toBe(true);
    expect(canChange("member")).toBe(true);
    expect(canChange("viewer")).toBe(false);
    expect(canChange(null)).toBe(false);
    expect(canShare("owner")).toBe(true);
    expect(canShare("member")).toBe(false);
    expect(canShare(null)).toBe(false);
  });
});
