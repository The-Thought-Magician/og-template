import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import TablesPage from "@/app/tables/page";
import { Automations } from "@/components/automations/automations";
import { type Place } from "@/lib/automations";
import { config, json, open } from "./server";

const books = { "GET /api/teams/t1/books": () => json([]), "GET /api/teams/t1/book-templates": () => json({ ours: [], team: [] }), "GET /api/ai/usage?team=t1": () => json({ limit: 10, left: 7 }) };
const on = (ai: boolean) => ({ "GET /api/config": () => json({ ...config, tables: true, ai }) });

test("Import a CSV file opens in a panel from the page head, and closes with its Close button", async () => {
  open(<TablesPage />, { ...on(false), ...books, "GET /api/teams": () => json([{ id: "t1", name: "Crew", role: "member", pro: false }]) });
  await userEvent.click(await screen.findByRole("button", { name: "Import a CSV file" }));
  const panel = await screen.findByRole("dialog", { name: "Import a CSV file" });
  expect(within(panel).getByRole("form", { name: "Import a CSV file" })).toBeInTheDocument();
  await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Import a CSV file" })).toBeNull());
});

test("Describe it opens in a panel from the page head, and closes with its Close button", async () => {
  open(<TablesPage />, { ...on(true), ...books, "GET /api/teams": () => json([{ id: "t1", name: "Crew", role: "member", pro: false }]) });
  await userEvent.click(await screen.findByRole("button", { name: "Describe it" }));
  const panel = await screen.findByRole("dialog", { name: "Describe it" });
  expect(within(panel).getByLabelText("What do you want to track?")).toBeInTheDocument();
  await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Describe it" })).toBeNull());
});

test("the automations are not drawn while automations are off, even when asked to", async () => {
  const place: Place = { kind: "book", id: "i1", role: "owner", people: [], tables: [], lists: [], book: null };
  open(<Automations place={place} />, { "GET /api/config": () => json({ ...config, automations: false }) });
  await waitFor(() => expect(screen.queryByRole("heading", { name: "Automations" })).toBeNull());
});
