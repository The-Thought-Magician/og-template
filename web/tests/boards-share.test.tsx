import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Settings } from "@/components/boards/settings";
import { useBoard } from "@/components/boards/use-board";
import type { Board } from "@/lib/api";
import { json, open } from "./server";

// A harness reads the board the way the page does, so that the real changes and their reads run.
function Harness({ role = "owner" }: { role?: Board["role"] }) {
  const { board, act, error, news } = useBoard("b1");
  return (
    <>
      <p role="status">{news}</p>
      {error && <p role="alert">{error}</p>}
      {board && <Settings board={{ ...board, role }} act={act} />}
    </>
  );
}

afterEach(() => vi.restoreAllMocks());

const none = () => new Response(null, { status: 204 });
const refused = (status: number, detail: string) => () => json({ detail }, status);

const plan: Board = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "owner",
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people: [],
  cards: [],
};

const link = "https://app.example.test/shared#token=test-token";

const page = (routes: Parameters<typeof open>[1] = {}, role: Board["role"] = "owner") =>
  open(<Harness role={role} />, { "GET /api/boards/b1": () => json(plan), ...routes });

test("an owner sees the view-only link part with what it does", async () => {
  page();
  expect(await screen.findByRole("region", { name: "View-only link" })).toBeInTheDocument();
  expect(screen.getByText("Anyone with the link can read this board without signing in. They see names, never email addresses.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Make the link" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Stop sharing" })).toBeNull();
});

test("making the link shows it once in a read-only field, then reads the board again", async () => {
  const calls = page({
    "POST /api/boards/b1/share": () => json({ link }, 201),
    "GET /api/boards/b1": [() => json(plan), () => json({ ...plan, shared: true })],
  });
  await userEvent.click(await screen.findByRole("button", { name: "Make the link" }));
  const field = await screen.findByRole("textbox", { name: "Link to this board" });
  expect(field).toHaveValue(link);
  expect(field).toHaveAttribute("readonly");
  await userEvent.click(field);
  expect(field).toHaveFocus();
  expect(screen.getByText("The link is shown only now.")).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Made the link.");
  expect(calls.map((call) => call.route)).toContain("POST /api/boards/b1/share");
  expect(await screen.findByRole("button", { name: "Stop sharing" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Make a new link" })).toBeInTheDocument();
  expect(screen.getByText("The old link stops working.")).toBeInTheDocument();
});

test("copying the link writes it to the clipboard and says so", async () => {
  const person = userEvent.setup();
  const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  page({ "POST /api/boards/b1/share": () => json({ link }, 201), "GET /api/boards/b1": () => json(plan) });
  await person.click(await screen.findByRole("button", { name: "Make the link" }));
  await person.click(await screen.findByRole("button", { name: "Copy the link" }));
  expect(writeText).toHaveBeenCalledWith(link);
  expect(await screen.findByText("Copied.")).toBeInTheDocument();
});

test("a copy the browser refuses says how to copy it by hand", async () => {
  const person = userEvent.setup();
  vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("no"));
  page({ "POST /api/boards/b1/share": () => json({ link }, 201), "GET /api/boards/b1": () => json(plan) });
  await person.click(await screen.findByRole("button", { name: "Make the link" }));
  await person.click(await screen.findByRole("button", { name: "Copy the link" }));
  expect(await screen.findByText("Could not copy. Select the link and copy it yourself.")).toBeInTheDocument();
});

test("when a link is on, making a new one says the old one stops working", async () => {
  page({
    "GET /api/boards/b1": () => json({ ...plan, shared: true }),
    "POST /api/boards/b1/share": () => json({ link }, 201),
  });
  expect(await screen.findByText("The link is on. Its address is not shown again.")).toBeInTheDocument();
  await userEvent.click(await screen.findByRole("button", { name: "Make a new link" }));
  expect(await screen.findByRole("textbox", { name: "Link to this board" })).toHaveValue(link);
  expect(screen.getByRole("status")).toHaveTextContent("Made a new link. The old one no longer works.");
});

test("stopping asks first, then switches the link off and forgets the shown one", async () => {
  const calls = page({
    "GET /api/boards/b1": () => json({ ...plan, shared: true }),
    "POST /api/boards/b1/share": () => json({ link }, 201),
    "DELETE /api/boards/b1/share": none,
  });
  await userEvent.click(await screen.findByRole("button", { name: "Make a new link" }));
  await screen.findByRole("textbox", { name: "Link to this board" });
  await userEvent.click(screen.getByRole("button", { name: "Stop sharing" }));
  expect(screen.getByText("Stop sharing this board? Its link stops working.")).toBeInTheDocument();
  expect(calls.map((call) => call.route)).not.toContain("DELETE /api/boards/b1/share");
  await userEvent.click(screen.getByRole("button", { name: "Yes, stop" }));
  await waitFor(() => expect(calls.map((call) => call.route)).toContain("DELETE /api/boards/b1/share"));
  expect(await screen.findByRole("status")).toHaveTextContent("Stopped sharing the board.");
  expect(screen.queryByRole("textbox", { name: "Link to this board" })).toBeNull();
});

test("keeping the link on answers the question with no change", async () => {
  const calls = page({ "GET /api/boards/b1": () => json({ ...plan, shared: true }) });
  await userEvent.click(await screen.findByRole("button", { name: "Stop sharing" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep sharing" }));
  expect(calls.map((call) => call.route)).not.toContain("DELETE /api/boards/b1/share");
  expect(screen.getByRole("button", { name: "Stop sharing" })).toBeInTheDocument();
});

test("a refused make says why and shows no link", async () => {
  page({ "POST /api/boards/b1/share": refused(409, "A template cannot be shared.") });
  await userEvent.click(await screen.findByRole("button", { name: "Make the link" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A template cannot be shared.");
  expect(screen.queryByRole("textbox", { name: "Link to this board" })).toBeNull();
});

test("a member and a viewer get no link part", async () => {
  page({}, "member");
  expect(await screen.findByRole("button", { name: "Save the changes" })).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "View-only link" })).toBeNull();
});

test("a template gets no link part even for an owner", async () => {
  page({ "GET /api/boards/b1": () => json({ ...plan, template: true }) });
  expect(await screen.findByRole("button", { name: "Save the changes" })).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "View-only link" })).toBeNull();
});

test("a refused stop says why and keeps the link on", async () => {
  page({
    "GET /api/boards/b1": () => json({ ...plan, shared: true }),
    "DELETE /api/boards/b1/share": refused(404, "This board has no link."),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Stop sharing" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, stop" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This board has no link.");
  expect(screen.getByRole("button", { name: "Stop sharing" })).toBeInTheDocument();
});
