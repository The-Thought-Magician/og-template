import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test } from "vitest";
import Form from "@/app/form/page";
import type { PublicForm } from "@/lib/api";
import { Boundary, config, json, notFoundDigest, open } from "./server";

const on = { "GET /api/config": () => json({ ...config, tables: true }) };
const form: PublicForm = {
  title: "Sign up",
  about: "Tell us about you.",
  fields: [
    { id: "c1", kind: "text", label: "Name", help: "Your full name", required: true, choices: [] },
    {
      id: "c2",
      kind: "choice",
      label: "Plan",
      help: "",
      required: false,
      choices: [
        { id: "s1", name: "Basic" },
        { id: "s2", name: "Pro" },
      ],
    },
    {
      id: "c3",
      kind: "choices",
      label: "Topics",
      help: "",
      required: false,
      choices: [
        { id: "t1", name: "Art" },
        { id: "t2", name: "Music" },
      ],
    },
    { id: "c4", kind: "checkbox", label: "I agree", help: "", required: false, choices: [] },
    { id: "c5", kind: "number", label: "Guests", help: "", required: false, choices: [] },
    { id: "c6", kind: "rating", label: "Rate it", help: "", required: false, choices: [] },
  ],
};
const thanked = () => json({ thanks: "Thank you, Ada." }, 201);

beforeEach(() => {
  window.location.hash = "#token=abc";
});

afterEach(() => {
  window.history.replaceState(null, "", "/");
});

describe("the public form page", () => {
  test("is not there while the feature is off", async () => {
    open(
      <Boundary>
        <Form />
      </Boundary>,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("takes the token out of the address bar and shows the form with its about text", async () => {
    open(<Form />, { ...on, "POST /api/forms/show": () => json(form) });
    expect(await screen.findByRole("heading", { name: "Sign up" })).toBeInTheDocument();
    expect(screen.getByText("Tell us about you.")).toBeInTheDocument();
    await waitFor(() => expect(window.location.hash).toBe(""));
  });

  test("shows each question with its native input, its help and whether it is required", async () => {
    open(<Form />, { ...on, "POST /api/forms/show": () => json(form) });
    const name = await screen.findByRole("textbox", { name: "Name (required)" });
    expect(name).toBeRequired();
    expect(name).toHaveAttribute("aria-describedby");
    expect(screen.getByText("Your full name")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Plan" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Topics" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "I agree" })).toBeInTheDocument();
    expect(screen.getByRole("spinbutton", { name: "Guests" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Rate it" })).toBeInTheDocument();
  });

  test("sends each answer as a cell of its kind, and says the thanks text", async () => {
    const calls = open(<Form />, { ...on, "POST /api/forms/show": () => json(form), "POST /api/forms/send": thanked });
    await userEvent.type(await screen.findByRole("textbox", { name: "Name (required)" }), "Ada");
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Plan" }), "s2");
    await userEvent.click(screen.getByRole("checkbox", { name: "Music" }));
    await userEvent.click(screen.getByRole("checkbox", { name: "I agree" }));
    await userEvent.type(screen.getByRole("spinbutton", { name: "Guests" }), "3");
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Rate it" }), "4");
    await userEvent.click(screen.getByRole("button", { name: "Send the answer" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Thank you, Ada.");
    expect(calls.find((call) => call.route === "POST /api/forms/send")?.body).toEqual({
      token: "abc",
      cells: { c1: "Ada", c2: "s2", c3: ["t2"], c4: true, c5: 3, c6: 4 },
      trap: "",
    });
  });

  test("leaves out an empty field and an unticked checkbox", async () => {
    const calls = open(<Form />, { ...on, "POST /api/forms/show": () => json(form), "POST /api/forms/send": thanked });
    await userEvent.type(await screen.findByRole("textbox", { name: "Name (required)" }), "Ada");
    await userEvent.click(screen.getByRole("button", { name: "Send the answer" }));
    await screen.findByRole("status");
    expect(calls.find((call) => call.route === "POST /api/forms/send")?.body).toEqual({ token: "abc", cells: { c1: "Ada" }, trap: "" });
  });

  test("shows a refused answer's sentence under its field", async () => {
    open(<Form />, {
      ...on,
      "POST /api/forms/show": () => json(form),
      "POST /api/forms/send": () => json({ detail: "Name is required." }, 422),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Send the answer" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Check the answers marked below.");
    expect(screen.getByText("Name is required.")).toHaveClass("fail");
    expect(screen.getByRole("textbox", { name: "Name (required)" })).toHaveAttribute("aria-invalid", "true");
  });

  test("shows a value that does not fit under the question it is about", async () => {
    open(<Form />, {
      ...on,
      "POST /api/forms/show": () => json(form),
      "POST /api/forms/send": () => json({ detail: "Guests: Use a number." }, 422),
    });
    await userEvent.type(await screen.findByRole("textbox", { name: "Name (required)" }), "Ada");
    await userEvent.click(screen.getByRole("button", { name: "Send the answer" }));
    expect(await screen.findByText("Guests: Use a number.")).toHaveClass("fail");
    expect(screen.getByRole("spinbutton", { name: "Guests" })).toHaveAttribute("aria-invalid", "true");
  });

  test("a tick box that is refused is marked as invalid, like the other questions", async () => {
    const agree: PublicForm = { title: "Sign up", about: "", fields: [{ id: "c4", kind: "checkbox", label: "I agree", help: "", required: true, choices: [] }] };
    open(<Form />, {
      ...on,
      "POST /api/forms/show": () => json(agree),
      "POST /api/forms/send": () => json({ detail: "I agree is required." }, 422),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Send the answer" }));
    expect(await screen.findByText("I agree is required.")).toHaveClass("fail");
    expect(screen.getByRole("checkbox", { name: "I agree (required)" })).toHaveAttribute("aria-invalid", "true");
  });

  test("shows a refusal that names no question as the page's alert", async () => {
    open(<Form />, {
      ...on,
      "POST /api/forms/show": () => json(form),
      "POST /api/forms/send": () => json({ detail: "This form takes no more answers today." }, 429),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Send the answer" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This form takes no more answers today.");
    expect(screen.queryByText("Check the answers marked below.")).not.toBeInTheDocument();
  });

  test("hides the trap from people and screen readers, and sends what it holds", async () => {
    const calls = open(<Form />, { ...on, "POST /api/forms/show": () => json(form), "POST /api/forms/send": thanked });
    await screen.findByRole("heading", { name: "Sign up" });
    expect(screen.queryByRole("textbox", { name: "Leave this empty" })).not.toBeInTheDocument();
    const trap = document.querySelector('input[name="trap"]') as HTMLInputElement;
    expect(trap.closest("[hidden]")).not.toBeNull();
    fireEvent.change(trap, { target: { value: "robot" } });
    await userEvent.click(screen.getByRole("button", { name: "Send the answer" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Thank you, Ada.");
    expect(calls.find((call) => call.route === "POST /api/forms/send")?.body).toMatchObject({ trap: "robot" });
  });

  test("says thank you when the form has no thanks text", async () => {
    open(<Form />, { ...on, "POST /api/forms/show": () => json(form), "POST /api/forms/send": () => json({ thanks: "" }, 201) });
    await userEvent.click(await screen.findByRole("button", { name: "Send the answer" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Thank you. Your answer is in.");
  });

  test("says that a form that does not exist, or is closed, does not exist", async () => {
    open(<Form />, { ...on, "POST /api/forms/show": () => json({ detail: "That form does not exist." }, 404) });
    expect(await screen.findByRole("alert")).toHaveTextContent("That form does not exist.");
  });

  test("a long text is a text area, and the other text kinds take their own inputs", async () => {
    const kinds = [
      { id: "d1", kind: "long_text", label: "Story", help: "", required: false, choices: [] },
      { id: "d2", kind: "url", label: "Site", help: "", required: false, choices: [] },
      { id: "d3", kind: "email", label: "Mail", help: "", required: false, choices: [] },
      { id: "d4", kind: "phone", label: "Call", help: "", required: false, choices: [] },
      { id: "d5", kind: "date", label: "Day", help: "", required: false, choices: [] },
    ] as const;
    open(<Form />, { ...on, "POST /api/forms/show": () => json({ title: "Ask", about: "", fields: kinds }) });
    expect(await screen.findByRole("textbox", { name: "Story" })).toBeInstanceOf(HTMLTextAreaElement);
    expect(screen.getByRole("textbox", { name: "Site" })).toHaveAttribute("type", "url");
    expect(screen.getByRole("textbox", { name: "Mail" })).toHaveAttribute("type", "email");
    expect(screen.getByRole("textbox", { name: "Call" })).toHaveAttribute("type", "tel");
    expect(screen.getByLabelText("Day")).toHaveAttribute("type", "date");
  });

  test("says why the form cannot be read, when the reason is not that it is gone", async () => {
    open(<Form />, { ...on, "POST /api/forms/show": () => json({ detail: "The server is busy." }, 503) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The server is busy.");
  });

  test("says that the link does not work when it has no token", async () => {
    window.location.hash = "";
    open(<Form />, on);
    expect(await screen.findByRole("alert")).toHaveTextContent("This link does not work. Ask for a new one.");
  });
});
