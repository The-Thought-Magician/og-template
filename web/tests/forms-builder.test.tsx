import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import FormPageRoute from "@/app/forms/[id]/page";
import { type FormDesign, type FormQuestion, type Role } from "@/lib/api";
import { blankDesign } from "@/lib/form-design";
import { Boundary, config, json, notFoundDigest, open, user } from "./server";
import { router, url } from "./navigation";

const on = { "GET /api/config": () => json({ ...config, forms_app: true }), "GET /api/auth/me": () => json(user) };
const question = (key: string, label: string, kind: FormQuestion["kind"] = "text"): FormQuestion => ({
  key,
  kind,
  label,
  help: "",
  required: false,
  column: null,
  choices: [],
  rows: [],
  show_when: null,
  logic: [],
});
const formWith = (design: FormDesign, role: Role = "owner") => ({
  id: "f1",
  table_id: "k1",
  book_id: "b1",
  title: "Contact",
  open: true,
  closed_by: null,
  shared: false,
  answers: 0,
  last_answer: null,
  role,
  design,
});
const twoPages = (): FormDesign => ({
  ...blankDesign(),
  pages: [
    { key: "one", title: "", text: "", questions: [question("name", "Your name"), question("mail", "Your email", "email")] },
    { key: "two", title: "About", text: "", questions: [] },
  ],
});

function builder(design: FormDesign = twoPages(), routes: Parameters<typeof open>[1] = {}, role: Role = "owner") {
  Object.assign(url, { id: "f1" });
  return open(<FormPageRoute />, { ...on, "GET /api/form-apps/f1": () => json(formWith(design, role)), ...routes });
}

const rows = () => screen.getAllByRole("listitem").filter((item) => item.querySelector("button[aria-label^='Change']"));

describe("the builder of a form", () => {
  test("is not there while form apps are off", async () => {
    Object.assign(url, { id: "f1" });
    open(
      <Boundary>
        <FormPageRoute />
      </Boundary>,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("says why a form cannot be read", async () => {
    Object.assign(url, { id: "f1" });
    open(<FormPageRoute />, { ...on, "GET /api/form-apps/f1": () => json({ detail: "Not found." }, 404) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Not found.");
  });

  test("shows a loading line until the form comes", async () => {
    Object.assign(url, { id: "f1" });
    open(<FormPageRoute />, { ...on, "GET /api/form-apps/f1": () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("shows the questions of the page chosen, with their kind", async () => {
    builder();
    expect(await screen.findByRole("heading", { name: "Questions" })).toBeInTheDocument();
    expect(screen.getAllByText("Your name").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Email").length).toBeGreaterThan(0);
  });

  test("each question shows its words, its kind and its Change button", async () => {
    builder();
    const item = (await screen.findByRole("button", { name: "Change Your name" })).closest("li") as HTMLElement;
    expect(within(item).getByText("Your name")).toBeInTheDocument();
    expect(within(item).getByText("Short text")).toBeInTheDocument();
  });

  test("an empty page says what to do next", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.selectOptions(await screen.findByLabelText("Page"), "1");
    expect(screen.getByText("No questions on this page yet. Add one above.")).toBeInTheDocument();
    expect(screen.getByText("This page is empty.")).toBeInTheDocument();
  });

  test("a question is added to the page with its kind and its words", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.click(await screen.findByRole("button", { name: "Add a question" }));
    await user_.click(screen.getByRole("button", { name: "Number" }));
    const dialog = screen.getByRole("dialog", { name: "Add a question" });
    await user_.type(within(dialog).getByLabelText("Question"), "Age");
    await user_.click(within(dialog).getByRole("button", { name: "Add the question" }));
    expect(screen.queryByRole("dialog", { name: "Add a question" })).not.toBeInTheDocument();
    expect(screen.getAllByText("Age").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Number").length).toBeGreaterThan(0);
  });

  test("a form takes at most 100 questions", async () => {
    const full = twoPages();
    full.pages[1].questions = Array.from({ length: 100 - full.pages[0].questions.length }, (_, at) => question(`q${at}`, `Q${at}`));
    builder(full);
    expect(await screen.findByText("A form has at most 100 questions.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add a question" })).toBeDisabled();
  });

  test("a page is added, its title is set, and a page with no questions is removed", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.click(await screen.findByRole("button", { name: "Add a page" }));
    expect(screen.getByLabelText("Page")).toHaveValue("2");
    await user_.click(screen.getByRole("button", { name: "Page settings" }));
    await user_.type(screen.getByLabelText("Page title"), "Last");
    await user_.type(screen.getByLabelText("Page text"), "Thanks");
    expect(screen.getByRole("option", { name: "Page 3: Last" })).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Remove this page" }));
    expect(screen.getByLabelText("Page")).toHaveValue("1");
    expect(screen.queryByRole("option", { name: "Page 3: Last" })).not.toBeInTheDocument();
  });

  test("a page with questions cannot be removed, an empty page can, and the only page cannot", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.click(await screen.findByRole("button", { name: "Page settings" }));
    expect(await screen.findByRole("button", { name: "Remove this page" })).toBeDisabled();
    expect(screen.getByText("A page with questions cannot be removed. Move its questions first.")).toBeInTheDocument();
    await user_.selectOptions(screen.getByLabelText("Page"), "1");
    expect(screen.getByRole("button", { name: "Remove this page" })).toBeEnabled();
    expect(screen.queryByText(/cannot be removed/)).not.toBeInTheDocument();
  });

  test("the only page has no page list to move to, and a question moves up and down", async () => {
    const user_ = userEvent.setup();
    builder({ ...blankDesign(), pages: [{ key: "p", title: "", text: "", questions: [question("a", "First"), question("b", "Second")] }] });
    const first = (await screen.findByRole("combobox", { name: "More actions for First" })) as HTMLSelectElement;
    expect(within(first).getByRole("option", { name: "Move up" })).toBeDisabled();
    expect(within(first).queryByRole("option", { name: /Move to page/ })).not.toBeInTheDocument();
    await user_.selectOptions(first, "down");
    expect(rows()[0]).toHaveTextContent("Second");
    await user_.selectOptions(screen.getByRole("combobox", { name: "More actions for First" }), "up");
    expect(rows()[0]).toHaveTextContent("First");
  });

  test("a question moves to another page from the list", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "page-1");
    expect(screen.getByRole("option", { name: "Page 2: About" })).toBeInTheDocument();
    await user_.selectOptions(screen.getByLabelText("Page"), "1");
    expect(screen.getAllByText("Your name").length).toBeGreaterThan(0);
  });

  test("a question is removed from its page", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "remove");
    expect(screen.queryByText("Your name")).not.toBeInTheDocument();
    expect(screen.getAllByText("Your email").length).toBeGreaterThan(0);
  });

  test("a question changes its words and its required mark", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.click(await screen.findByRole("button", { name: "Change Your name" }));
    const dialog = screen.getByRole("dialog", { name: "Change the question" });
    await user_.clear(within(dialog).getByLabelText("Question"));
    await user_.type(within(dialog).getByLabelText("Question"), "Full name");
    await user_.click(within(dialog).getByLabelText("Required"));
    await user_.type(within(dialog).getByLabelText("Help text"), "As on your card");
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    expect(screen.getAllByText("Full name (required)").length).toBeGreaterThan(0);
  });

  test("a question cannot be saved without its words, and cancel keeps it as it was", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.click(await screen.findByRole("button", { name: "Change Your name" }));
    const dialog = screen.getByRole("dialog", { name: "Change the question" });
    await user_.clear(within(dialog).getByLabelText("Question"));
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Give it a title.");
    await user_.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog", { name: "Change the question" })).not.toBeInTheDocument();
    expect(screen.getAllByText("Your name").length).toBeGreaterThan(0);
  });

  test("a choice question keeps its choices, names them once each, and takes more", async () => {
    const user_ = userEvent.setup();
    builder({ ...twoPages(), pages: [{ key: "one", title: "", text: "", questions: [{ ...question("pick", "Colour", "choice"), choices: [{ name: "Red", colour: "blue" }] }] }] });
    await user_.click(await screen.findByRole("button", { name: "Change Colour" }));
    const dialog = screen.getByRole("dialog", { name: "Change the question" });
    await user_.clear(within(dialog).getByLabelText("Choice 1"));
    await user_.type(within(dialog).getByLabelText("Choice 1"), "Green");
    await user_.click(within(dialog).getByRole("button", { name: "Add choice" }));
    await user_.type(within(dialog).getByLabelText("Choice 2"), "green");
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Two choices have the same name.");
    await user_.click(within(dialog).getByRole("button", { name: "Remove choice 2" }));
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    expect(screen.queryByRole("dialog", { name: "Change the question" })).not.toBeInTheDocument();
    expect(screen.getAllByText("One choice").length).toBeGreaterThan(0);
  });

  test("a grid needs rows, and a removed row is not kept", async () => {
    const user_ = userEvent.setup();
    builder({ ...twoPages(), pages: [{ key: "one", title: "", text: "", questions: [{ ...question("grid", "Rate", "matrix"), choices: [{ name: "Good", colour: "blue" }], rows: [{ label: "Food" }] }] }] });
    await user_.click(await screen.findByRole("button", { name: "Change Rate" }));
    const dialog = screen.getByRole("dialog", { name: "Change the question" });
    await user_.click(within(dialog).getByRole("button", { name: "Remove row 1" }));
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    expect(within(dialog).getByRole("alert")).toHaveTextContent("Add at least one row.");
    await user_.click(within(dialog).getByRole("button", { name: "Add row" }));
    await user_.type(within(dialog).getByLabelText("Row 1"), "Service");
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    expect(screen.queryByRole("dialog", { name: "Change the question" })).not.toBeInTheDocument();
  });

  test("a section has a title and text, and cannot be required", async () => {
    const user_ = userEvent.setup();
    builder({ ...twoPages(), pages: [{ key: "one", title: "", text: "", questions: [{ ...question("sec", "Your home", "section"), required: true }] }] });
    expect(await screen.findByRole("heading", { name: "Your home" })).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Change Section: Your home" }));
    const dialog = screen.getByRole("dialog", { name: "Change the question" });
    expect(within(dialog).queryByLabelText("Required")).not.toBeInTheDocument();
    expect(within(dialog).getByLabelText("Title")).toHaveValue("Your home");
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    expect(screen.queryByText(/required/)).not.toBeInTheDocument();
  });
});

describe("saving the design", () => {
  test("says what is not saved, sends the whole design, then says it is saved", async () => {
    const user_ = userEvent.setup();
    const calls = builder(twoPages(), { "POST /api/form-apps/f1/design": () => new Response(null, { status: 204 }) });
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "remove");
    expect(screen.getByRole("status")).toHaveTextContent("You have changes that are not saved.");
    await user_.click(screen.getByRole("button", { name: "Save the form" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    const sent = calls.find((call) => call.route === "POST /api/form-apps/f1/design")?.body as { design: FormDesign };
    expect(sent.design.pages[0].questions.map((item) => item.key)).toEqual(["mail"]);
    expect(screen.getByRole("button", { name: "Save the form" })).toBeDisabled();
  });

  test("a removed question with answers asks, and the answers are kept or deleted as chosen", async () => {
    const user_ = userEvent.setup();
    const calls = builder(twoPages(), {
      "POST /api/form-apps/f1/design": [
        () => json({ detail: 'The question "Your name" has 2 answers. Keep them or delete them.' }, 409),
        () => new Response(null, { status: 204 }),
        () => json({ detail: 'The question "Your email" has 1 answer. Keep it or delete it.' }, 409),
        () => new Response(null, { status: 204 }),
      ],
    });
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "remove");
    await user_.click(screen.getByRole("button", { name: "Save the form" }));
    expect(await screen.findByText('The question "Your name" has 2 answers. Keep them or delete them.')).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Keep the answers" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
    await user_.selectOptions(screen.getByRole("combobox", { name: "More actions for Your email" }), "remove");
    await user_.click(screen.getByRole("button", { name: "Save the form" }));
    await user_.click(await screen.findByRole("button", { name: "Delete the answers too" }));
    await waitFor(() => expect(calls.filter((call) => call.route === "POST /api/form-apps/f1/design")).toHaveLength(4));
    const sends = calls.filter((call) => call.route === "POST /api/form-apps/f1/design").map((call) => call.body as Record<string, unknown>);
    expect(sends[0]).not.toHaveProperty("confirm");
    expect(sends[1]).toMatchObject({ confirm: true, delete_columns: false });
    expect(sends[3]).toMatchObject({ confirm: true, delete_columns: true });
  });

  test("the answers question can be cancelled, and the design stays unsaved", async () => {
    const user_ = userEvent.setup();
    builder(twoPages(), { "POST /api/form-apps/f1/design": () => json({ detail: "Answers." }, 409) });
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "remove");
    await user_.click(screen.getByRole("button", { name: "Save the form" }));
    await user_.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("status")).toHaveTextContent("You have changes that are not saved.");
  });

  test("a save that the server refuses says why and keeps the changes", async () => {
    const user_ = userEvent.setup();
    builder(twoPages(), { "POST /api/form-apps/f1/design": () => json({ detail: "Too many pages." }, 422) });
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "remove");
    await user_.click(screen.getByRole("button", { name: "Save the form" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many pages.");
    expect(screen.getByRole("status")).toHaveTextContent("You have changes that are not saved.");
  });

  test("a refusal after Keep the answers says why", async () => {
    const user_ = userEvent.setup();
    builder(twoPages(), { "POST /api/form-apps/f1/design": () => json({ detail: "Gone." }, 409) });
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "remove");
    await user_.click(screen.getByRole("button", { name: "Save the form" }));
    await user_.click(await screen.findByRole("button", { name: "Keep the answers" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Gone.");
  });
});

describe("leaving with changes", () => {
  // The side menu has the link to the Forms list, and the form's page has none of its own now. A link of that kind is put on the page.
  let forms: HTMLAnchorElement;
  beforeEach(() => {
    forms = document.createElement("a");
    forms.href = "/forms";
    forms.textContent = "Forms";
    document.body.append(forms);
  });
  afterEach(() => forms.remove());

  test("asks first, and stays when asked to", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "remove");
    await user_.click(forms);
    expect(await screen.findByRole("button", { name: "Leave without saving" })).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Stay here" }));
    expect(screen.queryByRole("button", { name: "Leave without saving" })).not.toBeInTheDocument();
  });

  test("leaves when asked to", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "remove");
    await user_.click(forms);
    await user_.click(await screen.findByRole("button", { name: "Leave without saving" }));
    expect(router.push).toHaveBeenCalledWith("/forms");
  });

  test("a page with changes warns before it is shut", async () => {
    builder();
    await screen.findByRole("combobox", { name: "More actions for Your name" });
    const clean = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(clean);
    expect(clean.defaultPrevented).toBe(false);
    const user_ = userEvent.setup();
    await user_.selectOptions(screen.getByRole("combobox", { name: "More actions for Your name" }), "remove");
    const dirty = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(dirty);
    expect(dirty.defaultPrevented).toBe(true);
  });

  test("a link out is followed when nothing has changed", async () => {
    builder();
    const link = forms;
    expect(fireEvent.click(link)).toBe(true);
    expect(screen.queryByRole("button", { name: "Leave without saving" })).not.toBeInTheDocument();
  });
});

describe("the preview", () => {
  test("shows each kind of question as a visitor would see it", async () => {
    const kinds: FormQuestion["kind"][] = ["long_text", "choice", "choices", "ranking", "checkbox", "file", "scale", "rating", "yes_no", "matrix", "email", "url", "phone", "number", "date", "text"];
    const choiced = (key: string, kind: FormQuestion["kind"]): FormQuestion => ({ ...question(key, key, kind), choices: [{ name: "Alpha", colour: "blue" }], rows: [{ label: "Row" }] });
    const design: FormDesign = {
      ...blankDesign(),
      pages: [
        {
          key: "all",
          title: "Everything",
          text: "Some words",
          questions: [
            ...kinds.map((kind) => (["choice", "choices", "ranking", "matrix", "yes_no"].includes(kind) ? choiced(kind, kind) : question(kind, kind, kind))),
            { ...question("sec", "Section", "section"), help: "Section text" },
            { ...question("req", "Needed", "text"), required: true, help: "Help" },
          ],
        },
      ],
    };
    builder(design);
    expect(await screen.findByText("Everything")).toBeInTheDocument();
    expect(screen.getAllByText("Some words").length).toBeGreaterThan(0);
    expect(screen.getByText("Section text")).toBeInTheDocument();
    expect(screen.getByText("Needed (required)")).toBeInTheDocument();
    expect(screen.getByText("Help")).toBeInTheDocument();
    expect(screen.getAllByText("Alpha").length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    const how = screen.getByRole("region", { name: "How it looks" });
    expect(within(how).getByRole("radio", { name: "10" })).toBeDisabled();
    expect(within(how).getAllByRole("radio", { name: "5" })).toHaveLength(2);
  });
});

describe("the focus and the drag of the builder", () => {
  const two = () => ({ ...blankDesign(), pages: [{ key: "p", title: "", text: "", questions: [question("a", "First"), question("b", "Second")] }] });
  const twoOnTwo = () => ({ ...two(), pages: [...two().pages, { key: "q", title: "", text: "", questions: [] }] });
  const dragging = () => ({ setData: vi.fn(), getData: () => "" });

  test("after a question moves, the focus stays on its move button, or on the other one when it cannot move on", async () => {
    const user_ = userEvent.setup();
    builder(two());
    await screen.findByRole("combobox", { name: "More actions for First" });
    await user_.selectOptions(screen.getByRole("combobox", { name: "More actions for First" }), "down");
    expect(rows()[0]).toHaveTextContent("Second");
    expect(rows()[1]).toHaveTextContent("First");
    expect(screen.getByRole("combobox", { name: "More actions for First" })).toHaveFocus();
    await user_.selectOptions(screen.getByRole("combobox", { name: "More actions for First" }), "up");
    expect(rows()[0]).toHaveTextContent("First");
    expect(screen.getByRole("combobox", { name: "More actions for First" })).toHaveFocus();
  });

  test("a question dragged onto another takes its place, and a drop with no drag does nothing", async () => {
    builder(two());
    await screen.findByRole("combobox", { name: "More actions for First" });
    fireEvent.drop(rows()[1], { dataTransfer: dragging() });
    expect(rows()[0]).toHaveTextContent("First");
    fireEvent.dragStart(rows()[0], { dataTransfer: dragging() });
    fireEvent.dragOver(rows()[1], { dataTransfer: dragging() });
    fireEvent.drop(rows()[1], { dataTransfer: dragging() });
    expect(rows()[0]).toHaveTextContent("Second");
    expect(rows()[1]).toHaveTextContent("First");
    expect(rows()[1]).toHaveFocus();
    fireEvent.dragStart(rows()[0], { dataTransfer: dragging() });
    fireEvent.dragEnd(rows()[0], { dataTransfer: dragging() });
    fireEvent.drop(rows()[1], { dataTransfer: dragging() });
    expect(rows()[0]).toHaveTextContent("Second");
  });

  test("a removed question sends the focus to the next one, or to the add form when none is left", async () => {
    const user_ = userEvent.setup();
    builder(two());
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for First" }), "remove");
    expect(rows()[0]).toHaveFocus();
    expect(rows()[0]).toHaveTextContent("Second");
    await user_.selectOptions(screen.getByRole("combobox", { name: "More actions for Second" }), "remove");
    expect(screen.getByRole("button", { name: "Add a question" })).toHaveFocus();
  });

  test("a question added takes the focus, and a page added or removed moves it to the page list", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.click(await screen.findByRole("button", { name: "Add a question" }));
    await user_.click(screen.getByRole("button", { name: "Number" }));
    await user_.type(within(screen.getByRole("dialog", { name: "Add a question" })).getByLabelText("Question"), "Age");
    await user_.click(screen.getByRole("button", { name: "Add the question" }));
    expect(rows().at(-1)).toHaveFocus();
    expect(rows().at(-1)).toHaveTextContent("Age");
    await user_.click(screen.getByRole("button", { name: "Add a page" }));
    expect(screen.getByLabelText("Page")).toHaveFocus();
    await user_.click(screen.getByRole("button", { name: "Page settings" }));
    await user_.click(screen.getByRole("button", { name: "Remove this page" }));
    expect(screen.getByLabelText("Page")).toHaveFocus();
  });

  test("a question moved to another page takes the focus to the page list", async () => {
    const user_ = userEvent.setup();
    builder(twoOnTwo());
    await screen.findByRole("combobox", { name: "More actions for First" });
    await user_.selectOptions(within(rows()[0]).getByRole("combobox", { name: "More actions for First" }), "page-1");
    expect(screen.getByLabelText("Page")).toHaveFocus();
  });
});

describe("a viewer and a member of the team", () => {
  test("a viewer reads the questions but sees no control to change them", async () => {
    builder(twoPages(), {}, "viewer");
    expect(await screen.findByText("Only a member of the team can change the questions.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save the form" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add a question" })).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: /More actions/ })).not.toBeInTheDocument();
    expect(screen.getByText(/Your name/)).toBeInTheDocument();
  });

  test("a viewer reads the page text, the sections and the required questions", async () => {
    const design = twoPages();
    design.pages[0].text = "Start here";
    design.pages[0].questions = [{ ...question("sec", "About you", "section") }, { ...question("req", "Needed", "text"), required: true }];
    builder(design, {}, "viewer");
    expect(await screen.findByText("Start here")).toBeInTheDocument();
    expect(screen.getByText("Section: About you (Section title)")).toBeInTheDocument();
    expect(screen.getByText(/Needed \(Short text, required\)/)).toBeInTheDocument();
  });

  test("a member changes the questions, but only the owner may share", async () => {
    Object.assign(url, { id: "f1", search: "?show=share" });
    builder(twoPages(), {}, "member");
    expect(await screen.findByText("Only the owner of the team can share the form.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Make the link" })).not.toBeInTheDocument();
    Object.assign(url, { search: "" });
  });

  test("a viewer is told that settings are for members, and the owner sees the share", async () => {
    Object.assign(url, { id: "f1", search: "?show=settings" });
    builder(twoPages(), {}, "viewer");
    expect(await screen.findByText("Only a member of the team can change the settings.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save the form" })).not.toBeInTheDocument();
    Object.assign(url, { search: "?show=share" });
    cleanup();
    builder(twoPages(), {}, "owner");
    expect(await screen.findByRole("button", { name: "Make the link" })).toBeInTheDocument();
    Object.assign(url, { search: "" });
  });

  test("a link to another page of the site asks before it leaves, and a link inside the form does not", async () => {
    const user_ = userEvent.setup();
    builder();
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "remove");
    await user_.click(screen.getByRole("link", { name: "Settings" }));
    expect(screen.queryByRole("button", { name: "Leave without saving" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save the form" })).toBeEnabled();
    const home = document.createElement("a");
    home.href = "/account";
    document.body.append(home);
    await user_.click(home);
    expect(await screen.findByRole("button", { name: "Leave without saving" })).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Leave without saving" }));
    expect(router.push).toHaveBeenLastCalledWith("/account");
    home.remove();
  });
});

describe("changes that were not saved when the page was left", () => {
  const withoutName = (): FormDesign => ({ ...twoPages(), pages: [{ ...twoPages().pages[0], questions: [question("mail", "Your email", "email")] }, twoPages().pages[1]] });

  test("are offered on opening, and can be brought back", async () => {
    const user_ = userEvent.setup();
    window.sessionStorage.setItem("form-unsaved-f1", JSON.stringify(withoutName()));
    builder(twoPages());
    expect(await screen.findByText("You have changes that are not saved.")).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Bring them back" }));
    expect(screen.getByRole("status")).toHaveTextContent("You have changes that are not saved.");
    expect(screen.queryByRole("combobox", { name: "More actions for Your name" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save the form" })).toBeEnabled();
  });

  test("can be thrown away, and the form is then shown as saved", async () => {
    const user_ = userEvent.setup();
    window.sessionStorage.setItem("form-unsaved-f1", JSON.stringify(withoutName()));
    builder(twoPages());
    await user_.click(await screen.findByRole("button", { name: "Throw them away" }));
    expect(await screen.findByRole("combobox", { name: "More actions for Your name" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save the form" })).toBeDisabled();
    expect(window.sessionStorage.getItem("form-unsaved-f1")).toBeNull();
  });

  test("a change is kept under the form's id until it is saved", async () => {
    const user_ = userEvent.setup();
    builder(twoPages(), { "POST /api/form-apps/f1/design": () => new Response(null, { status: 204 }) });
    await user_.selectOptions(await screen.findByRole("combobox", { name: "More actions for Your name" }), "remove");
    expect(window.sessionStorage.getItem("form-unsaved-f1")).toContain('"key":"mail"');
    await user_.click(screen.getByRole("button", { name: "Save the form" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(window.sessionStorage.getItem("form-unsaved-f1")).toBeNull();
  });
});

describe("the kinds of a new question", () => {
  test("the menu closes with Escape, and a new question can be cancelled", async () => {
    const user_ = userEvent.setup();
    builder();
    const add = await screen.findByRole("button", { name: "Add a question" });
    await user_.click(add);
    expect(screen.getByRole("group", { name: "Kind of question" })).toBeInTheDocument();
    add.focus();
    await user_.keyboard("a");
    screen.getByRole("button", { name: "Short text" }).focus();
    await user_.keyboard("a");
    expect(screen.getByRole("group", { name: "Kind of question" })).toBeInTheDocument();
    await user_.keyboard("{Escape}");
    expect(screen.queryByRole("group", { name: "Kind of question" })).not.toBeInTheDocument();
    await user_.click(add);
    screen.getByRole("button", { name: "Short text" }).focus();
    await user_.keyboard("{Escape}");
    expect(screen.queryByRole("group", { name: "Kind of question" })).not.toBeInTheDocument();
    await user_.click(add);
    add.focus();
    await user_.keyboard("{Escape}");
    expect(screen.queryByRole("group", { name: "Kind of question" })).not.toBeInTheDocument();
    await user_.click(add);
    await user_.click(screen.getByRole("button", { name: "Short text" }));
    expect(screen.getByRole("dialog", { name: "Add a question" })).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog", { name: "Add a question" })).not.toBeInTheDocument();
    expect(screen.getAllByText("Your name").length).toBeGreaterThan(0);
    // The menu closed when a kind was chosen, so the panel hands the focus back to the button that opened it.
    expect(screen.getByRole("button", { name: "Add a question" })).toHaveFocus();
  });
});
