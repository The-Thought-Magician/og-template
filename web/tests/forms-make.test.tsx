import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import { TeamForms } from "@/components/forms-app/team-forms";
import type { Role } from "@/lib/api";
import { blankDesign } from "@/lib/form-design";
import { config, json, open, user } from "./server";
import { router } from "./navigation";

const team = (role: Role) => ({ id: "t1", name: "Acme", role, pro: false });
const templates = [{ key: "contact", title: "Contact us", about: "Name, email and a message." }];
const question = (key: string, label: string) => ({ key, kind: "text" as const, label, help: "", required: false, column: null, choices: [], rows: [], show_when: null, logic: [] });
const draft = {
  title: "Sign up",
  design: { ...blankDesign(), pages: [{ key: "p1", title: "", text: "", questions: [question("name", "Your name"), question("mail", "Your email")] }] },
};

function page(role: Role = "member", ai = false, routes: Parameters<typeof open>[1] = {}) {
  return open(<TeamForms team={team(role)} />, {
    "GET /api/config": () => json({ ...config, forms_app: true, ai }),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/form-apps": () => json([]),
    "GET /api/teams/t1/form-app-templates": () => json(templates),
    "GET /api/ai/usage": () => json({ left: 5, limit: 5 }),
    ...routes,
  });
}

describe("making a form", () => {
  test("makes an empty form from the name and opens its builder", async () => {
    const user_ = userEvent.setup();
    const calls = page("member", false, {
      "POST /api/teams/t1/form-apps": () => json({ id: "f9", table_id: "k9", title: "Feedback", open: true, closed_by: null, shared: false, answers: 0, last_answer: null }, 201),
    });
    await user_.click(await screen.findByRole("button", { name: "Make a form" }));
    const button = await screen.findByRole("button", { name: "Make the form" });
    expect(button).toBeDisabled();
    await user_.type(screen.getByLabelText("Form name"), " Feedback ");
    await user_.click(button);
    expect(router.push).toHaveBeenCalledWith("/forms/f9");
    expect(calls.find((call) => call.route === "POST /api/teams/t1/form-apps")?.body).toEqual({ title: "Feedback" });
  });

  test("starts from one of ours and shows what it is about", async () => {
    const user_ = userEvent.setup();
    const calls = page("member", false, {
      "POST /api/teams/t1/form-apps": () => json({ id: "f8", table_id: "k8", title: "Ask", open: true, closed_by: null, shared: false, answers: 0, last_answer: null }, 201),
    });
    await user_.click(await screen.findByRole("button", { name: "Make a form" }));
    await screen.findByRole("option", { name: "Contact us" });
    await user_.selectOptions(screen.getByLabelText("Start from"), "contact");
    expect(screen.getByText("Name, email and a message.")).toBeInTheDocument();
    await user_.type(screen.getByLabelText("Form name"), "Ask");
    await user_.click(screen.getByRole("button", { name: "Make the form" }));
    expect(calls.find((call) => call.route === "POST /api/teams/t1/form-apps")?.body).toEqual({ title: "Ask", template: "contact" });
    expect(router.push).toHaveBeenCalledWith("/forms/f8");
  });

  test("a failed making says why and keeps the name", async () => {
    const user_ = userEvent.setup();
    page("member", false, {
      "POST /api/teams/t1/form-apps": () => json({ detail: "This book is full." }, 409),
    });
    await user_.click(await screen.findByRole("button", { name: "Make a form" }));
    await user_.type(await screen.findByLabelText("Form name"), "Full");
    await user_.click(screen.getByRole("button", { name: "Make the form" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This book is full.");
    expect(screen.getByLabelText("Form name")).toHaveValue("Full");
    expect(screen.getByRole("button", { name: "Make the form" })).toBeEnabled();
  });

  test("a failed list of starts says why", async () => {
    const user_ = userEvent.setup();
    page("member", false, { "GET /api/teams/t1/form-app-templates": () => json({ detail: "Not now." }, 500) });
    await user_.click(await screen.findByRole("button", { name: "Make a form" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
  });

  test("a viewer sees no control to make a form", async () => {
    page("viewer", true);
    await screen.findByText("No forms yet. A member of the team can make one.");
    expect(screen.queryByLabelText("Form name")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Write a draft" })).not.toBeInTheDocument();
  });
});

describe("describing a form", () => {
  test("shows the draft before it is made, then makes it", async () => {
    const user_ = userEvent.setup();
    const calls = page("member", true, {
      "POST /api/teams/t1/form-apps/describe": () => json(draft, 201),
      "POST /api/teams/t1/form-apps": () => json({ id: "f7", table_id: "k7", title: "Sign up", open: true, closed_by: null, shared: false, answers: 0, last_answer: null }, 201),
    });
    await user_.click(await screen.findByRole("button", { name: "Describe a form" }));
    await user_.type(await screen.findByLabelText("What should the form ask?"), "  Sign up for the club  ");
    await user_.click(screen.getByRole("button", { name: "Write a draft" }));
    expect(await screen.findByText("2 questions")).toBeInTheDocument();
    expect(screen.getByText("Your name (Short text)")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/teams/t1/form-apps/describe")?.body).toEqual({ text: "Sign up for the club" });
    await user_.click(screen.getByRole("button", { name: "Make this form" }));
    expect(router.push).toHaveBeenCalledWith("/forms/f7");
    const made = calls.find((call) => call.route === "POST /api/teams/t1/form-apps")?.body as { title: string; design: unknown };
    expect(made.title).toBe("Sign up");
    expect(made.design).toEqual(draft.design);
  });

  test("a draft of one question says 1 question, and the words can be changed", async () => {
    const user_ = userEvent.setup();
    const one = { title: "Ask", design: { ...blankDesign(), pages: [{ key: "p1", title: "", text: "", questions: [question("q", "Why?")] }] } };
    page("member", true, { "POST /api/teams/t1/form-apps/describe": () => json(one, 201) });
    await user_.click(await screen.findByRole("button", { name: "Describe a form" }));
    await user_.type(await screen.findByLabelText("What should the form ask?"), "Why");
    await user_.click(screen.getByRole("button", { name: "Write a draft" }));
    expect(await screen.findByText("1 question")).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Change the words" }));
    expect(screen.getByLabelText("What should the form ask?")).toHaveValue("Why");
  });

  test("a draft that fails says why and can be tried again", async () => {
    const user_ = userEvent.setup();
    page("member", true, { "POST /api/teams/t1/form-apps/describe": () => json({ detail: "Too many requests today." }, 429) });
    await user_.click(await screen.findByRole("button", { name: "Describe a form" }));
    await user_.type(await screen.findByLabelText("What should the form ask?"), "Form");
    await user_.click(screen.getByRole("button", { name: "Write a draft" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many requests today.");
    expect(screen.getByRole("button", { name: "Write a draft" })).toBeEnabled();
  });

  test("a draft that is not made says why", async () => {
    const user_ = userEvent.setup();
    page("member", true, {
      "POST /api/teams/t1/form-apps/describe": () => json(draft, 201),
      "POST /api/teams/t1/form-apps": () => json({ detail: "The design does not fit." }, 422),
    });
    await user_.click(await screen.findByRole("button", { name: "Describe a form" }));
    await user_.type(await screen.findByLabelText("What should the form ask?"), "Form");
    await user_.click(screen.getByRole("button", { name: "Write a draft" }));
    await user_.click(await screen.findByRole("button", { name: "Make this form" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The design does not fit.");
    expect(screen.getByRole("button", { name: "Make this form" })).toBeEnabled();
  });

  test("the AI requests left are shown", async () => {
    const user_ = userEvent.setup();
    page("member", true, { "GET /api/ai/usage": () => json({ left: 4, limit: 5 }) });
    await user_.click(await screen.findByRole("button", { name: "Describe a form" }));
    expect(await screen.findByText("AI requests left today: 4 of 5.")).toBeInTheDocument();
  });

  test("a viewer or a team with AI off has no describing", async () => {
    const user_ = userEvent.setup();
    page("member", false);
    await user_.click(await screen.findByRole("button", { name: "Make a form" }));
    await screen.findByLabelText("Form name");
    expect(screen.queryByLabelText("What should the form ask?")).not.toBeInTheDocument();
  });
});

describe("the panels of the team", () => {
  test("making and describing close with their Close button", async () => {
    const user_ = userEvent.setup();
    page("member", true);
    await user_.click(await screen.findByRole("button", { name: "Make a form" }));
    expect(screen.getByRole("dialog", { name: "Make a form" })).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "Make a form" })).not.toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Describe a form" }));
    expect(screen.getByRole("dialog", { name: "Describe your form" })).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "Describe your form" })).not.toBeInTheDocument();
  });
});
