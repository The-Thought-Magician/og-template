import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import Account from "@/app/account/page";
import { router } from "./navigation";
import { config, json, open, signedOut, user } from "./server";

const me = (changes: object) => () => json({ ...user, ...changes });
const gone = () => json({ detail: "Log in first." }, 401);

test("sends a signed out visitor to log in", async () => {
  open(<Account />, { "GET /api/auth/me": signedOut });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
  expect(screen.queryByRole("heading")).not.toBeInTheDocument();
});

test("shows the email, plan and fresh usage", async () => {
  open(<Account />, { "GET /api/auth/me": [me({}), me({ used_today: 3 })] });
  expect(await screen.findByText("3 of 5")).toBeInTheDocument();
  expect(screen.getByText("ada@example.com")).toBeInTheDocument();
  expect(screen.getByText("Free")).toBeInTheDocument();
  expect(document.title).toBe("Account · Acme");
});

test("on the free plan, Upgrade to Pro goes to the payment page", async () => {
  open(<Account />, { "POST /api/billing/checkout": () => json({ url: "https://pay.example.com/s1" }) });
  await userEvent.click(await screen.findByRole("button", { name: "Upgrade to Pro" }));
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("https://pay.example.com/s1"));
});

test("shows why the payment page could not open", async () => {
  open(<Account />, { "POST /api/billing/checkout": () => json({ detail: "You are already on Pro." }, 409) });
  await userEvent.click(await screen.findByRole("button", { name: "Upgrade to Pro" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("You are already on Pro.");
  expect(router.push).not.toHaveBeenCalled();
});

test("shows the new plan when checkout finds that it is already Pro", async () => {
  open(<Account />, {
    "GET /api/auth/me": [me({}), me({}), me({ plan: "pro" })],
    "POST /api/billing/checkout": () => json({ detail: "You are already on Pro." }, 409),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Upgrade to Pro" }));
  expect(await screen.findByRole("button", { name: "Cancel subscription" })).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("You are already on Pro.");
});

test("says when payments are not set up and offers no button for them", async () => {
  open(<Account />, { "GET /api/config": () => json({ ...config, payments: false }) });
  expect(await screen.findByText("Payments are not set up.")).toBeInTheDocument();
  expect(screen.getAllByRole("button").map((button) => button.textContent)).toEqual(["Sign out"]);
});

test("after paying, Refresh reloads the account until it shows Pro", async () => {
  open(<Account />, { "GET /api/auth/me": [me({}), me({}), me({ plan: "pro" })] });
  expect(await screen.findByText("Paid already? It can take a minute to show here.")).toBeInTheDocument();
  expect(screen.getByText("Free")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
  expect(await screen.findByText("Pro")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Upgrade to Pro" })).not.toBeInTheDocument();
});

test("on the Pro plan, cancelling asks first and then shows the end date", async () => {
  const calls = open(<Account />, {
    "GET /api/auth/me": me({ plan: "pro" }),
    "POST /api/billing/cancel": () => json({ ends_at: "2026-12-31T00:00:00Z" }),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Cancel subscription" }));
  expect(screen.getByText("Cancel your subscription? You keep Pro until the end of the period you paid for.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Keep Pro" }));
  expect(screen.queryByText(/Cancel your subscription\?/)).not.toBeInTheDocument();
  expect(calls.map((call) => call.route)).not.toContain("POST /api/billing/cancel");

  await userEvent.click(screen.getByRole("button", { name: "Cancel subscription" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, cancel" }));
  const status = await screen.findByRole("status");
  expect(status).toHaveTextContent("Your subscription is cancelled. You keep Pro until");
  expect(status.querySelector("time")).toHaveAttribute("dateTime", "2026-12-31T00:00:00Z");
  expect(screen.queryByRole("button", { name: "Cancel subscription" })).not.toBeInTheDocument();
});

test("shows why the subscription could not be cancelled", async () => {
  open(<Account />, {
    "GET /api/auth/me": me({ plan: "pro" }),
    "POST /api/billing/cancel": () => json({ detail: "You have no active subscription." }, 409),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Cancel subscription" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, cancel" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("You have no active subscription.");
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
});

test("shows why the account could not be refreshed", async () => {
  open(<Account />, { "GET /api/auth/me": [me({}), () => json({ detail: "The database is down." }, 500)] });
  expect(await screen.findByRole("alert")).toHaveTextContent("The database is down.");
});

test("signs out", async () => {
  const calls = open(<Account />, { "POST /api/auth/logout": () => new Response(null, { status: 204 }) });
  await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
  expect(calls.map((call) => call.route)).toContain("POST /api/auth/logout");
});

test("an expired session goes to log in", async () => {
  open(<Account />, { "POST /api/billing/checkout": gone });
  await userEvent.click(await screen.findByRole("button", { name: "Upgrade to Pro" }));
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

test("an unconfirmed email is said so, and the email can be sent again", async () => {
  const calls = open(<Account />, {
    "GET /api/auth/me": me({ email_confirmed: false }),
    "POST /api/auth/confirm/resend": () => new Response(null, { status: 202 }),
  });
  expect(await screen.findByText("Your email is not confirmed yet.")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Send the email again" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Sent. Look in your inbox.");
  expect(calls.map((call) => call.route)).toContain("POST /api/auth/confirm/resend");
});

test("a confirmed email shows no confirmation line", async () => {
  open(<Account />);
  await screen.findByText("ada@example.com");
  expect(screen.queryByText("Your email is not confirmed yet.")).toBeNull();
  expect(screen.queryByRole("button", { name: "Send the email again" })).toBeNull();
});

test("sending the email again says when the API refuses it", async () => {
  open(<Account />, {
    "GET /api/auth/me": me({ email_confirmed: false }),
    "POST /api/auth/confirm/resend": () => json({ detail: "A new email was sent a minute ago. Wait and try again." }, 429),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Send the email again" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A new email was sent a minute ago. Wait and try again.");
});
