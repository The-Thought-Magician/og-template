import { screen, waitFor, within } from "@testing-library/react";
import { expect, test } from "vitest";
import Home from "@/app/page";
import { dropInvite, keepInvite } from "@/lib/invite";
import { router } from "./navigation";
import { config, json, open, signedOut, user } from "./server";

function visit({ insights = true, payments = true, pro_price = null as string | null } = {}) {
  return open(<Home />, {
    "GET /api/auth/me": signedOut,
    "GET /api/config": () => json({ ...config, insights, payments, pro_price }),
  });
}

test("with insights on, the hero, the example report and every example value are shown", async () => {
  visit();
  expect(await screen.findByRole("heading", { level: 1, name: "Reports you can check, on live data" })).toBeInTheDocument();
  expect(screen.getByText("Example report")).toBeInTheDocument();
  expect(screen.getByText("Mumbai, India. Forecast from Open-Meteo, fetched 26 December 2026")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "No rain is expected all week" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "The last day is the hottest" })).toBeInTheDocument();
  for (const value of ["0 %", "0.0 mm", "34.2 °C", "22.9 °C"]) {
    expect(screen.getByText(value)).toHaveClass("figure");
  }
  for (const label of ["Highest chance of rain", "Total rain", "High on 1 January", "Low on 1 January"]) {
    expect(screen.getByText(label)).toBeInTheDocument();
  }
});

test("with insights on, the page shows the steps, the follow-up example and the questions", async () => {
  visit();
  await screen.findByRole("heading", { name: "How it works" });
  expect(screen.getAllByRole("listitem").length).toBeGreaterThanOrEqual(3);
  expect(screen.getByRole("heading", { name: "Choose what to look at" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Read the report" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Ask a question" })).toBeInTheDocument();
  expect(screen.getByText("Example")).toBeInTheDocument();
  expect(screen.getByText("Which day is best for a trek?")).toBeInTheDocument();
  expect(screen.getByText(/29 December looks best/)).toBeInTheDocument();
  expect(screen.getByText("Can a report be wrong?")).toBeInTheDocument();
  expect(screen.getByText("Who can see my reports?")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Make your first report" })).toBeInTheDocument();
});

test("the signed out visitor's actions link to sign up and log in", async () => {
  visit();
  await screen.findByRole("heading", { level: 1 });
  for (const link of screen.getAllByRole("link", { name: "Create an account" })) {
    expect(link).toHaveAttribute("href", "/signup");
  }
  expect(screen.getByRole("link", { name: "I already have an account" })).toHaveAttribute("href", "/login");
  expect(document.title).toBe("Acme");
});

test("with payments on, both plans and the sign up link are shown", async () => {
  visit({ payments: true });
  expect(await screen.findByRole("heading", { name: "Plans" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Free" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Pro" })).toBeInTheDocument();
  expect(screen.getByText("5 reports or questions a day")).toBeInTheDocument();
  expect(screen.getByText("50 reports or questions a day")).toBeInTheDocument();
  expect(screen.getByText("Cancel any time and keep Pro until the end of the period you paid for")).toBeInTheDocument();
});

test("with payments off, no plans are shown", async () => {
  visit({ payments: false });
  await screen.findByRole("heading", { level: 1 });
  expect(screen.queryByRole("heading", { name: "Plans" })).toBeNull();
});

test("a set price is shown in the Pro plan", async () => {
  visit({ pro_price: "₹299 a month" });
  expect(await screen.findByText("₹299 a month")).toBeInTheDocument();
});

test("an unset price shows no price", async () => {
  visit({ pro_price: null });
  await screen.findByRole("heading", { name: "Pro" });
  expect(screen.queryByText(/₹/)).toBeNull();
});

test("with insights off, only the name, the sentence, the actions and the plans are shown", async () => {
  visit({ insights: false, payments: true });
  expect(await screen.findByRole("heading", { level: 1, name: "Acme" })).toBeInTheDocument();
  expect(screen.getByText("Create an account and manage your plan.")).toBeInTheDocument();
  expect(screen.queryByText("Example report")).toBeNull();
  expect(screen.queryByRole("heading", { name: "How it works" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "Questions" })).toBeNull();
  expect(screen.getByText("5 uses a day")).toBeInTheDocument();
  expect(screen.getByText("50 uses a day")).toBeInTheDocument();
  expect(screen.queryByText(/reports or questions a day/)).toBeNull();
});

test("with insights off and payments off, the page has no plans", async () => {
  visit({ insights: false, payments: false });
  await screen.findByRole("heading", { level: 1, name: "Acme" });
  expect(screen.queryByRole("heading", { name: "Plans" })).toBeNull();
});

test("a signed in visitor is sent to the app and sees no home page", async () => {
  open(<Home />, { "GET /api/auth/me": () => json(user) });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/insights"));
  expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
});

test("the plans come before the questions and the closing row", async () => {
  open(<Home />, { "GET /api/auth/me": signedOut, "GET /api/config": () => json({ ...config, insights: true, payments: true }) });
  await screen.findByRole("heading", { name: "Plans" });
  const titles = screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent);
  expect(titles.slice(-3)).toEqual(["Plans", "Questions", "Make your first report"]);
});

test("the example report is a region that says it is a sample", async () => {
  visit();
  const report = await screen.findByRole("region", { name: "Example report" });
  expect(within(report).getByText("Sample")).toBeInTheDocument();
  expect(within(report).getByText("Mumbai, India. Forecast from Open-Meteo, fetched 26 December 2026")).toBeInTheDocument();
});

test("a signed in visitor with insights off goes to the account page", async () => {
  open(<Home />, { "GET /api/auth/me": () => json(user), "GET /api/config": () => json({ ...config, insights: false }) });
  await waitFor(() => expect(router.replace).toHaveBeenLastCalledWith("/account"));
});

test("a signed in visitor with a pending team invite goes to the invite first", async () => {
  keepInvite("invite-token");
  open(<Home />, { "GET /api/auth/me": () => json(user), "GET /api/config": () => json({ ...config, teams: true }) });
  await waitFor(() => expect(router.replace).toHaveBeenLastCalledWith("/invite"));
  dropInvite();
});
