import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test } from "vitest";
import Shared from "@/app/shared/page";
import SharedLayout, { metadata } from "@/app/shared/layout";
import { router } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut } from "./server";

const link = "#token=test-token";
const on = () => json({ ...config, boards: true });
const refused = (status: number, detail: string) => () => json({ detail }, status);
const dead = "This link does not work. It may have been switched off.";

const shared = {
  title: "Launch",
  colour: "green",
  lists: [
    { id: "l1", title: "To do" },
    { id: "l2", title: "Done" },
  ],
  labels: [{ id: "lb1", name: "Urgent", colour: "red" }],
  cards: [
    {
      id: "c1",
      list_id: "l1",
      title: "Write the plan",
      description: "Line one\nLine two",
      due_at: "2026-12-30T10:00:00Z",
      due_done: false,
      label_ids: ["lb1"],
      people: ["Ada", "Bo"],
      checklists: [{ title: "Steps", items: [{ text: "Draft", done: true }, { text: "Review", done: false }] }],
      comments: [{ name: "Former member", text: "Looks good", created_at: "2026-12-29T09:00:00Z" }],
      links: [
        { name: "Design notes", url: "https://docs.example.test/design" },
        { name: "Odd", url: "javascript:alert(1)" },
      ],
      files: 2,
    },
    { id: "c2", list_id: "l2", title: "Ship it", description: "", due_at: null, due_done: false, label_ids: [], people: [], checklists: [], comments: [], links: [], files: 0 },
    { id: "c3", list_id: "l2", title: "Test it", description: "", due_at: "2026-12-28T10:00:00Z", due_done: true, label_ids: [], people: [], checklists: [], comments: [], links: [], files: 1 },
  ],
};

beforeEach(() => {
  window.history.replaceState(null, "", "/shared");
  sessionStorage.clear();
});

test("is not there while boards are off", async () => {
  open(
    <Boundary>
      <Shared />
    </Boundary>,
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("reads the token from the fragment, posts it, and keeps it out of the address and storage", async () => {
  window.history.replaceState(null, "", `/shared${link}`);
  const calls = open(<Shared />, { "GET /api/config": on, "GET /api/auth/me": signedOut, "POST /api/shared": () => json(shared) });
  expect(await screen.findByRole("heading", { name: "Launch" })).toBeInTheDocument();
  expect(calls.at(-1)).toMatchObject({ route: "POST /api/shared", body: { token: "test-token" } });
  expect(calls.map((call) => call.route).filter((route) => route.includes("/api/teams"))).toEqual([]);
  await waitFor(() => expect(window.location.hash).toBe(""));
  expect(sessionStorage.length).toBe(0);
  expect(router.replace).not.toHaveBeenCalled();
  expect(document.title).toBe("Shared board · Acme");
});

test("without a token it says the link does not work and asks for nothing", async () => {
  const calls = open(<Shared />, { "GET /api/config": on, "GET /api/auth/me": signedOut });
  expect(await screen.findByRole("alert")).toHaveTextContent(dead);
  expect(calls.map((call) => call.route)).not.toContain("POST /api/shared");
});

test.each([
  [404, dead],
  [422, dead],
  [500, "Something went wrong. Try again."],
])("a %i answer shows its sentence as an alert", async (status, sentence) => {
  window.history.replaceState(null, "", `/shared${link}`);
  open(<Shared />, { "GET /api/config": on, "GET /api/auth/me": signedOut, "POST /api/shared": refused(status, sentence) });
  expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
});

test("a card opens in a dialog with its parts, and Close gives the focus back to its title", async () => {
  window.history.replaceState(null, "", `/shared${link}`);
  open(<Shared />, { "GET /api/config": on, "GET /api/auth/me": signedOut, "POST /api/shared": () => json(shared) });
  const title = await screen.findByRole("button", { name: "Write the plan" });
  await userEvent.click(title);
  const dialog = await screen.findByRole("dialog", { name: "Write the plan" });
  expect(dialog).toHaveTextContent("Line one");
  expect(dialog).toHaveTextContent("Urgent");
  expect(dialog).toHaveTextContent("Ada and Bo");
  expect(dialog).toHaveTextContent("Draft");
  expect(dialog).toHaveTextContent("Looks good");
  expect(dialog).toHaveTextContent("Former member");
  expect(dialog).toHaveTextContent("2 files");
  expect(screen.getByRole("link", { name: "Design notes" })).toHaveAttribute("rel", "noopener noreferrer");
  expect(screen.getByRole("checkbox", { name: "Draft" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Review" })).not.toBeChecked();
  expect(screen.getByText("Odd")).not.toHaveAttribute("href");
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(title).toHaveFocus();
});

test("a card with nothing to show has no empty sections", async () => {
  window.history.replaceState(null, "", `/shared${link}`);
  open(<Shared />, { "GET /api/config": on, "GET /api/auth/me": signedOut, "POST /api/shared": () => json(shared) });
  await userEvent.click(await screen.findByRole("button", { name: "Ship it" }));
  const dialog = await screen.findByRole("dialog", { name: "Ship it" });
  expect(dialog).not.toHaveTextContent("Checklist");
  expect(dialog).not.toHaveTextContent("files");
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a finished card shows Done and one file, and a click on the backdrop closes it", async () => {
  window.history.replaceState(null, "", `/shared${link}`);
  open(<Shared />, { "GET /api/config": on, "GET /api/auth/me": signedOut, "POST /api/shared": () => json(shared) });
  await userEvent.click(await screen.findByRole("button", { name: "Test it" }));
  const dialog = await screen.findByRole("dialog", { name: "Test it" });
  expect(dialog).toHaveTextContent("Done:");
  expect(dialog).toHaveTextContent("1 file");
  expect(dialog).not.toHaveTextContent("1 files");
  await userEvent.click(dialog);
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("the layout keeps a shared page out of search and hides the referrer", () => {
  render(<SharedLayout>{<p>inside</p>}</SharedLayout>);
  expect(screen.getByText("inside")).toBeInTheDocument();
  expect(metadata.robots).toEqual({ index: false, follow: false });
  expect(metadata.referrer).toBe("no-referrer");
});

test("a public board never listens for or sends presence, even to someone signed in", async () => {
  window.history.replaceState(null, "", `/shared${link}`);
  const calls = open(<Shared />, { "GET /api/config": () => json({ ...config, boards: true, realtime: true }), "POST /api/shared": () => json(shared) });
  expect(await screen.findByText("Write the plan")).toBeInTheDocument();
  expect(calls.map((call) => call.route)).not.toContain("GET /api/realtime");
  expect(calls.map((call) => call.route)).not.toContain("POST /api/presence");
});
