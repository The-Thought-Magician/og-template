import { expect, test } from "vitest";
import { crmApi } from "@/lib/api";
import { json, serve } from "./server";

test("an email file is sent as it is, with its own type", async () => {
  const file = new Blob(["From: ada@example.com"], { type: "message/rfc822" });
  const calls = serve({ "POST /api/crm/c1/emails/eml": () => json({ people: [{ id: "r1", name: "Ada" }] }, 201) });
  expect(await crmApi.sendEmailFile("c1", file)).toEqual({ people: [{ id: "r1", name: "Ada" }] });
  expect(calls[0].body).toBe(file);
  expect(calls[0].headers).toEqual({ "content-type": "message/rfc822" });
});

test("a CSV goes as the body, and where it goes in the address", async () => {
  const file = new Blob(["Name\nAda & Bo"], { type: "text/csv" });
  const into = { table: "t1", columns: ["Name & more"] };
  const route = `POST /api/crm/c1/import?into=${encodeURIComponent(JSON.stringify(into))}`;
  const calls = serve({ [route]: () => json({ imported: {}, duplicates: { groups: [], more: 0 } }, 201) });
  expect((await crmApi.importCsv("c1", into, file)).duplicates.more).toBe(0);
  expect(calls[0].body).toBe(file);
});
