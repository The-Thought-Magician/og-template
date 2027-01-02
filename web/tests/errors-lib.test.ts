import { expect, test } from "vitest";
import { STATUS_WORDS } from "@/lib/errors";

test("each status has the word the errors screens show", () => {
  expect(STATUS_WORDS).toEqual({ open: "Open", resolved: "Resolved", ignored: "Ignored" });
});
