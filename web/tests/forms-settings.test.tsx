import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import FormPageRoute from "@/app/forms/[id]/page";
import { type FormClosedBy, type FormDesign, type FormQuestion } from "@/lib/api";
import { blankDesign, newQuestion } from "@/lib/form-design";
import { config, json, open, user } from "./server";
import { url } from "./navigation";

const choice = (name: string, label: string): FormQuestion => ({ ...newQuestion("choice", label, []), choices: [{ name, colour: "blue" }] });

function settings(design: FormDesign = blankDesign(), closed: FormClosedBy | null = null, routes: Parameters<typeof open>[1] = {}) {
  Object.assign(url, { id: "f1", search: "?show=settings" });
  return open(<FormPageRoute />, {
    "GET /api/config": () => json({ ...config, forms_app: true, email: true }),
    "GET /api/auth/me": () => json(user),
    "GET /api/form-apps/f1": () => json({ id: "f1", table_id: "k1", book_id: "b1", role: "member", title: "Contact", open: closed === null, closed_by: closed, shared: false, answers: 0, last_answer: null, design }),
    "POST /api/form-apps/f1/design": () => new Response(null, { status: 204 }),
    "POST /api/form-apps/f1/open": () => new Response(null, { status: 204 }),
    ...routes,
  });
}

async function save(calls: ReturnType<typeof settings>) {
  const user_ = userEvent.setup();
  await user_.click(screen.getByRole("button", { name: "Save the form" }));
  await screen.findByText("Saved.");
  return calls.find((call) => call.route === "POST /api/form-apps/f1/design")?.body as { design: FormDesign };
}

describe("the settings of a form", () => {
  test("the sections are links to the questions and settings", async () => {
    settings();
    expect(await screen.findByRole("link", { name: "Settings" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Questions" })).toHaveAttribute("href", "/forms/f1");
  });

  test("the look, the end page and the button words are kept", async () => {
    const user_ = userEvent.setup();
    const calls = settings();
    await user_.selectOptions(await screen.findByLabelText("Colour"), "green");
    await user_.type(screen.getByLabelText("Cover words, shown at the top"), "Hello");
    await user_.clear(screen.getByLabelText("Button words"));
    await user_.type(screen.getByLabelText("Button words"), "Go");
    await user_.type(screen.getByLabelText("Title of the end page"), "!");
    await user_.type(screen.getByLabelText("Text of the end page"), "Done");
    await user_.type(screen.getByLabelText("What a visitor reads when the form is closed"), " Later");
    await user_.click(screen.getByLabelText(/One answer an email/));
    const sent = await save(calls);
    expect(sent.design).toMatchObject({ colour: "green", cover: "Hello", button: "Go", end: { title: "Thank you!", text: "Done" }, closed_text: "This form is closed. Later", one_answer_an_email: true });
  });

  test("one answer an email cannot be chosen while no email is set here", async () => {
    settings(blankDesign(), null, { "GET /api/config": () => json({ ...config, forms_app: true, email: false }) });
    expect(await screen.findByLabelText(/One answer an email/)).toBeDisabled();
    expect(screen.getByText("Email is off here, so this cannot be used.")).toBeInTheDocument();
  });

  test("a button with no words, or a closing before the opening, cannot be saved", async () => {
    const user_ = userEvent.setup();
    settings();
    await user_.clear(await screen.findByLabelText("Button words"));
    expect(screen.getByRole("alert")).toHaveTextContent("The button needs words.");
    expect(screen.getByRole("button", { name: "Save the form" })).toBeDisabled();
    await user_.type(screen.getByLabelText("Button words"), "Send");
    fireEvent.change(screen.getByLabelText("Opens at (empty: at once)"), { target: { value: "2027-03-04T10:00" } });
    fireEvent.change(screen.getByLabelText("Closes at (empty: never by the clock)"), { target: { value: "2027-03-01T10:00" } });
    expect(screen.getByRole("alert")).toHaveTextContent("The form must close after it opens.");
  });

  test("the opening and closing times and the most answers are kept, and can be cleared", async () => {
    const user_ = userEvent.setup();
    const calls = settings();
    fireEvent.change(await screen.findByLabelText("Opens at (empty: at once)"), { target: { value: "2027-03-01T10:00" } });
    fireEvent.change(screen.getByLabelText("Closes at (empty: never by the clock)"), { target: { value: "2027-03-09T10:00" } });
    await user_.type(screen.getByLabelText("Most answers (empty: no limit)"), "50");
    const sent = await save(calls);
    expect(sent.design.opens_at).toBe(new Date("2027-03-01T10:00").toISOString());
    expect(sent.design.closes_at).toBe(new Date("2027-03-09T10:00").toISOString());
    expect(sent.design.most_answers).toBe(50);
  });

  test("the times and the answers limit can be emptied again", async () => {
    const user_ = userEvent.setup();
    const calls = settings({ ...blankDesign(), opens_at: "2027-03-01T10:00:00Z", closes_at: "2027-03-09T10:00:00Z", most_answers: 7 });
    fireEvent.change(await screen.findByLabelText("Opens at (empty: at once)"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Closes at (empty: never by the clock)"), { target: { value: "" } });
    await user_.clear(screen.getByLabelText("Most answers (empty: no limit)"));
    const sent = await save(calls);
    expect(sent.design).toMatchObject({ opens_at: null, closes_at: null, most_answers: null });
  });

  test("the address to go to is https only, and can be cleared", async () => {
    const user_ = userEvent.setup();
    const calls = settings();
    await user_.type(await screen.findByLabelText("Address to go to after the end page (https only)"), "http://a.example");
    expect(screen.getByRole("alert")).toHaveTextContent("The address to go to must start with https://.");
    await user_.clear(screen.getByLabelText("Address to go to after the end page (https only)"));
    await user_.type(screen.getByLabelText("Address to go to after the end page (https only)"), "https://next.example");
    expect((await save(calls)).design.go_to).toBe("https://next.example");
  });

  test("a quiz shows the answers only when it is a quiz", async () => {
    const user_ = userEvent.setup();
    const calls = settings();
    const answers = await screen.findByLabelText("Show the right answers after sending");
    expect(answers).toBeDisabled();
    await user_.click(screen.getByLabelText("This form is a quiz: each right answer scores a point"));
    await user_.click(screen.getByLabelText("Show the right answers after sending"));
    const sent = await save(calls);
    expect(sent.design).toMatchObject({ quiz: true, quiz_answers: true });
    expect(sent.design.quiz).toBe(true);
  });

  test("a quiz taken off also takes off its answers", async () => {
    const user_ = userEvent.setup();
    const calls = settings({ ...blankDesign(), quiz: true, quiz_answers: true });
    await user_.click(await screen.findByLabelText("This form is a quiz: each right answer scores a point"));
    expect(screen.getByLabelText("Show the right answers after sending")).toBeDisabled();
    const sent = await save(calls);
    expect(sent.design).toMatchObject({ quiz: false, quiz_answers: false });
  });

  test("sites that may show the form are listed, each checked as https", async () => {
    const user_ = userEvent.setup();
    const calls = settings();
    await user_.click(await screen.findByRole("button", { name: "Add site" }));
    await user_.clear(screen.getByLabelText("Site 1"));
    await user_.type(screen.getByLabelText("Site 1"), "http://example.com");
    expect(screen.getByRole("alert")).toHaveTextContent("Each site must look like https://example.com.");
    await user_.clear(screen.getByLabelText("Site 1"));
    await user_.type(screen.getByLabelText("Site 1"), "https://example.com:8443");
    await user_.click(screen.getByRole("button", { name: "Add site" }));
    await user_.click(screen.getByRole("button", { name: "Remove site 2" }));
    expect((await save(calls)).design.embed_sites).toEqual(["https://example.com:8443"]);
  });

  test("the form can be closed and opened by hand at once", async () => {
    const user_ = userEvent.setup();
    const calls = settings();
    await user_.click(await screen.findByRole("button", { name: "Close the form" }));
    expect(await screen.findByText("Closed by hand")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/form-apps/f1/open")?.body).toEqual({ open: false });
    await user_.click(screen.getByRole("button", { name: "Open the form" }));
    expect(await screen.findByText("Open")).toBeInTheDocument();
    expect(calls.filter((call) => call.route === "POST /api/form-apps/f1/open")[1].body).toEqual({ open: true });
  });

  test("a form that cannot be opened says why", async () => {
    const user_ = userEvent.setup();
    settings(blankDesign(), "time", { "POST /api/form-apps/f1/open": () => json({ detail: "Not now." }, 500) });
    await user_.click(await screen.findByRole("button", { name: "Open the form" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
  });
});

describe("the right answer of a quiz question", () => {
  test("a choice question takes its right answer when the form is a quiz", async () => {
    const user_ = userEvent.setup();
    const calls = settings({ ...blankDesign(), quiz: true, pages: [{ key: "one", title: "", text: "", questions: [{ ...choice("Red", "Colour"), choices: [{ name: "Red", colour: "blue" }, { name: "Blue", colour: "blue" }] }] }] });
    Object.assign(url, { search: "" });
    await user_.click(await screen.findByRole("link", { name: "Questions" }));
    await user_.click(await screen.findByRole("button", { name: "Change Colour" }));
    const dialog = screen.getByRole("dialog", { name: "Change the question" });
    await user_.selectOptions(within(dialog).getByLabelText("Right answer"), "Blue");
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    expect((await save(calls)).design.pages[0].questions[0].correct).toBe("Blue");
  });

  test("a quiz without a right answer for a question keeps none", async () => {
    const user_ = userEvent.setup();
    const calls = settings({ ...blankDesign(), quiz: true, pages: [{ key: "one", title: "", text: "", questions: [newQuestion("yes_no", "Ok?", [])] }] });
    Object.assign(url, { search: "" });
    await user_.click(await screen.findByRole("link", { name: "Questions" }));
    await user_.click(await screen.findByRole("button", { name: "Change Ok?" }));
    const dialog = screen.getByRole("dialog", { name: "Change the question" });
    await user_.selectOptions(within(dialog).getByLabelText("Right answer"), "No");
    await user_.selectOptions(within(dialog).getByLabelText("Right answer"), "");
    await user_.click(within(dialog).getByRole("button", { name: "Save the question" }));
    expect((await save(calls)).design.pages[0].questions[0].correct).toBeNull();
  });

  test("a form that is not a quiz has no right answer to set", async () => {
    const user_ = userEvent.setup();
    settings({ ...blankDesign(), pages: [{ key: "one", title: "", text: "", questions: [choice("Red", "Colour")] }] });
    Object.assign(url, { search: "" });
    await user_.click(await screen.findByRole("link", { name: "Questions" }));
    await user_.click(await screen.findByRole("button", { name: "Change Colour" }));
    expect(screen.queryByLabelText("Right answer")).not.toBeInTheDocument();
  });
});
