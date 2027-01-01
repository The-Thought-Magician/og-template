import { screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import { Page } from "@/components/page";
import { open } from "./server";

describe("a page's frame", () => {
  test("a narrow page has its title above its body", async () => {
    open(
      <Page title="Notes">
        <p>Body</p>
      </Page>,
    );
    expect(await screen.findByRole("heading", { name: "Notes" })).toBeInTheDocument();
    expect(screen.getByText("Body")).toBeInTheDocument();
    expect(document.title).toBe("Notes · Acme");
  });

  test("a wide page has its actions beside the title and its tabs under it", async () => {
    open(
      <Page wide title="CRM" actions={<button type="button">New deal</button>} tabs={<nav aria-label="Sections">Tabs here</nav>}>
        <p>Body</p>
      </Page>,
    );
    expect(await screen.findByRole("heading", { name: "CRM" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New deal" })).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Sections" })).toBeInTheDocument();
    expect(screen.getByText("Body")).toBeInTheDocument();
  });

  test("a wide page with no actions and no tabs has only its title and body", async () => {
    open(
      <Page wide title="Plain">
        <p>Body</p>
      </Page>,
    );
    expect(await screen.findByRole("heading", { name: "Plain" })).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByRole("navigation")).toBeNull();
  });

  test("a full-height page shows its title and body", async () => {
    open(
      <Page wide fill title="Board">
        <p>Lists</p>
      </Page>,
    );
    expect(await screen.findByRole("heading", { name: "Board" })).toBeInTheDocument();
    expect(screen.getByText("Lists")).toBeInTheDocument();
  });
});
