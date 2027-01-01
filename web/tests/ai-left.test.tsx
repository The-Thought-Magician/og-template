import { screen, waitFor } from "@testing-library/react";
import { expect, test } from "vitest";
import Account from "@/app/account/page";
import TeamPage from "@/app/teams/[id]/page";
import { AiLeft } from "@/components/ai-left";
import { url } from "./navigation";
import { config, json, open } from "./server";

const on = () => json({ ...config, ai: true, teams: true });
const left = (body: object) => () => json(body);
const crew = { id: "i1", name: "Crew", role: "owner", pro: false, limits: { people: 10, boards: 10 }, people: [], invites: [] };

test("shows what is left for a team", async () => {
  open(<AiLeft team="t1" />, { "GET /api/ai/usage?team=t1": left({ limit: 10, left: 4 }) });
  expect(await screen.findByText("AI requests left today: 4 of 10.")).toBeInTheDocument();
});

test("shows what is left for the person when no team is given", async () => {
  open(<AiLeft />, { "GET /api/ai/usage": left({ limit: 10, left: 9 }) });
  expect(await screen.findByText("AI requests left today: 9 of 10.")).toBeInTheDocument();
});

test("says so when the number cannot be read", async () => {
  open(<AiLeft />, { "GET /api/ai/usage": () => json({ detail: "Not found." }, 404) });
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not read the AI requests left today.");
});

test("shows nothing while the number is on its way", async () => {
  const calls = open(<AiLeft />, { "GET /api/ai/usage": () => new Promise<Response>(() => {}) });
  await waitFor(() => expect(calls.some((call) => call.route === "GET /api/ai/usage")).toBe(true));
  expect(screen.queryByText(/AI requests left/)).not.toBeInTheDocument();
});

test("the account page shows the person's AI requests when AI is on", async () => {
  open(<Account />, { "GET /api/config": on, "GET /api/ai/usage": left({ limit: 10, left: 7 }) });
  expect(await screen.findByText("AI requests left today: 7 of 10.")).toBeInTheDocument();
});

test("the team page shows the team's AI requests when AI is on", async () => {
  // The AI requests are in the team's Settings section.
  url.search = "show=settings";
  open(<TeamPage />, {
    "GET /api/config": on,
    "GET /api/teams/i1": () => json(crew),
    "GET /api/ai/usage?team=i1": left({ limit: 200, left: 199 }),
  });
  expect(await screen.findByText("AI requests left today: 199 of 200.")).toBeInTheDocument();
});

test("the team page shows no AI requests when AI is off", async () => {
  url.search = "show=settings";
  const calls = open(<TeamPage />, {
    "GET /api/config": () => json({ ...config, teams: true }),
    "GET /api/teams/i1": () => json(crew),
  });
  await waitFor(() => expect(calls.some((call) => call.route === "GET /api/teams/i1")).toBe(true));
  expect(screen.queryByText(/AI requests left/)).not.toBeInTheDocument();
});
