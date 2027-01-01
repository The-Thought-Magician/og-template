import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test } from "vitest";
import Confirm from "@/app/form/confirm/page";
import { Boundary, config, json, notFoundDigest, open } from "./server";

const on = { "GET /api/config": () => json({ ...config, forms_app: true }) };

beforeEach(() => {
  window.location.hash = "#token=abc";
});

afterEach(() => {
  window.history.replaceState(null, "", "/");
});

describe("confirming an answer from an email", () => {
  test("is not there while form apps are off", async () => {
    open(
      <Boundary>
        <Confirm />
      </Boundary>,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("says so when the link has no token", async () => {
    window.history.replaceState(null, "", "/form/confirm");
    open(<Confirm />, on);
    expect(await screen.findByRole("alert")).toHaveTextContent("This link is not complete.");
  });

  test("does not confirm by itself; the button does, once, and says the answer is in", async () => {
    const user_ = userEvent.setup();
    const calls = open(<Confirm />, { ...on, "POST /api/forms/confirm": () => json({ thanks: "Thank you. Your answer is in." }, 201) });
    expect(await screen.findByRole("button", { name: "Confirm my answer" })).toBeEnabled();
    expect(calls.some((call) => call.route === "POST /api/forms/confirm")).toBe(false);
    await user_.click(screen.getByRole("button", { name: "Confirm my answer" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Thank you. Your answer is in.");
    expect(calls.find((call) => call.route === "POST /api/forms/confirm")?.body).toEqual({ token: "abc" });
    expect(screen.queryByRole("button", { name: "Confirm my answer" })).not.toBeInTheDocument();
  });

  test("a link that is unknown or expired says why, and the button works again", async () => {
    const user_ = userEvent.setup();
    open(<Confirm />, { ...on, "POST /api/forms/confirm": () => json({ detail: "This link has expired." }, 404) });
    await user_.click(await screen.findByRole("button", { name: "Confirm my answer" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This link has expired.");
    expect(screen.getByRole("button", { name: "Confirm my answer" })).toBeEnabled();
  });
});
