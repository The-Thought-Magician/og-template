import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import FormLayout from "@/app/form/layout";
import { url } from "./navigation";
import { open } from "./server";

test.each(["/form/abc", "/form", "/shared/board", "/shared/view/x"])(
  "%s loads the config and never asks who the person is",
  async (path) => {
    url.pathname = path;
    const calls = open(<p>Public page</p>);
    expect(await screen.findByText("Public page")).toBeInTheDocument();
    const routes = calls.map((call) => call.route);
    expect(routes).toContain("GET /api/config");
    expect(routes).not.toContain("GET /api/auth/me");
  },
);

test.each(["/tables", "/account", "/formal", "/sharedx"])("%s still asks who the person is", async (path) => {
  url.pathname = path;
  const calls = open(<p>Private page</p>);
  expect(await screen.findByText("Private page")).toBeInTheDocument();
  expect(calls.map((call) => call.route)).toContain("GET /api/auth/me");
});

test("a form is left out of search engines and sends no referrer", async () => {
  const { metadata } = await import("@/app/form/layout");
  expect(metadata.robots).toEqual({ index: false, follow: false });
  expect(metadata.referrer).toBe("no-referrer");
});

test("a form is shown inside its layout, unchanged", () => {
  render(<FormLayout><p>Form inside</p></FormLayout>);
  expect(screen.getByText("Form inside")).toBeInTheDocument();
});
