import { render } from "@testing-library/react";
import { expect, test } from "vitest";
import { Swatch } from "@/components/boards/swatch";
import { COLOURS } from "@/lib/boards";

test("a swatch is hidden from assistive technology and shows its colour", () => {
  const { container } = render(<Swatch colour="grey" />);
  const dot = container.firstElementChild!;
  expect(dot).toHaveAttribute("aria-hidden", "true");
  expect(dot).toHaveClass("size-3", ...COLOURS.grey.split(" "));
});

test("a large swatch, such as the one beside a board's title, is a little bigger", () => {
  const { container } = render(<Swatch colour="red" large />);
  expect(container.firstElementChild).toHaveClass("size-4");
  expect(container.firstElementChild).not.toHaveClass("size-3");
});
