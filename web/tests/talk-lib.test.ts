import { expect, test } from "vitest";
import { fieldOf, write } from "@/components/talk";
import { bareType, clock, cursorOf, loudness, splice } from "@/lib/talk";

test("words replace the cut, and the cursor goes just after them", () => {
  expect(splice("Dear ", 5, 5, "Monday.")).toEqual({ value: "Dear Monday.", cursor: 12 });
  expect(splice("Dear old friend", 5, 8, "new")).toEqual({ value: "Dear new friend", cursor: 8 });
});

test("the cursor is the end of the text when a box does not say where it is", () => {
  expect(cursorOf({ value: "Hello", selectionStart: 2, selectionEnd: 4 })).toEqual({ start: 2, end: 4 });
  expect(cursorOf({ value: "Hello", selectionStart: null, selectionEnd: null })).toEqual({ start: 5, end: 5 });
  expect(cursorOf({ value: "Hello", selectionStart: 1, selectionEnd: null })).toEqual({ start: 1, end: 1 });
});

test("a count of seconds reads as minutes and seconds", () => {
  expect(clock(0)).toBe("0:00");
  expect(clock(7)).toBe("0:07");
  expect(clock(120)).toBe("2:00");
});

test("loudness is 0 in silence and 1 when loud, and never more than 1", () => {
  expect(loudness(new Uint8Array(8).fill(128))).toBe(0);
  expect(loudness(new Uint8Array(8).fill(255))).toBe(1);
  expect(loudness(new Uint8Array(8).fill(140))).toBeGreaterThan(0);
  expect(loudness(new Uint8Array(8).fill(140))).toBeLessThan(1);
});

test("a recording's type drops its codecs", () => {
  expect(bareType("audio/webm;codecs=opus")).toBe("audio/webm");
  expect(bareType("audio/mp4")).toBe("audio/mp4");
});

test("the box before the anchor is found only when it is a text box", () => {
  const row = document.createElement("div");
  const anchor = document.createElement("div");
  const text = document.createElement("input");
  row.append(text, anchor);
  expect(fieldOf(anchor)).toBe(text);
  const area = document.createElement("textarea");
  row.insertBefore(area, anchor);
  expect(fieldOf(anchor)).toBe(area);
  const other = document.createElement("span");
  row.insertBefore(other, anchor);
  expect(fieldOf(anchor)).toBeNull();
  expect(fieldOf(null)).toBeNull();
});

test("writing a value tells the page and puts the cursor where asked", () => {
  const box = document.createElement("textarea");
  document.body.append(box);
  const seen: string[] = [];
  box.addEventListener("input", () => seen.push(box.value));
  write(box, "Dear Monday.", 12);
  expect(box.value).toBe("Dear Monday.");
  expect(seen).toEqual(["Dear Monday."]);
  expect(box.selectionStart).toBe(12);
  box.remove();
});

test("writing into a text line works the same way", () => {
  const box = document.createElement("input");
  document.body.append(box);
  write(box, "Ada", 3);
  expect(box.value).toBe("Ada");
  expect(box.selectionEnd).toBe(3);
  box.remove();
});
