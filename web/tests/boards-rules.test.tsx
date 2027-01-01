import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { Rules, ruleSentence } from "@/components/boards/rules";
import { useBoard } from "@/components/boards/use-board";
import type { Board, Rule } from "@/lib/api";
import { json, open } from "./server";

// A harness reads the board the way the page does, so that the real changes and their reads run.
function Harness({ viewer = false }: { viewer?: boolean }) {
  const { board, version, act, error, news } = useBoard("b1");
  return (
    <>
      <p role="status">{news}</p>
      {error && <p role="alert">{error}</p>}
      {board && <Rules board={viewer ? { ...board, role: "viewer" } : board} version={version} act={act} />}
    </>
  );
}

// The form for a new rule is in a panel that the "New rule" button opens.
async function openRule() {
  await userEvent.click(await screen.findByRole("button", { name: "New rule" }));
  return screen.findByRole("button", { name: "Make the rule" });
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
  lists: [
    { id: "l1", title: "To do" },
    { id: "l2", title: "Done" },
  ],
  labels: [{ id: "lb1", name: "Bug", colour: "red" }],
  people: [
    { user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" },
    { user_id: "u2", name: null, email: "bo@example.com", role: "member" },
  ],
  cards: [],
};
const shown = plan;
const moved: Rule = { id: "r1", trigger: { kind: "moved", list_id: "l2" }, action: { kind: "tick" } };
const labelled: Rule = { id: "r2", trigger: { kind: "labelled", label_id: "lb1" }, action: { kind: "due_in", days: 3 } };

const page = (routes: Parameters<typeof open>[1] = {}, props: Parameters<typeof Harness>[0] = {}) =>
  open(<Harness {...props} />, {
    "GET /api/boards/b1": () => json(shown),
    "GET /api/boards/b1/rules": () => json([moved, labelled]),
    ...routes,
  });

// Selects by their label, and types into the number field.
async function fill(fields: [string, string][]) {
  for (const [label, value] of fields) {
    const field = screen.getByLabelText(label);
    if (field instanceof HTMLSelectElement) {
      await userEvent.selectOptions(field, value);
    } else {
      await userEvent.clear(field);
      if (value) await userEvent.type(field, value);
    }
  }
}

test("lists the rules as sentences, oldest first, and says once that a rule never starts another", async () => {
  page();
  const items = await screen.findAllByRole("listitem");
  expect(items[0]).toHaveTextContent("When a card is moved to Done, tick all its items.");
  expect(items[1]).toHaveTextContent("When a card gets the label Bug, set the due date in 3 days.");
  expect(screen.getAllByText("A rule never starts another rule.")).toHaveLength(1);
});

test("says there are no rules yet", async () => {
  page({ "GET /api/boards/b1/rules": () => json([]) });
  expect(await screen.findByText("No rules yet.")).toBeInTheDocument();
});

test("says why the rules could not be read", async () => {
  page({ "GET /api/boards/b1/rules": refused(500, "Try again later.") });
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
});

test("a viewer reads the rules and sees no delete button and no form", async () => {
  page({}, { viewer: true });
  expect(await screen.findByText("When a card is moved to Done, tick all its items.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Delete/ })).toBeNull();
  expect(screen.queryByRole("button", { name: "New rule" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Make the rule" })).toBeNull();
});

test("Close shuts the new rule panel without a rule, and the focus goes back to its button", async () => {
  page();
  const opener = await screen.findByRole("button", { name: "New rule" });
  await userEvent.click(opener);
  await userEvent.click(await screen.findByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Make the rule" })).toBeNull());
  expect(opener).toHaveFocus();
});

test("Delete removes the rule, says so, reads the rules again and keeps the focus on the heading", async () => {
  const calls = page({
    "DELETE /api/rules/r1": none,
    "GET /api/boards/b1/rules": [() => json([moved, labelled]), () => json([labelled])],
  });
  await userEvent.click(await screen.findByRole("button", { name: "Delete rule: When a card is moved to Done, tick all its items." }));
  expect(await screen.findByText("Deleted the rule.")).toBeInTheDocument();
  await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/boards/b1/rules")).toHaveLength(2));
  expect(screen.queryByText("When a card is moved to Done, tick all its items.")).toBeNull();
  expect(screen.getByRole("heading", { name: "Rules" })).toHaveFocus();
});

test("says why a rule could not be deleted, and the focus stays where it was", async () => {
  page({ "DELETE /api/rules/r1": refused(403, "Only a member can change rules.") });
  await userEvent.click(await screen.findByRole("button", { name: "Delete rule: When a card is moved to Done, tick all its items." }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Only a member can change rules.");
  expect(screen.getByRole("heading", { name: "Rules" })).not.toHaveFocus();
});

test("the make button stays off until the choices that the rule needs are made", async () => {
  page();
  const make = await openRule();
  expect(make).toBeDisabled();
  await fill([
    ["When", "a card is moved to"],
    ["List", "Done"],
  ]);
  expect(make).toBeDisabled();
  await fill([["Then", "tick all its items"]]);
  expect(make).toBeEnabled();
});

const makes: [string, [string, string][], unknown, unknown][] = [
  [
    "a card is made in a list, and a person is assigned",
    [
      ["When", "a card is created in"],
      ["List", "To do"],
      ["Then", "assign"],
      ["Person", "Ada"],
    ],
    { kind: "created", list_id: "l1" },
    { kind: "assign", user_id: "u1" },
  ],
  [
    "a card gets a label when it is moved",
    [
      ["When", "a card is moved to"],
      ["List", "Done"],
      ["Then", "add the label"],
      ["Which label", "Bug"],
    ],
    { kind: "moved", list_id: "l2" },
    { kind: "label", with_label_id: "lb1" },
  ],
  [
    "a label is removed when it is put on a card",
    [
      ["When", "a card gets the label"],
      ["Label", "Bug"],
      ["Then", "remove the label"],
      ["Which label", "Bug"],
    ],
    { kind: "labelled", label_id: "lb1" },
    { kind: "unlabel", with_label_id: "lb1" },
  ],
  ["every item is ticked when the checklists are done anywhere", [["When", "a card's checklists are all done"], ["Then", "tick all its items"]], { kind: "checklists_done", list_id: null }, { kind: "tick" }],
  [
    "a card is archived when its checklists are done in a list",
    [
      ["When", "a card's checklists are all done"],
      ["List", "Done"],
      ["Then", "archive it"],
    ],
    { kind: "checklists_done", list_id: "l2" },
    { kind: "archive" },
  ],
  [
    "a card moves to a list",
    [
      ["When", "a card is created in"],
      ["List", "To do"],
      ["Then", "move it to"],
      ["Move to", "Done"],
    ],
    { kind: "created", list_id: "l1" },
    { kind: "move", to_list_id: "l2" },
  ],
  [
    "a due date is marked done",
    [
      ["When", "a card is moved to"],
      ["List", "Done"],
      ["Then", "mark the due date done"],
    ],
    { kind: "moved", list_id: "l2" },
    { kind: "done" },
  ],
  [
    "a due date is set in days",
    [
      ["When", "a card is moved to"],
      ["List", "Done"],
      ["Then", "set the due date"],
      ["Days from now", "3"],
    ],
    { kind: "moved", list_id: "l2" },
    { kind: "due_in", days: 3 },
  ],
];

test.each(makes)("a member makes a rule that %s", async (_, fields, trigger, action) => {
  const calls = page({ "POST /api/boards/b1/rules": () => json({ id: "r3" }, 201) });
  await openRule();
  await fill(fields);
  await userEvent.click(screen.getByRole("button", { name: "Make the rule" }));
  expect(await screen.findByText("Made the rule.")).toBeInTheDocument();
  expect(calls.filter((call) => call.route === "POST /api/boards/b1/rules")[0].body).toEqual({ trigger, action });
  // The panel shuts once the rule is made, so the form is not left open.
  expect(screen.queryByRole("button", { name: "Make the rule" })).toBeNull();
});

test("the form is emptied once a rule is made", async () => {
  page({ "POST /api/boards/b1/rules": () => json({ id: "r3" }, 201) });
  await openRule();
  await fill([
    ["When", "a card is moved to"],
    ["List", "Done"],
    ["Then", "tick all its items"],
  ]);
  await userEvent.click(screen.getByRole("button", { name: "Make the rule" }));
  expect(await screen.findByText("Made the rule.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Make the rule" })).toBeNull();
  await openRule();
  expect(screen.getByLabelText("When")).toHaveValue("");
  expect(screen.getByRole("button", { name: "Make the rule" })).toBeDisabled();
});

test("the form keeps its choices when a rule could not be made", async () => {
  page({ "POST /api/boards/b1/rules": refused(409, "A board has at most 50 rules.") });
  await openRule();
  await fill([
    ["When", "a card is moved to"],
    ["List", "Done"],
    ["Then", "tick all its items"],
  ]);
  await userEvent.click(screen.getByRole("button", { name: "Make the rule" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A board has at most 50 rules.");
  expect(screen.getByLabelText("When")).toHaveValue("moved");
  expect(screen.getByRole("button", { name: "Make the rule" })).toBeEnabled();
});

test("the make button is off while the rule is sent, so one click makes one rule", async () => {
  let send!: (response: Response) => void;
  const held = new Promise<Response>((resolve) => {
    send = resolve;
  });
  const calls = page({ "POST /api/boards/b1/rules": () => held });
  await openRule();
  await fill([
    ["When", "a card is moved to"],
    ["List", "Done"],
    ["Then", "tick all its items"],
  ]);
  const make = screen.getByRole("button", { name: "Make the rule" });
  await userEvent.click(make);
  expect(make).toBeDisabled();
  await userEvent.click(make);
  await act(async () => send(json({ id: "r3" }, 201)));
  expect(await screen.findByText("Made the rule.")).toBeInTheDocument();
  expect(calls.filter((call) => call.route === "POST /api/boards/b1/rules")).toHaveLength(1);
});

// The first reading is held back, a change makes the board read again, and then the old answer arrives.
async function lateAnswer(answer: (send: (response: Response) => void) => void) {
  let send!: (response: Response) => void;
  const held = new Promise<Response>((resolve) => {
    send = resolve;
  });
  const calls = page({
    "POST /api/boards/b1/rules": () => json({ id: "r3" }, 201),
    "GET /api/boards/b1/rules": [() => held, () => json([labelled])],
  });
  await openRule();
  await fill([
    ["When", "a card gets the label"],
    ["Label", "Bug"],
    ["Then", "tick all its items"],
  ]);
  await userEvent.click(screen.getByRole("button", { name: "Make the rule" }));
  await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/boards/b1/rules")).toHaveLength(2));
  await screen.findByText("When a card gets the label Bug, set the due date in 3 days.");
  await act(async () => answer(send));
}

test("a rules reading that comes late does not replace the newer one", async () => {
  await lateAnswer((send) => send(json([moved])));
  expect(screen.queryByText("When a card is moved to Done, tick all its items.")).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a rules error that comes late does not show over the newer rules", async () => {
  await lateAnswer((send) => send(json({ detail: "Try again later." }, 500)));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("When a card gets the label Bug, set the due date in 3 days.")).toBeInTheDocument();
});

test("says why a rule could not be made, such as a board with 50 rules", async () => {
  page({ "POST /api/boards/b1/rules": refused(409, "A board has at most 50 rules.") });
  await openRule();
  await fill([
    ["When", "a card is moved to"],
    ["List", "Done"],
    ["Then", "tick all its items"],
  ]);
  await userEvent.click(screen.getByRole("button", { name: "Make the rule" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A board has at most 50 rules.");
});

test.each(["", "-1", "1.5", "366"])("the days are off for %s", async (days) => {
  page();
  await openRule();
  await fill([
    ["When", "a card is moved to"],
    ["List", "Done"],
    ["Then", "set the due date"],
    ["Days from now", days],
  ]);
  expect(screen.getByRole("button", { name: "Make the rule" })).toBeDisabled();
});

test("a day from 0 to 365 is allowed", async () => {
  page();
  await openRule();
  await fill([
    ["When", "a card is moved to"],
    ["List", "Done"],
    ["Then", "set the due date"],
    ["Days from now", "365"],
  ]);
  expect(screen.getByRole("button", { name: "Make the rule" })).toBeEnabled();
});

test("a checklist rule shows its list as optional, and a due date rule shows days only", async () => {
  page();
  await openRule();
  await fill([["When", "a card's checklists are all done"]]);
  expect(screen.getByRole("option", { name: "Any list" })).toBeInTheDocument();
  await fill([["Then", "set the due date"]]);
  expect(screen.getByLabelText("Days from now")).toHaveValue(1);
  expect(screen.queryByLabelText("Person")).toBeNull();
  await fill([["Then", "assign"]]);
  expect(screen.queryByLabelText("Days from now")).toBeNull();
  expect(screen.getByLabelText("Person")).toBeInTheDocument();
});

test("a viewer's board does not show the form to make a rule", async () => {
  page({}, { viewer: true });
  await screen.findByText("When a card is moved to Done, tick all its items.");
  expect(screen.queryByLabelText("When")).toBeNull();
});

test.each([
  [{ kind: "moved", list_id: "l2" }, { kind: "tick" }, "When a card is moved to Done, tick all its items."],
  [{ kind: "labelled", label_id: "lb1" }, { kind: "due_in", days: 3 }, "When a card gets the label Bug, set the due date in 3 days."],
  [{ kind: "labelled", label_id: "lb1" }, { kind: "due_in", days: 1 }, "When a card gets the label Bug, set the due date in 1 day."],
  [{ kind: "labelled", label_id: "lb1" }, { kind: "due_in", days: 0 }, "When a card gets the label Bug, set the due date to today."],
  [{ kind: "created", list_id: "l1" }, { kind: "move", to_list_id: "l2" }, "When a card is created in To do, move it to Done."],
  [{ kind: "moved", list_id: "gone" }, { kind: "archive" }, "When a card is moved to an archived list, archive it."],
  [{ kind: "checklists_done", list_id: null }, { kind: "label", with_label_id: "lb1" }, "When a card's checklists are all done, add the label Bug."],
  [{ kind: "checklists_done", list_id: "l2" }, { kind: "unlabel", with_label_id: "lb1" }, "When a card's checklists are all done in Done, remove the label Bug."],
  [{ kind: "checklists_done", list_id: null }, { kind: "assign", user_id: "u2" }, "When a card's checklists are all done, assign bo@example.com."],
  [{ kind: "checklists_done", list_id: null }, { kind: "done" }, "When a card's checklists are all done, mark the due date done."],
  [{ kind: "checklists_done", list_id: null }, { kind: "archive" }, "When a card's checklists are all done, archive it."],
  [{ kind: "labelled", label_id: "gone" }, { kind: "tick" }, "When a card gets the label a deleted label, tick all its items."],
  [{ kind: "checklists_done", list_id: null }, { kind: "label", with_label_id: "gone" }, "When a card's checklists are all done, add the label a deleted label."],
  [{ kind: "checklists_done", list_id: null }, { kind: "unlabel", with_label_id: "gone" }, "When a card's checklists are all done, remove the label a deleted label."],
  [{ kind: "checklists_done", list_id: null }, { kind: "assign", user_id: "gone" }, "When a card's checklists are all done, assign someone who left."],
] as [Rule["trigger"], Rule["action"], string][])("a rule reads as a sentence: %j %j", (trigger, action, words) => {
  expect(ruleSentence({ id: "x", trigger, action }, plan)).toBe(words);
});
