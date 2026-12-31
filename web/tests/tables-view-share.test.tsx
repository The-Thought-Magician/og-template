import { screen } from "@testing-library/react";
import type { ReactNode } from "react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { PublicNote, ViewShare } from "@/components/tables/view-share";
import type { BookTable, TableView } from "@/lib/api";
import type { BookAct } from "@/components/tables/use-book";
import { json, open } from "./server";

const table: BookTable = {
  id: "t1",
  title: "Guests",
  rows: 0,
  columns: [
    { id: "c1", title: "Name", kind: "text", options: {} },
    { id: "c2", title: "Email", kind: "email", options: {} },
    { id: "c3", title: "Due", kind: "date", options: {} },
  ],
  views: [],
};
const plain: TableView = { id: "v1", title: "Grid", kind: "grid", options: {}, shared: null };
const public_: TableView = { ...plain, shared: ["c1", "c3"] };
// A change runs and the answer is kept; the book is read again by the page itself, so nothing else is done here.
const act: BookAct = async (change) => {
  await change();
  return true;
};
const noContent = () => new Response(null, { status: 204 });

/** The session draws nothing until its settings load, so a share is waited for before its text is looked at. */
async function show(page: ReactNode, routes?: Parameters<typeof open>[1]) {
  const calls = open(page, routes);
  await screen.findByText(/They see only the columns checked here/);
  return calls;
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the public link of a view", () => {
  test("says in one sentence what others can see, and that a view is not public until made so", async () => {
    await show(<ViewShare table={table} view={plain} act={act} />);
    expect(screen.getByText(/They see only the columns checked here, with names for people and never an email address/)).toBeInTheDocument();
    expect(screen.getByText("This view is not public.")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
  });

  test("makes the link, shows it once and copies it", async () => {
    const writeText = vi.fn(() => Promise.resolve());
    Object.assign(navigator, { clipboard: { writeText } });
    const calls = await show(<ViewShare table={table} view={plain} act={act} />, {
      "POST /api/views/v1/share": () => json({ link: "https://plan.example/shared/view#token=abc" }, 201),
    });
    await userEvent.click(screen.getByRole("button", { name: "Make the link" }));
    expect(await screen.findByRole("textbox", { name: "Link to this view" })).toHaveValue("https://plan.example/shared/view#token=abc");
    expect(screen.getByText("The link is shown only now.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Copy the link" }));
    expect(await screen.findByText("Copied.")).toBeInTheDocument();
    expect(writeText).toHaveBeenCalledWith("https://plan.example/shared/view#token=abc");
    expect(calls.some((call) => call.route === "POST /api/views/v1/share")).toBe(true);
  });

  test("clicking into the link selects all of it", async () => {
    await show(<ViewShare table={table} view={plain} act={act} />, {
      "POST /api/views/v1/share": () => json({ link: "https://plan.example/shared/view#token=abc" }, 201),
    });
    await userEvent.click(screen.getByRole("button", { name: "Make the link" }));
    const field = await screen.findByRole("textbox", { name: "Link to this view" });
    if (!(field instanceof HTMLInputElement)) throw new Error("the link is not an input");
    field.focus();
    expect(field.selectionStart).toBe(0);
    expect(field.selectionEnd).toBe(field.value.length);
  });

  test("says when the copy cannot be made", async () => {
    Object.assign(navigator, { clipboard: { writeText: vi.fn(() => Promise.reject(new Error("no"))) } });
    await show(<ViewShare table={table} view={plain} act={act} />, { "POST /api/views/v1/share": () => json({ link: "https://plan.example/x#token=a" }, 201) });
    await userEvent.click(screen.getByRole("button", { name: "Make the link" }));
    await userEvent.click(await screen.findByRole("button", { name: "Copy the link" }));
    expect(await screen.findByText("Could not copy. Select the link and copy it yourself.")).toBeInTheDocument();
  });

  test("a public view shows its columns as checkboxes, and saves them in the view's order", async () => {
    const calls = await show(<ViewShare table={table} view={public_} act={act} />, { "POST /api/views/v1/share/columns": noContent });
    expect(screen.getByRole("checkbox", { name: "Name" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Email" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Due" })).toBeChecked();
    expect(screen.getByRole("button", { name: "Save the public columns" })).toBeDisabled();
    await userEvent.click(screen.getByRole("checkbox", { name: "Email" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "Name" }));
    await userEvent.click(screen.getByRole("button", { name: "Save the public columns" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "POST /api/views/v1/share/columns")).toBe(true));
    expect(calls.find((call) => call.route === "POST /api/views/v1/share/columns")?.body).toEqual({ columns: ["c2", "c3"] });
  });

  test("a column added later is not public until it is checked", async () => {
    const more: BookTable = { ...table, columns: [...table.columns, { id: "c4", title: "Notes", kind: "long_text", options: {} }] };
    await show(<ViewShare table={more} view={public_} act={act} />);
    expect(screen.getByRole("checkbox", { name: "Notes" })).not.toBeChecked();
  });

  test("the owner makes a new link, which replaces the old one", async () => {
    await show(<ViewShare table={table} view={public_} act={act} />, {
      "POST /api/views/v1/share": () => json({ link: "https://plan.example/shared/view#token=new" }, 201),
    });
    expect(screen.getByText("The link is on. Its address is not shown again.")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Make a new link" }));
    expect(await screen.findByRole("textbox", { name: "Link to this view" })).toHaveValue("https://plan.example/shared/view#token=new");
  });

  test("a stop that the server refuses keeps the link on the screen", async () => {
    const refused: BookAct = async (change) => {
      await change();
      return false;
    };
    const calls = await show(<ViewShare table={table} view={public_} act={refused} />, {
      "POST /api/views/v1/share": () => json({ link: "https://plan.example/shared/view#token=new" }, 201),
      "DELETE /api/views/v1/share": noContent,
    });
    await userEvent.click(screen.getByRole("button", { name: "Make a new link" }));
    await screen.findByRole("textbox", { name: "Link to this view" });
    await userEvent.click(screen.getByRole("button", { name: "Stop sharing" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, stop" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "DELETE /api/views/v1/share")).toBe(true));
    expect(screen.getByRole("textbox", { name: "Link to this view" })).toBeInTheDocument();
  });

  test("a save that the server refuses keeps the columns that are checked", async () => {
    const refused: BookAct = async (change) => {
      await change();
      return false;
    };
    const calls = await show(<ViewShare table={table} view={public_} act={refused} />, {
      "POST /api/views/v1/share/columns": noContent,
    });
    await userEvent.click(screen.getByRole("checkbox", { name: "Email" }));
    await userEvent.click(screen.getByRole("button", { name: "Save the public columns" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "POST /api/views/v1/share/columns")).toBe(true));
    expect(screen.getByRole("button", { name: "Save the public columns" })).toBeEnabled();
  });

  test("the owner stops the link after asking", async () => {
    const calls = await show(<ViewShare table={table} view={public_} act={act} />, { "DELETE /api/views/v1/share": noContent });
    await userEvent.click(screen.getByRole("button", { name: "Stop sharing" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, stop" }));
    await vi.waitFor(() => expect(calls.some((call) => call.route === "DELETE /api/views/v1/share")).toBe(true));
  });
});

describe("the public note for members", () => {
  test("names the public columns of a public view", async () => {
    open(<PublicNote table={table} view={public_} />);
    expect(await screen.findByText("Public: anyone with the link can read this view, with the columns Name, Due.")).toBeInTheDocument();
  });

  test("says none when no column is public", async () => {
    open(<PublicNote table={table} view={{ ...public_, shared: [] }} />);
    expect(await screen.findByText(/with the columns none\./)).toBeInTheDocument();
  });

  test("says nothing for a view that is not public", async () => {
    open(<><PublicNote table={table} view={plain} /><p>Ready</p></>);
    expect(await screen.findByText("Ready")).toBeInTheDocument();
    expect(screen.queryByText(/Public:/)).not.toBeInTheDocument();
  });
});
