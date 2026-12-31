import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { Settings } from "@/components/boards/settings";
import { useBoard } from "@/components/boards/use-board";
import type { Board } from "@/lib/api";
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

test("saves the board as a template and says so", async () => {
  const calls = page({ "POST /api/boards/b1/template": () => json({ ...plan, id: "b7" }, 201) });
  await userEvent.click(await screen.findByRole("button", { name: "Save as a template" }));
  expect(calls.filter((call) => call.route === "POST /api/boards/b1/template")).toHaveLength(1);
  expect(await screen.findByRole("status")).toHaveTextContent("Saved a template of the board.");
});

test("the save button is off while the copy is made, so two clicks make one template", async () => {
  let send!: (response: Response) => void;
  const held = new Promise<Response>((resolve) => {
    send = resolve;
  });
  const calls = page({ "POST /api/boards/b1/template": () => held });
  const save = await screen.findByRole("button", { name: "Save as a template" });
  await userEvent.click(save);
  expect(save).toBeDisabled();
  await userEvent.click(save);
  await act(async () => send(json({ ...plan, id: "b7" }, 201)));
  expect(await screen.findByRole("status")).toHaveTextContent("Saved a template of the board.");
  expect(calls.filter((call) => call.route === "POST /api/boards/b1/template")).toHaveLength(1);
});

test("says what a template does not copy", async () => {
  page();
  expect(await screen.findByText("People, due dates, comments and files are not copied.")).toBeInTheDocument();
});

test("shows why the board could not be saved as a template", async () => {
  page({ "POST /api/boards/b1/template": refused(409, "Your team has 50 templates already.") });
  await userEvent.click(await screen.findByRole("button", { name: "Save as a template" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Your team has 50 templates already.");
});

test("a viewer sees no way to save a template", async () => {
  page({}, "viewer");
  await screen.findByText(/Only members change these settings/);
  expect(screen.queryByRole("button", { name: "Save as a template" })).toBeNull();
});
