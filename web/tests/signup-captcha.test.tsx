import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import Account from "@/app/account/page";
import Login from "@/app/login/page";
import Signup from "@/app/signup/page";
import { forgetVisitor, track } from "@/lib/platforms";
import { config, json, open, signedOut, user } from "./server";

vi.mock("@/lib/platforms", () => ({ track: vi.fn(), forgetVisitor: vi.fn() }));

type Options = { callback: (token: string) => void; "expired-callback": () => void };
let options: Options;
const reset = vi.fn();

beforeEach(() => {
  document.head.innerHTML = "";
  vi.stubGlobal("turnstile", { render: (_: HTMLElement, given: Options) => ((options = given), 1), reset });
});

afterEach(() => vi.resetModules());

const withCaptcha = () => json({ ...config, platforms: { captcha: "turnstile" }, settings: { PUBLIC_TURNSTILE_SITE_KEY: "test-sitekey" } });
const signedOutWith = { "GET /api/auth/me": signedOut, "GET /api/config": withCaptcha };

const arrive = async () => {
  await waitFor(() => expect(document.head.querySelector("script")).not.toBeNull());
  await act(async () => void document.head.querySelector("script")!.dispatchEvent(new Event("load")));
};

async function fill(button: string) {
  await userEvent.type(await screen.findByLabelText("Email"), "ada@example.com");
  await userEvent.type(screen.getByLabelText("Password"), "secret-password");
  return screen.getByRole("button", { name: button });
}

// The script stays in the module's memory once loaded, so this failing load goes first.
test("says so when the captcha cannot load", async () => {
  open(<Signup />, signedOutWith);
  await waitFor(() => expect(document.head.querySelector("script")).not.toBeNull());
  await act(async () => void document.head.querySelector("script")!.dispatchEvent(new Event("error")));
  expect(await screen.findByRole("alert")).toHaveTextContent("The captcha could not load. Reload the page to try again.");
  expect(screen.getByRole("button", { name: "Create account" })).toBeDisabled();
});

test("sign up waits for the captcha, sends its token and starts it again after a refusal", async () => {
  const calls = open(<Signup />, {
    ...signedOutWith,
    "POST /api/auth/signup": [() => json({ detail: "That email is already in use." }, 409), () => json(user, 201)],
  });
  const button = await fill("Create account");
  await arrive();
  expect(button).toBeDisabled();
  act(() => options.callback("token-1"));
  await userEvent.click(button);
  expect(await screen.findByRole("alert")).toHaveTextContent("That email is already in use.");
  expect(reset).toHaveBeenCalledOnce();
  expect(calls.at(-1)!.body).toEqual({ email: "ada@example.com", password: "secret-password", captcha: "token-1" });
  expect(button).toBeDisabled();
  expect(track).not.toHaveBeenCalled();
  act(() => options.callback("token-2"));
  await userEvent.click(button);
  await waitFor(() => expect(track).toHaveBeenCalledWith("signed_up"));
  expect(calls.at(-1)!.body).toMatchObject({ captcha: "token-2" });
});

test("log in has no captcha and counts the event", async () => {
  open(<Login />, { ...signedOutWith, "POST /api/auth/login": () => json(user) });
  await userEvent.click(await fill("Log in"));
  await waitFor(() => expect(track).toHaveBeenCalledWith("logged_in"));
  expect(document.head.querySelector("script")).toBeNull();
});

test("logging out forgets the visitor", async () => {
  open(<Account />, { "POST /api/auth/logout": () => new Response(null, { status: 204 }) });
  await userEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  await waitFor(() => expect(forgetVisitor).toHaveBeenCalledOnce());
});
