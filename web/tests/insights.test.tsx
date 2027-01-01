import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import Insights from "@/app/insights/page";
import { router } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut } from "./server";

const field = (name: string, label: string) => ({ name, label, placeholder: `Example ${label}` });
const books = {
  id: "books",
  name: "Books",
  description: "Reports on a book.",
  fields: [field("title", "Title"), field("author", "Author")],
  suggestions: [],
  notice: "Book data may be old.",
};
const films = { id: "films", name: "Films", description: "Reports on a film.", fields: [field("film", "Film")], suggestions: [], notice: null };
const past = [{ id: "i9", source: "books", title: "Dune report", created_at: "2026-05-01T10:00:00Z" }];

// The form is made in a panel, which the New insight button opens once the page has loaded.
const start = async () => userEvent.click(await screen.findByRole("button", { name: "New insight" }));

function show(sources: object[], routes = {}, list: object[] = past) {
  return open(<Insights />, {
    "GET /api/insights/sources": () => json(sources),
    "GET /api/insights": () => json(list),
    ...routes,
  });
}

test("sends a signed out visitor to log in", async () => {
  open(<Insights />, { "GET /api/auth/me": signedOut });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

test.each([
  ["in", {}],
  ["out", { "GET /api/auth/me": signedOut }],
])("does not exist when insights are off, signed %s", async (_name, routes) => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  open(
    <Boundary>
      <Insights />
    </Boundary>,
    { ...routes, "GET /api/config": () => json({ ...config, insights: false }) },
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  expect(router.replace).not.toHaveBeenCalled();
});

test("lists past insights", async () => {
  show([books]);
  expect(await screen.findByRole("link", { name: /Dune report/ })).toHaveAttribute("href", "/insights/i9");
  expect(document.title).toBe("Insights · Acme");
});

test("says when there is nothing yet", async () => {
  show([], {}, []);
  expect(await screen.findByText("No insights yet. Your reports will be listed here.")).toBeInTheDocument();
  await start();
  expect(screen.getByText("No sources are available.")).toBeInTheDocument();
});

test("shows why the page could not load", async () => {
  show([books], { "GET /api/insights": () => json({ detail: "The database is down." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("The database is down.");
});

test("builds the form from the source and opens the new insight", async () => {
  let finish!: (response: Response) => void;
  const calls = show([books], { "POST /api/insights": () => new Promise<Response>((resolve) => (finish = resolve)) });
  await start();
  expect(await screen.findByText("Book data may be old.")).toBeInTheDocument();
  expect(screen.queryByLabelText("Source")).not.toBeInTheDocument();
  expect(screen.getByLabelText("Title")).toHaveAttribute("placeholder", "Example Title");
  await userEvent.type(screen.getByLabelText("Title"), "Dune");
  await userEvent.type(screen.getByLabelText("Author"), "Herbert");
  await userEvent.click(screen.getByRole("button", { name: "Get insight" }));
  expect(screen.getByRole("button", { name: "Working" })).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("This can take a minute.");
  finish(json({ id: "i2" }, 201));
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/insights/i2"));
  expect(calls.at(-1)?.body).toEqual({ source: "books", params: { title: "Dune", author: "Herbert" } });
});

test("switches the form when another source is picked", async () => {
  const calls = show([books, films], { "POST /api/insights": () => json({ id: "i3" }, 201) });
  await start();
  await userEvent.type(await screen.findByLabelText("Title"), "Dune");
  await userEvent.selectOptions(screen.getByLabelText("Source"), "Films");
  expect(screen.queryByLabelText("Title")).not.toBeInTheDocument();
  expect(screen.queryByText("Book data may be old.")).not.toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("Film"), "Alien");
  await userEvent.click(screen.getByRole("button", { name: "Get insight" }));
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/insights/i3"));
  expect(calls.at(-1)?.body).toEqual({ source: "films", params: { film: "Alien" } });
});

test("keeps the typed values when the request fails", async () => {
  show([films], { "POST /api/insights": () => json({ detail: "You reached today's limit." }, 429) });
  await start();
  await userEvent.type(await screen.findByLabelText("Film"), "Alien");
  await userEvent.click(screen.getByRole("button", { name: "Get insight" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("You reached today's limit.");
  expect(screen.getByLabelText("Film")).toHaveValue("Alien");
  expect(screen.getByRole("button", { name: "Get insight" })).toBeEnabled();
});

test("does not pull the user back after they left the page", async () => {
  let finish!: (response: Response) => void;
  show([films], { "POST /api/insights": () => new Promise<Response>((resolve) => (finish = resolve)) });
  await start();
  await userEvent.type(await screen.findByLabelText("Film"), "Alien");
  await userEvent.click(screen.getByRole("button", { name: "Get insight" }));
  cleanup();
  finish(json({ id: "i4" }, 201));
  await new Promise((resolve) => setTimeout(resolve));
  expect(router.push).not.toHaveBeenCalled();
});

test("the New insight panel closes with its Close button", async () => {
  show([books]);
  await start();
  expect(await screen.findByRole("dialog", { name: "New insight" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "New insight" })).not.toBeInTheDocument());
});

