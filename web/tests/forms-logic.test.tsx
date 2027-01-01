import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import FormPageRoute from "@/app/forms/[id]/page";
import { type FormDesign, type FormQuestion, type FormQuestionKind } from "@/lib/api";
import { blankDesign, newQuestion } from "@/lib/form-design";
import { config, json, open, user } from "./server";
import { url } from "./navigation";

const q = (kind: FormQuestionKind, label: string, extra: Partial<FormQuestion> = {}): FormQuestion => ({ ...newQuestion(kind, label, []), ...extra });
const design = (): FormDesign => ({
  ...blankDesign(),
  pages: [
    {
      key: "one",
      title: "",
      text: "",
      questions: [
        q("number", "Age"),
        q("checkbox", "Member"),
        q("choice", "Colour", { choices: [{ name: "Red", colour: "blue" }, { name: "Blue", colour: "blue" }] }),
        q("text", "Club"),
      ],
    },
    { key: "two", title: "Second", text: "", questions: [q("date", "When")] },
  ],
});

function editor(made: FormDesign = design()) {
  Object.assign(url, { id: "f1" });
  return open(<FormPageRoute />, {
    "GET /api/config": () => json({ ...config, forms_app: true }),
    "GET /api/auth/me": () => json(user),
        "GET /api/form-apps/f1": () => json({ id: "f1", table_id: "k1", book_id: "b1", role: "owner", title: "Contact", open: true, closed_by: null, shared: false, answers: 0, last_answer: null, design: made }),
    "POST /api/form-apps/f1/design": () => new Response(null, { status: 204 }),
  });
}

async function change(label: string) {
  const user_ = userEvent.setup();
  await user_.click(await screen.findByRole("button", { name: `Change ${label}` }));
  return { user_, dialog: screen.getByRole("dialog", { name: "Change the question" }) };
}

async function saved(calls: ReturnType<typeof editor>) {
  const user_ = userEvent.setup();
  await user_.click(screen.getByRole("button", { name: "Save the form" }));
  await screen.findByText("Saved.");
  return calls.find((call) => call.route === "POST /api/form-apps/f1/design")?.body as { design: FormDesign };
}

describe("show a question only when an answer is given", () => {
  test("only the questions before it are named, and the test and the value follow its kind", async () => {
    const calls = editor();
    const { user_, dialog } = await change("Club");
    const when = within(dialog).getByLabelText("Show this only when");
    expect(within(when).getByRole("option", { name: "Age" })).toBeInTheDocument();
    expect(within(when).getByRole("option", { name: "Colour" })).toBeInTheDocument();
    expect(within(when).queryByRole("option", { name: "Club" })).not.toBeInTheDocument();
    expect(within(when).queryByRole("option", { name: "When" })).not.toBeInTheDocument();
    await user_.selectOptions(when, "age");
    expect(within(dialog).getByRole("option", { name: "is more than" })).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "18" } });
    await user_.selectOptions(within(dialog).getByLabelText("How the answer is tested"), "more");
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    const design_ = await saved(calls);
    expect(design_.design.pages[0].questions[3].show_when).toEqual({ question: "age", op: "more", value: 18 });
  });

  test("a tick, a choice and words each get their own value", async () => {
    const calls = editor();
    const first = await change("Club");
    await first.user_.selectOptions(within(first.dialog).getByLabelText("Show this only when"), "member");
    await first.user_.selectOptions(within(first.dialog).getByLabelText("Value"), "false");
    await first.user_.click(within(first.dialog).getByRole("button", { name: "Save the question" }));
    const second = await change("Club");
    await second.user_.selectOptions(within(second.dialog).getByLabelText("Show this only when"), "colour");
    await second.user_.selectOptions(within(second.dialog).getByLabelText("Value"), "Blue");
    await second.user_.click(within(second.dialog).getByRole("button", { name: "Save the question" }));
    const design_ = await saved(calls);
    expect(design_.design.pages[0].questions[3].show_when).toEqual({ question: "colour", op: "is", value: "Blue" });
  });

  test("a rule can be taken away, and a rule on a question that is gone is not shown as a test", async () => {
    const withRule = design();
    withRule.pages[0].questions[3].show_when = { question: "gone", op: "is", value: "x" };
    const calls = editor(withRule);
    const { user_, dialog } = await change("Club");
    expect(within(dialog).queryByLabelText("Value")).not.toBeInTheDocument();
    await user_.selectOptions(within(dialog).getByLabelText("Show this only when"), "");
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    const design_ = await saved(calls);
    expect(design_.design.pages[0].questions[3].show_when).toBeNull();
  });
});

describe("a rule that sends the visitor to another page", () => {
  test("a rule is added, tested, and sent to a later page or the end", async () => {
    const calls = editor();
    const { user_, dialog } = await change("Age");
    expect(within(dialog).getByText("Go to a page")).toBeInTheDocument();
    await user_.click(within(dialog).getByRole("button", { name: "Add a rule" }));
    await user_.selectOptions(within(dialog).getByLabelText("How the answer is tested"), "is_not");
    fireEvent.change(within(dialog).getByLabelText("Answer"), { target: { value: "18" } });
    await user_.selectOptions(within(dialog).getByLabelText("go to"), "end");
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    const design_ = await saved(calls);
    expect(design_.design.pages[0].questions[0].logic).toEqual([{ op: "is_not", value: 18, goto: "end" }]);
  });

  test("a rule can be taken away", async () => {
    const withRule = design();
    withRule.pages[0].questions[0].logic = [{ op: "is", value: 1, goto: "two" }];
    const calls = editor(withRule);
    const { user_, dialog } = await change("Age");
    await user_.click(within(dialog).getByRole("button", { name: "Remove rule 1" }));
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    const design_ = await saved(calls);
    expect(design_.design.pages[0].questions[0].logic).toEqual([]);
  });

  test("a date has a show rule but no rule to another page", async () => {
    const user_ = userEvent.setup();
    editor();
    await user_.selectOptions(await screen.findByLabelText("Page"), "1");
    const { dialog } = await change("When");
    expect(within(dialog).getByLabelText("Show this only when")).toBeInTheDocument();
    expect(within(dialog).queryByText("Go to a page")).not.toBeInTheDocument();
  });
});

describe("several rules, and a words answer", () => {
  test("each rule of a question is changed on its own", async () => {
    const withRules = design();
    withRules.pages[0].questions[0].logic = [
      { op: "is", value: 1, goto: "two" },
      { op: "is", value: 2, goto: "end" },
    ];
    const calls = editor(withRules);
    const { user_, dialog } = await change("Age");
    await user_.selectOptions(within(dialog).getAllByLabelText("How the answer is tested")[1], "is_not");
    fireEvent.change(within(dialog).getAllByLabelText("Answer")[1], { target: { value: "5" } });
    await user_.selectOptions(within(dialog).getAllByLabelText("go to")[0], "end");
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    const design_ = await saved(calls);
    expect(design_.design.pages[0].questions[0].logic).toEqual([
      { op: "is", value: 1, goto: "end" },
      { op: "is_not", value: 5, goto: "end" },
    ]);
  });

  test("a words answer is typed as words", async () => {
    const calls = editor();
    const pages = userEvent.setup();
    await pages.selectOptions(await screen.findByLabelText("Page"), "1");
    const { user_, dialog } = await change("When");
    await user_.selectOptions(within(dialog).getByLabelText("Show this only when"), "club");
    fireEvent.change(within(dialog).getByLabelText("Value"), { target: { value: "Ok" } });
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    const design_ = await saved(calls);
    expect(design_.design.pages[1].questions[0].show_when).toEqual({ question: "club", op: "is", value: "Ok" });
  });
});
