import { screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import FormsPage from "@/app/forms/page";
import { Boundary, config, json, notFoundDigest, open } from "./server";

const on = { "GET /api/config": () => json({ ...config, forms_app: true }) };
const team = (role: string) => ({ id: "t1", name: "Acme", role, pro: false });
const forms = [
  { id: "f1", table_id: "k1", title: "Contact", open: true, closed_by: null, shared: false, answers: 1, last_answer: "2027-01-01T10:00:00Z" },
  { id: "f2", table_id: "k2", title: "Sign up", open: false, closed_by: "hand", shared: false, answers: 3, last_answer: null },
];

describe("the forms list", () => {
  test("is not there while form apps are off", async () => {
    open(
      <Boundary>
        <FormsPage />
      </Boundary>,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("says so when there is no team", async () => {
    open(<FormsPage />, { ...on, "GET /api/teams": () => json([]) });
    expect(await screen.findByText(/You have no team yet/)).toBeInTheDocument();
  });

  test("shows a loading line until the teams come", async () => {
    open(<FormsPage />, { ...on, "GET /api/teams": () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("shows a failed teams call in words", async () => {
    open(<FormsPage />, { ...on, "GET /api/teams": () => json({ detail: "The server is busy." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The server is busy.");
  });

  test("shows each form with whether it is open, its answers and the last one", async () => {
    open(<FormsPage />, {
      ...on,
      "GET /api/teams": () => json([team("member")]),
      "GET /api/teams/t1/form-apps": () => json(forms),
      "GET /api/teams/t1/form-app-templates": () => json([]),
    });
    expect(await screen.findByRole("link", { name: /Contact/ })).toHaveAttribute("href", "/forms/f1");
    expect(screen.getByText("Open")).toBeInTheDocument();
    expect(screen.getByText("1 answer")).toBeInTheDocument();
    expect(screen.getByText("Closed by hand")).toBeInTheDocument();
    expect(screen.getByText("3 answers")).toBeInTheDocument();
    expect(screen.getByText(/Last answer/)).toBeInTheDocument();
  });

  test("a viewer sees the forms and no control to make one", async () => {
    open(<FormsPage />, {
      ...on,
      "GET /api/config": () => json({ ...config, forms_app: true, ai: true }),
      "GET /api/teams": () => json([team("viewer")]),
      "GET /api/teams/t1/form-apps": () => json(forms),
      "GET /api/teams/t1/form-app-templates": () => json([]),
    });
    expect(await screen.findByRole("link", { name: /Contact/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Make a form" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Describe a form" })).not.toBeInTheDocument();
  });

  test("a team with no form says what to do, and a viewer is told who can make one", async () => {
    open(<FormsPage />, {
      ...on,
      "GET /api/teams": () => json([team("member"), { id: "t2", name: "Beta", role: "viewer", pro: false }]),
      "GET /api/teams/t1/form-apps": () => json([]),
      "GET /api/teams/t2/form-apps": () => json([]),
      "GET /api/teams/t1/form-app-templates": () => json([]),
      "GET /api/teams/t2/form-app-templates": () => json([]),
    });
    expect(await screen.findByText("No forms yet. Make one to start.")).toBeInTheDocument();
    expect(screen.getByText("No forms yet. A member of the team can make one.")).toBeInTheDocument();
  });

  test("a team whose forms fail says so and the other team still shows", async () => {
    open(<FormsPage />, {
      ...on,
      "GET /api/teams": () => json([team("viewer"), { id: "t2", name: "Beta", role: "viewer", pro: false }]),
      "GET /api/teams/t1/form-apps": () => json({ detail: "Not now." }, 500),
      "GET /api/teams/t2/form-apps": () => json([forms[1]]),
      "GET /api/teams/t1/form-app-templates": () => json([]),
      "GET /api/teams/t2/form-app-templates": () => json([]),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
    expect(await screen.findByRole("link", { name: /Sign up/ })).toBeInTheDocument();
  });
});
