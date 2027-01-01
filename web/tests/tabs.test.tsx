import { afterEach, expect, test, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { Tabs } from "@/components/tabs";

const items = [
  { key: "one", title: "One", href: "/x" },
  { key: "two", title: "Two", href: "/x?show=two" },
];

/** jsdom lays nothing out, so each element gets the right edge the test gives it. */
function edges(nav: number, tab: number) {
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
    return { right: this.tagName === "NAV" ? nav : tab } as DOMRect;
  });
}

afterEach(() => vi.restoreAllMocks());

test("scrolls the line to a current section that is past its right edge", () => {
  edges(300, 380);
  render(<Tabs label="Sections" items={items} current="two" />);
  expect(screen.getByRole("link", { name: "Two" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("navigation", { name: "Sections" }).scrollLeft).toBe(104);
});

test("leaves the line where it is when the current section is in view", () => {
  edges(300, 200);
  render(<Tabs label="Sections" items={items} current="two" />);
  expect(screen.getByRole("navigation", { name: "Sections" }).scrollLeft).toBe(0);
});

test("marks nothing when no section is the current one", () => {
  edges(300, 380);
  render(<Tabs label="Sections" items={items} current="gone" />);
  expect(screen.getByRole("link", { name: "One" })).not.toHaveAttribute("aria-current");
  expect(screen.getByRole("navigation", { name: "Sections" }).scrollLeft).toBe(0);
});
