import { expect, test } from "vitest";
import { ALLOWS, googleNotice } from "@/lib/assistant";
import { readDollars, readRequests } from "@/lib/ai-limit";

test("says in plain words what each Google connection lets the assistant do", () => {
  expect(ALLOWS.mail).toMatch(/read and search your mail/);
  expect(ALLOWS.mail).toMatch(/only after you approve/);
  expect(ALLOWS.calendar).toMatch(/add and change your own/);
  expect(ALLOWS.calendar).toMatch(/guests, and deletes, happen only after you approve/);
});

test("gives a sentence for each outcome that Google's callback sends back", () => {
  expect(googleNotice("mail-connected")).toEqual({ text: "Mail is connected.", alert: false });
  expect(googleNotice("calendar-connected")).toEqual({ text: "Calendar is connected.", alert: false });
  expect(googleNotice("cancelled")).toEqual({ text: "The connection was cancelled. Nothing changed.", alert: false });
  expect(googleNotice("mail-not-ticked")?.alert).toBe(true);
  expect(googleNotice("calendar-not-ticked")?.alert).toBe(true);
  expect(googleNotice("failed")).toEqual({ text: "Google did not connect. Try again.", alert: true });
});

test("gives nothing for an outcome it does not know, or none", () => {
  expect(googleNotice("something-new")).toBeUndefined();
  expect(googleNotice(null)).toBeUndefined();
});

test("reads a number of requests a day, and empty means the default", () => {
  expect(readRequests("")).toEqual({ value: null });
  expect(readRequests("  ")).toEqual({ value: null });
  expect(readRequests("0")).toEqual({ value: 0 });
  expect(readRequests(" 20 ")).toEqual({ value: 20 });
  expect(readRequests("100000")).toEqual({ value: 100000 });
  for (const bad of ["01", "100001", "1.5", "-2", "ten", "1e3", "1,000"]) {
    expect(readRequests(bad)).toHaveProperty("error");
  }
});

test("reads dollars a day as text, and never as a float", () => {
  expect(readDollars("")).toEqual({ value: null });
  expect(readDollars("0")).toEqual({ value: "0" });
  expect(readDollars(" 0.50 ")).toEqual({ value: "0.50" });
  expect(readDollars("2.123456789")).toEqual({ value: "2.123456789" });
  expect(readDollars("1000")).toEqual({ value: "1000" });
  expect(readDollars("1000.000")).toEqual({ value: "1000.000" });
  for (const bad of ["1000.0000000001", "1001", "1000.1", "-1", ".5", "5.", "1,50", "$2", "2.1234567891", "abc"]) {
    expect(readDollars(bad)).toHaveProperty("error");
  }
});
