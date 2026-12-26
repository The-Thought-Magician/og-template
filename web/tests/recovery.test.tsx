import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { expect, test } from "vitest";
import Confirm from "@/app/confirm/page";
import Forgot from "@/app/forgot/page";
import Reset from "@/app/reset/page";
import { json, open, signedOut, user } from "./server";

const empty = () => new Response(null, { status: 204 });
const accepted = () => new Response(null, { status: 202 });
const expired = () => json({ detail: "This link was used or has expired." }, 400);

function openAt(hash: string) {
  window.history.replaceState(null, "", `/reset${hash}`);
}

test("forgot sends the link and says so", async () => {
  const calls = open(<Forgot />, { "GET /api/auth/me": signedOut, "POST /api/auth/forgot": accepted });
  await userEvent.type(await screen.findByLabelText("Email"), "ada@example.com");
  await userEvent.click(screen.getByRole("button", { name: "Send the link" }));
  expect(await screen.findByRole("status")).toHaveTextContent(
    "If there is an account for ada@example.com, a link is on its way. It works for one hour.",
  );
  expect(calls.at(-1)).toMatchObject({ body: { email: "ada@example.com" } });
  expect(document.title).toBe("Forgot your password · Acme");
});

test("forgot shows why the link was not sent", async () => {
  open(<Forgot />, {
    "GET /api/auth/me": signedOut,
    "POST /api/auth/forgot": () => json({ detail: "Email is not set up here." }, 503),
  });
  await userEvent.type(await screen.findByLabelText("Email"), "ada@example.com");
  await userEvent.click(screen.getByRole("button", { name: "Send the link" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Email is not set up here.");
});

test.each(["", "#token="])("reset with the fragment %j asks for a new link", async (fragment) => {
  openAt(fragment);
  open(<Reset />, { "GET /api/auth/me": signedOut });
  expect(await screen.findByText(/This link is not complete/)).toHaveTextContent("This link is not complete. Ask for a new one.");
  expect(screen.getByRole("link", { name: "Ask for a new one" })).toHaveAttribute("href", "/forgot");
  expect(screen.queryByRole("button")).toBeNull();
});

test("reset takes the token from the fragment, removes it and saves the password", async () => {
  openAt("#token=t-1");
  const calls = open(<Reset />, { "GET /api/auth/me": signedOut, "POST /api/auth/reset": empty });
  await userEvent.type(await screen.findByLabelText("New password"), "new-password");
  await waitFor(() => expect(window.location.hash).toBe(""));
  expect(window.location.pathname).toBe("/reset");
  expect(screen.getByText("At least 8 characters")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Save the password" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Your password is changed. Log in with the new one.");
  expect(screen.getByRole("link", { name: "Log in" })).toHaveAttribute("href", "/login");
  expect(calls.find((call) => call.route === "POST /api/auth/reset")).toMatchObject({ body: { token: "t-1", password: "new-password" } });
});

test("reset keeps the token when React runs its effects twice", async () => {
  openAt("#token=t-2");
  const page = open(<StrictMode><Reset /></StrictMode>, { "POST /api/auth/reset": empty });
  await userEvent.type(await screen.findByLabelText("New password"), "new-password");
  await waitFor(() => expect(window.location.hash).toBe(""));
  await userEvent.click(screen.getByRole("button", { name: "Save the password" }));
  await screen.findByRole("status");
  expect(page.find((call) => call.route === "POST /api/auth/reset")).toMatchObject({ body: { token: "t-2", password: "new-password" } });
});

test("reset shows an expired link", async () => {
  openAt("#token=old");
  open(<Reset />, { "GET /api/auth/me": signedOut, "POST /api/auth/reset": expired });
  await userEvent.type(await screen.findByLabelText("New password"), "new-password");
  await userEvent.click(screen.getByRole("button", { name: "Save the password" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This link was used or has expired.");
  expect(screen.queryByRole("status")).toBeNull();
});

test("reset refreshes the session of a signed in person, which the API ended", async () => {
  openAt("#token=t-3");
  const calls = open(<Reset />, {
    "GET /api/auth/me": [() => json(user), signedOut],
    "POST /api/auth/reset": empty,
  });
  await userEvent.type(await screen.findByLabelText("New password"), "new-password");
  await userEvent.click(screen.getByRole("button", { name: "Save the password" }));
  await screen.findByRole("status");
  await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/auth/me")).toHaveLength(2));
});

test("confirm posts the token only when the button is pressed", async () => {
  openAt("#token=c-1");
  const calls = open(<Confirm />, { "GET /api/auth/me": signedOut, "POST /api/auth/confirm": empty });
  const button = await screen.findByRole("button", { name: "Confirm my email" });
  expect(calls.map((call) => call.route)).not.toContain("POST /api/auth/confirm");
  await waitFor(() => expect(window.location.hash).toBe(""));
  await userEvent.click(button);
  expect(await screen.findByRole("status")).toHaveTextContent("Your email is confirmed.");
  expect(screen.getByRole("link", { name: "Go to the home page" })).toHaveAttribute("href", "/");
  expect(calls.find((call) => call.route === "POST /api/auth/confirm")).toMatchObject({ body: { token: "c-1" } });
});

test("confirm without a token says the link is not complete", async () => {
  openAt("");
  open(<Confirm />, { "GET /api/auth/me": signedOut });
  expect(await screen.findByText(/This link is not complete/)).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
});

test("confirm with an expired link explains how a signed in person gets a new one", async () => {
  openAt("#token=c-old");
  open(<Confirm />, { "GET /api/auth/me": signedOut, "POST /api/auth/confirm": expired });
  await userEvent.click(await screen.findByRole("button", { name: "Confirm my email" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This link was used or has expired.");
  expect(screen.getByText("If you are signed in, you can ask for a new one on the account page.")).toBeInTheDocument();
});

test("confirm refreshes the session so the account shows the email as confirmed", async () => {
  openAt("#token=c-2");
  const calls = open(<Confirm />, {
    "GET /api/auth/me": [() => json({ ...user, email_confirmed: false }), () => json(user)],
    "POST /api/auth/confirm": empty,
  });
  await userEvent.click(await screen.findByRole("button", { name: "Confirm my email" }));
  await screen.findByRole("status");
  await waitFor(() => expect(calls.filter((call) => call.route === "GET /api/auth/me")).toHaveLength(2));
});
