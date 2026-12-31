import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { FormsPanel } from "@/components/tables/forms";
import type { Book, BookTable, TableForm } from "@/lib/api";
import { json, open } from "./server";

const table: BookTable = {
  id: "t1",
  title: "Guests",
  rows: 0,
  columns: [
    { id: "c1", title: "Name", kind: "text", options: {} },
    { id: "c2", title: "Owner", kind: "person", options: {} },
    { id: "c3", title: "Status", kind: "choice", options: { choices: [{ id: "s1", name: "Invited", colour: "blue" }] } },
  ],
  views: [],
};
const join: TableForm = {
  id: "f1",
  title: "Join",
  about: "Sign up here.",
  thanks: "Thanks.",
  open: true,
  daily_limit: 200,
  shared: false,
  fields: [{ column: "c1", label: "Your name", help: "", required: true }],
};
const book = (role: Book["role"]): Book => ({ id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t1", role, people: [], tables: [table] });
const list = (...forms: TableForm[]) => () => json(forms);
const noContent = () => new Response(null, { status: 204 });

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.restoreAllMocks();
});

async function openPanel(role: Book["role"], routes: Record<string, () => Response>) {
  const calls = open(<FormsPanel book={book(role)} table={table} />, { "GET /api/tables/t1/forms": list(join), ...routes });
  await userEvent.click(await screen.findByRole("button", { name: "Forms of this table" }));
  await screen.findByText("Join");
  return calls;
}

describe("the forms of a table", () => {
  test("a viewer sees the forms and no control that changes one", async () => {
    await openPanel("viewer", {});
    expect(screen.queryByRole("button", { name: "Make a form" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Change Join" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Public link and limit" })).not.toBeInTheDocument();
  });

  test("a member with no forms is told so", async () => {
    open(<FormsPanel book={book("member")} table={table} />, { "GET /api/tables/t1/forms": list() });
    await userEvent.click(await screen.findByRole("button", { name: "Forms of this table" }));
    expect(await screen.findByText("No forms yet.")).toBeInTheDocument();
  });

  test("a member makes a form with a question from a column that can be asked", async () => {
    const calls = await openPanel("member", {
      "POST /api/tables/t1/forms": () => json({ ...join, id: "f2", title: "Sign up" }, 201),
    });
    await userEvent.click(screen.getByRole("button", { name: "Make a form" }));
    const add = screen.getByLabelText("Add a column");
    expect(within(add).queryByRole("option", { name: /Owner/ })).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Form name"), "Sign up");
    await userEvent.selectOptions(add, "c1");
    expect(within(add).queryByRole("option", { name: /Name/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Make the form" }));
    expect(await screen.findByText("Made Sign up.")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/tables/t1/forms")?.body).toEqual({
      title: "Sign up",
      about: "",
      thanks: "",
      open: true,
      fields: [{ column: "c1", label: "Name", help: "", required: false }],
    });
  });

  test("a member changes a form, its questions and their order", async () => {
    const calls = await openPanel("member", { "POST /api/forms/f1": noContent });
    await userEvent.click(screen.getByRole("button", { name: "Change Join" }));
    await userEvent.clear(screen.getByLabelText("Form name"));
    await userEvent.type(screen.getByLabelText("Form name"), "Joins");
    await userEvent.clear(screen.getByLabelText("Question"));
    await userEvent.type(screen.getByLabelText("Question"), "Full name");
    await userEvent.type(screen.getByLabelText("Help under the question"), "As on the card");
    await userEvent.click(screen.getByRole("checkbox", { name: "Required" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Open for answers" }));
    await userEvent.selectOptions(screen.getByLabelText("Add a column"), "c3");
    await userEvent.click(screen.getByRole("button", { name: "Move Status up" }));
    await userEvent.click(screen.getByRole("button", { name: "Save the form" }));
    expect(await screen.findByText("Saved Joins.")).toBeInTheDocument();
    const sent = calls.find((call) => call.route === "POST /api/forms/f1")?.body as Record<string, unknown>;
    expect(sent).toMatchObject({ title: "Joins", open: false });
    expect(sent.fields).toEqual([
      { column: "c3", label: "Status", help: "", required: false },
      { column: "c1", label: "Full name", help: "As on the card", required: false },
    ]);
  });

  test("a member leaves a question out, and the save needs a name and a question", async () => {
    await openPanel("member", {});
    await userEvent.click(screen.getByRole("button", { name: "Change Join" }));
    expect(screen.getByRole("button", { name: "Save the form" })).toBeEnabled();
    await userEvent.clear(screen.getByLabelText("Form name"));
    expect(screen.getByRole("button", { name: "Save the form" })).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Form name"), "Join");
    await userEvent.click(screen.getByRole("button", { name: "Leave Name out of the form" }));
    expect(screen.getByRole("button", { name: "Save the form" })).toBeDisabled();
    expect(screen.getByText("No questions yet. Add a column below.")).toBeInTheDocument();
  });

  test("a member copies a form", async () => {
    const calls = await openPanel("member", { "POST /api/forms/f1/copy": () => json({ ...join, id: "f3", title: "Join copy" }, 201) });
    await userEvent.click(screen.getByRole("button", { name: "Copy Join" }));
    expect(await screen.findByText("Copied Join.")).toBeInTheDocument();
    expect(calls.some((call) => call.route === "POST /api/forms/f1/copy")).toBe(true);
  });

  test("a member removes a form after asking", async () => {
    const calls = await openPanel("member", { "DELETE /api/forms/f1": noContent });
    await userEvent.click(screen.getByRole("button", { name: "Remove Join" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove the form" }));
    expect(await screen.findByText("Removed Join.")).toBeInTheDocument();
    expect(calls.some((call) => call.route === "DELETE /api/forms/f1")).toBe(true);
  });

  test("a closed and a shared form say so in the list", async () => {
    open(<FormsPanel book={book("viewer")} table={table} />, { "GET /api/tables/t1/forms": list({ ...join, open: false, shared: true }) });
    await userEvent.click(await screen.findByRole("button", { name: "Forms of this table" }));
    expect(await screen.findByText("Join, closed, public link on")).toBeInTheDocument();
  });

  test("says why a change failed", async () => {
    await openPanel("member", { "DELETE /api/forms/f1": () => json({ detail: 'The form "Join" uses this column.' }, 409) });
    await userEvent.click(screen.getByRole("button", { name: "Remove Join" }));
    await userEvent.click(screen.getByRole("button", { name: "Remove the form" }));
    expect(await screen.findByRole("alert")).toHaveTextContent('The form "Join" uses this column.');
  });

  test("says why the forms could not be read", async () => {
    open(<FormsPanel book={book("member")} table={table} />, { "GET /api/tables/t1/forms": () => json({ detail: "The forms are busy." }, 500) });
    await userEvent.click(await screen.findByRole("button", { name: "Forms of this table" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The forms are busy.");
  });

  test("a member writes the about and thanks texts of a new form", async () => {
    const calls = await openPanel("member", { "POST /api/tables/t1/forms": () => json({ ...join, id: "f2", title: "Sign up" }, 201) });
    await userEvent.click(screen.getByRole("button", { name: "Make a form" }));
    await userEvent.type(screen.getByLabelText("Form name"), "Sign up");
    await userEvent.type(screen.getByLabelText("About this form"), "Come in.");
    await userEvent.type(screen.getByLabelText("Thanks text, shown after an answer"), "Thank you.");
    await userEvent.selectOptions(screen.getByLabelText("Add a column"), "c1");
    await userEvent.click(screen.getByRole("button", { name: "Make the form" }));
    expect(await screen.findByText("Made Sign up.")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/tables/t1/forms")?.body).toMatchObject({ about: "Come in.", thanks: "Thank you." });
  });

  test("a member moves a question down, and words one question without touching the others", async () => {
    const calls = await openPanel("member", { "POST /api/forms/f1": noContent });
    await userEvent.click(screen.getByRole("button", { name: "Change Join" }));
    await userEvent.selectOptions(screen.getByLabelText("Add a column"), "c3");
    const questions = screen.getAllByLabelText("Question");
    await userEvent.clear(questions[1]);
    await userEvent.type(questions[1], "Current status");
    await userEvent.click(screen.getByRole("button", { name: "Move Name down" }));
    await userEvent.click(screen.getByRole("button", { name: "Save the form" }));
    expect(await screen.findByText("Saved Join.")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/forms/f1")?.body).toMatchObject({
      fields: [
        { column: "c3", label: "Current status", help: "", required: false },
        { column: "c1", label: "Your name", help: "", required: true },
      ],
    });
  });

  test("a question whose column was removed from the table says so", async () => {
    open(<FormsPanel book={book("member")} table={table} />, {
      "GET /api/tables/t1/forms": list({ ...join, fields: [{ column: "gone", label: "Old", help: "", required: false }] }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Forms of this table" }));
    await userEvent.click(await screen.findByRole("button", { name: "Change Join" }));
    expect(screen.getByText("A removed column")).toBeInTheDocument();
  });

  test("Stop editing leaves the form as it was, with nothing sent", async () => {
    const calls = await openPanel("member", {});
    await userEvent.click(screen.getByRole("button", { name: "Change Join" }));
    await userEvent.type(screen.getByLabelText("Form name"), " again");
    await userEvent.click(screen.getByRole("button", { name: "Stop editing" }));
    expect(screen.queryByRole("heading", { name: "Change Join" })).not.toBeInTheDocument();
    expect(calls.some((call) => call.route === "POST /api/forms/f1")).toBe(false);
  });

  test("says why a form could not be saved, and the save can be tried again", async () => {
    await openPanel("member", { "POST /api/forms/f1": () => json({ detail: "The question is too long." }, 422) });
    await userEvent.click(screen.getByRole("button", { name: "Change Join" }));
    await userEvent.click(screen.getByRole("button", { name: "Save the form" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The question is too long.");
    expect(screen.getByRole("button", { name: "Save the form" })).toBeEnabled();
  });

  test("the owner closes the public link panel with the same button", async () => {
    await openPanel("owner", {});
    const toggle = screen.getByRole("button", { name: "Public link and limit" });
    await userEvent.click(toggle);
    expect(screen.getByRole("button", { name: "Make the public link" })).toBeInTheDocument();
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: "Make the public link" })).not.toBeInTheDocument();
  });

  test("the owner makes the public link, shown once, and copies it", async () => {
    const writeText = vi.fn(() => Promise.resolve());
    Object.assign(navigator, { clipboard: { writeText } });
    const calls = await openPanel("owner", {
      "POST /api/forms/f1/share": () => json({ link: "https://plan.example/form#token=abc" }, 201),
    });
    await userEvent.click(screen.getByRole("button", { name: "Public link and limit" }));
    await userEvent.click(screen.getByRole("button", { name: "Make the public link" }));
    expect(await screen.findByRole("textbox", { name: "Public link to this form" })).toHaveValue("https://plan.example/form#token=abc");
    expect(screen.getByText("The link is shown only now.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Copy the link" }));
    expect(await screen.findByText("Copied.")).toBeInTheDocument();
    expect(writeText).toHaveBeenCalledWith("https://plan.example/form#token=abc");
    expect(calls.some((call) => call.route === "POST /api/forms/f1/share")).toBe(true);
  });

  test("the link is selected when its box takes the focus, so it can be copied at once", async () => {
    await openPanel("owner", { "POST /api/forms/f1/share": () => json({ link: "https://plan.example/form#token=abc" }, 201) });
    await userEvent.click(screen.getByRole("button", { name: "Public link and limit" }));
    await userEvent.click(screen.getByRole("button", { name: "Make the public link" }));
    const link = "https://plan.example/form#token=abc";
    const box = await screen.findByRole("textbox", { name: "Public link to this form" });
    fireEvent.focus(box);
    expect(box).toHaveProperty("selectionStart", 0);
    expect(box).toHaveProperty("selectionEnd", link.length);
  });

  test("the owner says when the copy cannot be made", async () => {
    Object.assign(navigator, { clipboard: { writeText: vi.fn(() => Promise.reject(new Error("no"))) } });
    await openPanel("owner", { "POST /api/forms/f1/share": () => json({ link: "https://plan.example/form#token=abc" }, 201) });
    await userEvent.click(screen.getByRole("button", { name: "Public link and limit" }));
    await userEvent.click(screen.getByRole("button", { name: "Make the public link" }));
    await userEvent.click(await screen.findByRole("button", { name: "Copy the link" }));
    expect(await screen.findByText("Could not copy. Select the link and copy it yourself.")).toBeInTheDocument();
  });

  test("the owner makes the link once, and the panel says so", async () => {
    const calls = await openPanel("owner", {
      "POST /api/forms/f1/share": () => json({ link: "https://plan.example/form#token=new" }, 201),
    });
    await userEvent.click(screen.getByRole("button", { name: "Public link and limit" }));
    await userEvent.click(screen.getByRole("button", { name: "Make the public link" }));
    expect(await screen.findByText("Made the link.")).toBeInTheDocument();
    expect(calls.filter((call) => call.route === "POST /api/forms/f1/share")).toHaveLength(1);
  });

  test("the owner sets the daily limit", async () => {
    const calls = await openPanel("owner", { "POST /api/forms/f1/limit": noContent });
    await userEvent.click(screen.getByRole("button", { name: "Public link and limit" }));
    const limit = screen.getByLabelText("Answers a day, most");
    expect(limit).toHaveValue(200);
    await userEvent.clear(limit);
    await userEvent.type(limit, "50");
    await userEvent.click(screen.getByRole("button", { name: "Save the limit" }));
    expect(await screen.findByText("The form takes 50 answers a day.")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/forms/f1/limit")?.body).toEqual({ daily_limit: 50 });
  });

  test("the owner stops a public link that is on, after asking", async () => {
    open(<FormsPanel book={book("owner")} table={table} />, {
      "GET /api/tables/t1/forms": list({ ...join, shared: true }),
      "DELETE /api/forms/f1/share": noContent,
    });
    await userEvent.click(await screen.findByRole("button", { name: "Forms of this table" }));
    await userEvent.click(await screen.findByRole("button", { name: "Public link and limit" }));
    expect(screen.getByText("The public link is on. Its address is not shown again.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Stop the public link" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, stop" }));
    expect(await screen.findByText("Stopped the public link.")).toBeInTheDocument();
  });

  test("a failed stop keeps the link on the page, and says why", async () => {
    open(<FormsPanel book={book("owner")} table={table} />, {
      "GET /api/tables/t1/forms": list({ ...join, shared: true }),
      "POST /api/forms/f1/share": () => json({ link: "https://plan.example/form#token=new" }, 201),
      "DELETE /api/forms/f1/share": () => json({ detail: "The link could not be stopped." }, 500),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Forms of this table" }));
    await userEvent.click(await screen.findByRole("button", { name: "Public link and limit" }));
    await userEvent.click(screen.getByRole("button", { name: "Make a new link" }));
    expect(await screen.findByRole("textbox", { name: "Public link to this form" })).toHaveValue("https://plan.example/form#token=new");
    await userEvent.click(screen.getByRole("button", { name: "Stop the public link" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, stop" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The link could not be stopped.");
    expect(screen.getByRole("textbox", { name: "Public link to this form" })).toHaveValue("https://plan.example/form#token=new");
  });

  test("the owner can make a new link while one is on", async () => {
    open(<FormsPanel book={book("owner")} table={table} />, {
      "GET /api/tables/t1/forms": list({ ...join, shared: true }),
      "POST /api/forms/f1/share": () => json({ link: "https://plan.example/form#token=new" }, 201),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Forms of this table" }));
    await userEvent.click(await screen.findByRole("button", { name: "Public link and limit" }));
    await userEvent.click(screen.getByRole("button", { name: "Make a new link" }));
    expect(await screen.findByRole("textbox", { name: "Public link to this form" })).toHaveValue("https://plan.example/form#token=new");
    expect(screen.getByText("Made a new link. The old one no longer works.")).toBeInTheDocument();
  });
});
