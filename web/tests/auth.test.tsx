import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import Login from "@/app/login/page";
import Signup from "@/app/signup/page";
import { router, url } from "./navigation";
import { config, json, open, signedOut, user } from "./server";

async function submit(button: string, password = "secret-password") {
  await userEvent.type(await screen.findByLabelText("Email"), "ada@example.com");
  await userEvent.type(screen.getByLabelText("Password"), password);
  await userEvent.click(screen.getByRole("button", { name: button }));
}

test.each([
  [Signup, "/api/auth/signup", "Create account", "Sign up · Acme"],
  [Login, "/api/auth/login", "Log in", "Log in · Acme"],
])("%o signs the visitor in and leaves the form", async (Page, path, button, title) => {
  const calls = open(<Page />, { "GET /api/auth/me": signedOut, [`POST ${path}`]: () => json(user) });
  await submit(button);
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/"));
  expect(calls.at(-1)).toMatchObject({ body: { email: "ada@example.com", password: "secret-password" } });
  expect(document.title).toBe(title);
});

test("shows the server's error and lets the visitor try again", async () => {
  open(<Signup />, {
    "GET /api/auth/me": signedOut,
    "POST /api/auth/signup": [() => json({ detail: "That email is already in use." }, 409), () => json(user, 201)],
  });
  await submit("Create account");
  expect(await screen.findByRole("alert")).toHaveTextContent("That email is already in use.");
  await userEvent.click(screen.getByRole("button", { name: "Create account" }));
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/"));
});

test("a wrong password stays on the form, even a short one", async () => {
  open(<Login />, {
    "GET /api/auth/me": signedOut,
    "POST /api/auth/login": () => json({ detail: "Wrong email or password." }, 401),
  });
  await submit("Log in", "short");
  expect(await screen.findByRole("alert")).toHaveTextContent("Wrong email or password.");
  expect(router.replace).not.toHaveBeenCalled();
});

test.each([
  [Signup, "8"],
  [Login, null],
])("%o limits the password as the API does", async (Page, minLength) => {
  open(<Page />, { "GET /api/auth/me": signedOut });
  const password = await screen.findByLabelText("Password");
  expect(password.getAttribute("minlength")).toBe(minLength);
  expect(password).toHaveAttribute("maxlength", "128");
});

test("the sign up password hint describes the password field", async () => {
  open(<Signup />, { "GET /api/auth/me": signedOut });
  const password = await screen.findByLabelText("Password");
  expect(screen.getByText("At least 8 characters")).toHaveAttribute("id", password.getAttribute("aria-describedby"));
});

test("the log in password has no hint", async () => {
  open(<Login />, { "GET /api/auth/me": signedOut });
  const password = await screen.findByLabelText("Password");
  expect(password).not.toHaveAttribute("aria-describedby");
  expect(screen.queryByText("At least 8 characters")).toBeNull();
});

test("a signed in visitor is sent home", async () => {
  open(<Login />);
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/"));
});

const providers = { ...config, sign_in: [{ id: "google", name: "Google" }, { id: "github", name: "GitHub" }] };

test("offers each sign-in provider as a plain link above the form", async () => {
  open(<Login />, { "GET /api/config": () => json(providers), "GET /api/auth/me": signedOut });
  const link = await screen.findByRole("link", { name: "Continue with Google" });
  expect(link.tagName).toBe("A");
  expect(link).toHaveAttribute("href", "/api/auth/oauth/google");
  expect(screen.getByRole("link", { name: "Continue with GitHub" })).toHaveAttribute("href", "/api/auth/oauth/github");
  expect(screen.getByText("or use your email")).toBeInTheDocument();
});

test("shows no provider links when none is set up", async () => {
  open(<Signup />, { "GET /api/auth/me": signedOut });
  await screen.findByLabelText("Email");
  expect(screen.queryByText(/Continue with/)).toBeNull();
  expect(screen.queryByText("or use your email")).toBeNull();
});

test.each([
  ["cancelled", "The sign-in was cancelled."],
  ["unverified", "That account has no verified email. Verify it there, or sign up with your email."],
  ["failed", "The sign-in did not work. Try again."],
  ["constructor", "The sign-in did not work. Try again."],
])("problem=%s shows the sign-in message", async (problem, message) => {
  url.search = `problem=${problem}`;
  open(<Login />, { "GET /api/auth/me": signedOut });
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
});

test("no problem in the address shows no sign-in message", async () => {
  open(<Login />, { "GET /api/auth/me": signedOut });
  await screen.findByLabelText("Email");
  expect(screen.queryByRole("alert")).toBeNull();
});

test("log in links to the password reset, sign up does not", async () => {
  open(<Login />, { "GET /api/auth/me": signedOut });
  expect(await screen.findByRole("link", { name: "Forgot your password?" })).toHaveAttribute("href", "/forgot");
});

test("sign up has no password reset link", async () => {
  open(<Signup />, { "GET /api/auth/me": signedOut });
  await screen.findByLabelText("Email");
  expect(screen.queryByRole("link", { name: "Forgot your password?" })).toBeNull();
});
