import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { Settings } from "@/components/boards/settings";
import { useBoard } from "@/components/boards/use-board";
import type { Board } from "@/lib/api";
import { router } from "./navigation";
import { json, open } from "./server";

// A harness reads the board the way the page does, so that the real changes and their reads run.
function Harness({ role = "member" }: { role?: Board["role"] }) {
  const { board, act, error, news } = useBoard("b1");
  return (
    <>
      <p role="status">{news}</p>
      {error && <p role="alert">{error}</p>}
      {board && <Settings board={{ ...board, role }} act={act} />}
    </>
  );
}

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
  role: "member",
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people: [],
  cards: [],
};

const page = (routes: Parameters<typeof open>[1] = {}, role: Board["role"] = "member") =>
  open(<Harness role={role} />, { "GET /api/boards/b1": () => json(plan), ...routes });

const field = () => screen.findByRole("textbox", { name: "Board name" });
const save = () => screen.getByRole("button", { name: "Save the changes" });

test("shows the board's name and colour as the start of the form", async () => {
  page();
  expect(await field()).toHaveValue("Plan");
  expect(screen.getByRole("combobox", { name: "Colour" })).toHaveValue("blue");
  expect(save()).toBeDisabled();
});

test("Save is off until the name or the colour is changed, and off again when it is put back", async () => {
  page();
  const name = await field();
  await userEvent.type(name, "!");
  expect(save()).toBeEnabled();
  await userEvent.type(name, "{Backspace}");
  expect(save()).toBeDisabled();
});

test("saves only the name that was changed, says so, and shows the name the board now has", async () => {
  const calls = page({ "POST /api/boards/b1": none, "GET /api/boards/b1": [() => json(plan), () => json({ ...plan, title: "Plan two" })] });
  const name = await field();
  await userEvent.clear(name);
  await userEvent.type(name, "Plan two");
  await userEvent.click(save());
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the board.");
  expect(calls.filter((call) => call.route === "POST /api/boards/b1")[0].body).toEqual({ title: "Plan two" });
  expect(await field()).toHaveValue("Plan two");
});

test("saves only the colour that was changed", async () => {
  const calls = page({ "POST /api/boards/b1": none });
  await userEvent.selectOptions(await screen.findByRole("combobox", { name: "Colour" }), "green");
  await userEvent.click(save());
  expect(await screen.findByRole("status")).toHaveTextContent("Saved the board.");
  expect(calls.filter((call) => call.route === "POST /api/boards/b1")[0].body).toEqual({ colour: "green" });
});

test("a save that fails says why, and keeps what was typed", async () => {
  page({ "POST /api/boards/b1": refused(422, "The name is too long.") });
  const name = await field();
  await userEvent.clear(name);
  await userEvent.type(name, "Mine");
  await userEvent.click(save());
  expect(await screen.findByRole("alert")).toHaveTextContent("The name is too long.");
  expect(name).toHaveValue("Mine");
});

test("a newer reading of the board does not replace a name that is being typed", async () => {
  page({
    "POST /api/boards/b1": none,
    "GET /api/boards/b1": [() => json(plan), () => json({ ...plan, archived: true, title: "Theirs" })],
  });
  const name = await field();
  await userEvent.clear(name);
  await userEvent.type(name, "Mine");
  await userEvent.click(screen.getByRole("button", { name: "Archive the board" }));
  expect(await screen.findByRole("button", { name: "Bring back the board" })).toBeInTheDocument();
  expect(name).toHaveValue("Mine");
});

test("archives the board, says so, and then offers to bring it back", async () => {
  const calls = page({
    "POST /api/boards/b1": none,
    "GET /api/boards/b1": [() => json(plan), () => json({ ...plan, archived: true })],
  });
  await userEvent.click(await screen.findByRole("button", { name: "Archive the board" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Archived the board.");
  expect(calls.filter((call) => call.route === "POST /api/boards/b1")[0].body).toEqual({ archived: true });
  expect(await screen.findByRole("button", { name: "Bring back the board" })).toBeInTheDocument();
});

test("archiving that fails says why, and the board stays as it was", async () => {
  page({ "POST /api/boards/b1": refused(500, "Try again later.") });
  await userEvent.click(await screen.findByRole("button", { name: "Archive the board" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
  expect(screen.getByRole("button", { name: "Archive the board" })).toBeInTheDocument();
});

test("brings the board back, and says why it cannot when the free plan is full", async () => {
  const archived = { ...plan, archived: true };
  const calls = page({
    "GET /api/boards/b1": () => json(archived),
    "POST /api/boards/b1": refused(409, "A free team holds 10 boards. Upgrade to Pro, or archive a board."),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Bring back the board" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A free team holds 10 boards.");
  expect(calls.filter((call) => call.route === "POST /api/boards/b1")[0].body).toEqual({ archived: false });
});

test("an owner deletes the board after asking, and goes to the boards page", async () => {
  const calls = page({ "DELETE /api/boards/b1": none }, "owner");
  await userEvent.click(await screen.findByRole("button", { name: "Delete the board" }));
  expect(screen.getByText("Delete this board and everything on it for good? This cannot be undone.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(router.push).toHaveBeenCalledWith("/boards");
  expect(calls.filter((call) => call.route === "DELETE /api/boards/b1")).toHaveLength(1);
});

test("keeping the board sends nothing", async () => {
  const calls = page({}, "owner");
  await userEvent.click(await screen.findByRole("button", { name: "Delete the board" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
  expect(screen.getByRole("button", { name: "Delete the board" })).toBeInTheDocument();
  expect(calls.filter((call) => call.route.startsWith("DELETE"))).toHaveLength(0);
  expect(router.push).not.toHaveBeenCalled();
});

test("a delete that fails says why, and the board stays", async () => {
  page({ "DELETE /api/boards/b1": refused(500, "Try again later.") }, "owner");
  await userEvent.click(await screen.findByRole("button", { name: "Delete the board" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
  expect(router.push).not.toHaveBeenCalled();
});

test("a member sees no delete control", async () => {
  page();
  await field();
  expect(screen.queryByRole("button", { name: "Delete the board" })).toBeNull();
});

test("a viewer reads the name and colour, and has no control that changes them", async () => {
  page({}, "viewer");
  expect(await screen.findByText("The name is Plan. The colour is blue. Only members change these settings.")).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "Board name" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Archive the board" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Delete the board" })).toBeNull();
});
