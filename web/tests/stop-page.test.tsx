import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import StopLayout from "@/app/stop/layout";
import StopPage from "@/app/stop/page";
import { url } from "./navigation";
import { json, open } from "./server";

const link = (hash: string) => window.history.replaceState(null, "", `/stop${hash}`);

test("the token leaves the address bar, nobody is asked who they are, and the page asks once", async () => {
  url.pathname = "/stop";
  link("#token=test-token");
  const calls = open(<StopPage />, { "POST /api/automation-stops": () => new Response(null, { status: 204 }) });
  expect(await screen.findByRole("button", { name: "Stop these emails" })).toBeInTheDocument();
  await waitFor(() => expect(window.location.hash).toBe(""));
  expect(calls.some((call) => call.route === "GET /api/auth/me")).toBe(false);
  expect(screen.getAllByRole("button")).toHaveLength(1);
});

test("the button stops the emails and the page says so", async () => {
  url.pathname = "/stop";
  link("#token=test-token");
  const calls = open(<StopPage />, { "POST /api/automation-stops": () => new Response(null, { status: 204 }) });
  await userEvent.click(await screen.findByRole("button", { name: "Stop these emails" }));
  await waitFor(() => expect(calls.find((call) => call.route === "POST /api/automation-stops")?.body).toEqual({ token: "test-token" }));
  expect(await screen.findByRole("status")).toHaveTextContent("These emails are stopped.");
  expect(screen.queryByRole("button", { name: "Stop these emails" })).toBeNull();
});

test("a link without a token says so and offers no button", async () => {
  url.pathname = "/stop";
  link("");
  open(<StopPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("This page needs the link from the email.");
  expect(screen.queryByRole("button")).toBeNull();
});

test("a link the server does not know is not valid any more", async () => {
  url.pathname = "/stop";
  link("#token=test-token");
  open(<StopPage />, { "POST /api/automation-stops": () => json({ detail: "Not found." }, 404) });
  await userEvent.click(await screen.findByRole("button", { name: "Stop these emails" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This link is not valid any more.");
});

test("any other failure says what the server said", async () => {
  url.pathname = "/stop";
  link("#token=test-token");
  open(<StopPage />, { "POST /api/automation-stops": () => json({ detail: "Try again later." }, 500) });
  await userEvent.click(await screen.findByRole("button", { name: "Stop these emails" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
});

test("the stop page is left out of search engines and sends no referrer", async () => {
  const { metadata } = await import("@/app/stop/layout");
  expect(metadata).toEqual({ robots: { index: false, follow: false }, referrer: "no-referrer" });
});

test("the stop page is shown inside its layout, unchanged", () => {
  render(<StopLayout><p>Stop inside</p></StopLayout>);
  expect(screen.getByText("Stop inside")).toBeInTheDocument();
});
