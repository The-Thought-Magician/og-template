import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import BoardPage from "@/app/boards/[id]/page";
import type { Automation, Board } from "@/lib/api";
import { url } from "./navigation";

/** Opens the panel that makes an automation, and gives back its form. */
async function makeForm() {
  await userEvent.click(await screen.findByRole("button", { name: "New automation" }));
  return screen.findByRole("form", { name: "Make an automation" });
}
import { config, json, open } from "./server";

const board: Board = {
  id: "i1",
  title: "Work",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role: "member",
  template: false,
  shared: false,
  lists: [{ id: "l1", title: "Todo" }],
  labels: [],
  people: [{ user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" }],
  cards: [],
};
const on = (over: Record<string, unknown> = {}) => ({ "GET /api/config": () => json({ ...config, boards: true, automations: true, ...over }) });

test("the board's automations are a view that makes a card-made automation", async () => {
  url.search = "view=automations";
  const made: Automation = {
    id: "a1",
    title: "Tell Ada",
    book_id: null,
    board_id: "i1",
    turned_on: false,
    test: true,
    trigger: { kind: "card_made" },
    conditions: null,
    steps: [{ kind: "notify", user_id: "u1", text: "New card" }],
    failures: 0,
    created_at: "2026-12-31T10:00:00Z",
  };
  const calls = open(<BoardPage />, {
    ...on(),
    "GET /api/boards/i1": () => json(board),
    "GET /api/boards/i1/automations": () => json([]),
    "POST /api/boards/i1/automations": () => json({ ...made, secret: null }),
  });
  expect(await screen.findByRole("link", { name: "Automations" })).toBeInTheDocument();
  expect(await screen.findByText("No automations yet.")).toBeInTheDocument();
  const make = within(await makeForm());
  await userEvent.type(make.getByLabelText("Title"), "Tell Ada");
  await userEvent.click(make.getByRole("button", { name: "Add a step" }));
  await userEvent.selectOptions(make.getByLabelText("Kind of step"), "notify");
  await userEvent.type(make.getByLabelText("Message"), "New card");
  await userEvent.click(make.getByRole("button", { name: "Make the automation" }));
  await waitFor(() =>
    expect(calls.find((call) => call.route === "POST /api/boards/i1/automations")?.body).toEqual({
      title: "Tell Ada",
      trigger: { kind: "card_made" },
      conditions: null,
      steps: [{ kind: "notify", user_id: "u1", text: "New card" }],
    }),
  );
  expect(await screen.findByText("Made Tell Ada. It is in test mode.")).toBeInTheDocument();
});

test("the make panel opens from its button, and the describe box is in it", async () => {
  const user = userEvent.setup();
  url.search = "view=automations";
  open(<BoardPage />, {
    ...on({ ai: true }),
    "GET /api/boards/i1": () => json(board),
    "GET /api/boards/i1/automations": () => json([]),
  });
  await user.click(await screen.findByRole("button", { name: "New automation" }));
  expect(screen.getByRole("dialog", { name: "New automation" })).toBeVisible();
  expect(screen.getByText("Describe an automation", { selector: "h3" })).toBeVisible();
  expect(screen.getByRole("form", { name: "Make an automation" })).toBeVisible();
});

test("the make button stays off until the automation has a title and a complete step", async () => {
  url.search = "view=automations";
  open(<BoardPage />, {
    ...on(),
    "GET /api/boards/i1": () => json(board),
    "GET /api/boards/i1/automations": () => json([]),
  });
  const make = within(await makeForm());
  expect(make.getByRole("button", { name: "Make the automation" })).toBeDisabled();
});

test("the automations view is not offered while automations are off", async () => {
  url.search = "";
  open(<BoardPage />, { ...on({ automations: false }), "GET /api/boards/i1": () => json(board) });
  expect(await screen.findByRole("heading", { name: "Work" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Automations" })).toBeNull();
});

test("with automations off the view address shows no automations", async () => {
  url.search = "view=automations";
  open(<BoardPage />, { ...on({ automations: false }), "GET /api/boards/i1": () => json(board) });
  expect(await screen.findByRole("heading", { name: "Work" })).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Automations" })).toBeNull();
});

test("a card moved trigger takes a list, or any list", async () => {
  url.search = "view=automations";
  open(<BoardPage />, { ...on(), "GET /api/boards/i1": () => json(board), "GET /api/boards/i1/automations": () => json([]) });
  const make = within(await makeForm());
  await userEvent.selectOptions(make.getByLabelText("When this happens"), "card_moved");
  await userEvent.selectOptions(make.getByLabelText("List"), "l1");
  expect(make.getByLabelText("List")).toHaveValue("l1");
});
