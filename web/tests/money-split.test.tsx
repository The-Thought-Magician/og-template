import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, test } from "vitest";
import { SplitFields } from "@/components/money/split-fields";
import type { Split } from "@/lib/api";
import { people } from "./money-fixtures";

function Harness({ initial, disabled = false }: { initial: Split | null; disabled?: boolean }) {
  const [value, setValue] = useState<Split | null>(initial);
  return (
    <>
      <SplitFields value={value} onChange={setValue} people={people} decimals={2} disabled={disabled} />
      <output>{JSON.stringify(value)}</output>
    </>
  );
}
const shown = () => JSON.parse(document.querySelector("output")!.textContent ?? "null") as Split | null;

describe("splitting an entry", () => {
  test("ticking the box splits it equally between everyone, and unticking takes the split away", async () => {
    render(<Harness initial={null} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("checkbox", { name: "Split this entry" }));
    expect(shown()).toEqual({ mode: "equal", people: [{ user: "u1" }, { user: "u2" }] });
    await user.click(screen.getByRole("checkbox", { name: "Split this entry" }));
    expect(shown()).toBeNull();
  });

  test("parts are typed per person, and a part that is not a whole number is sent as null", async () => {
    render(<Harness initial={{ mode: "parts", people: [{ user: "u1", value: 1 }, { user: "u2", value: 1 }] }} />);
    const user = userEvent.setup();
    await user.selectOptions(screen.getByRole("combobox", { name: "How" }), "parts");
    await user.clear(screen.getByRole("textbox", { name: "Parts for Ada" }));
    await user.type(screen.getByRole("textbox", { name: "Parts for Ada" }), "3");
    expect(shown()).toEqual({ mode: "parts", people: [{ user: "u1", value: 3 }, { user: "u2", value: 1 }] });
    await user.type(screen.getByRole("textbox", { name: "Parts for Ada" }), ".5");
    expect(shown()?.people[0].value).toBeNull();
  });

  test("an exact share may be zero, and a part that is zero is sent as null", async () => {
    render(<Harness initial={{ mode: "exact", people: [{ user: "u1", value: 100 }, { user: "u2", value: 0 }] }} />);
    const user = userEvent.setup();
    await user.clear(screen.getByRole("textbox", { name: "Amount for Ada" }));
    await user.type(screen.getByRole("textbox", { name: "Amount for Ada" }), "0");
    expect(shown()?.people[0]).toEqual({ user: "u1", value: 0 });
    await user.selectOptions(screen.getByRole("combobox", { name: "How" }), "parts");
    await user.clear(screen.getByRole("textbox", { name: "Parts for Ada" }));
    await user.type(screen.getByRole("textbox", { name: "Parts for Ada" }), "0");
    expect(shown()?.people[0].value).toBeNull();
  });

  test("exact amounts are typed in money, and one that is not valid is sent as null", async () => {
    render(<Harness initial={{ mode: "exact", people: [{ user: "u1", value: 0 }, { user: "u2", value: 0 }] }} />);
    const user = userEvent.setup();
    await user.clear(screen.getByRole("textbox", { name: "Amount for Ada" }));
    await user.type(screen.getByRole("textbox", { name: "Amount for Ada" }), "12.5");
    expect(shown()?.people[0]).toEqual({ user: "u1", value: 1250 });
    await user.type(screen.getByRole("textbox", { name: "Amount for Ada" }), "x");
    expect(shown()?.people[0]).toEqual({ user: "u1", value: null });
    expect(screen.getByText("The amounts must add up to the whole amount.")).toBeInTheDocument();
  });

  test("a person can be taken out and put back, but the last one stays", async () => {
    render(<Harness initial={{ mode: "equal", people: [{ user: "u1" }, { user: "u2" }] }} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("checkbox", { name: "bo@example.com" }));
    expect(shown()).toEqual({ mode: "equal", people: [{ user: "u1" }] });
    expect(screen.getByRole("checkbox", { name: "Ada" })).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: "bo@example.com" }));
    expect(shown()).toEqual({ mode: "equal", people: [{ user: "u1" }, { user: "u2" }] });
  });

  test("a person added to a split by parts starts with one part", async () => {
    render(<Harness initial={{ mode: "parts", people: [{ user: "u1", value: 2 }] }} />);
    await userEvent.setup().click(screen.getByRole("checkbox", { name: "bo@example.com" }));
    expect(shown()).toEqual({ mode: "parts", people: [{ user: "u1", value: 2 }, { user: "u2", value: 1 }] });
  });

  test("changing how it is split gives each person the starting value of that way", async () => {
    render(<Harness initial={{ mode: "equal", people: [{ user: "u1" }, { user: "u2" }] }} />);
    const user = userEvent.setup();
    await user.selectOptions(screen.getByRole("combobox", { name: "How" }), "exact");
    expect(shown()).toEqual({ mode: "exact", people: [{ user: "u1", value: 0 }, { user: "u2", value: 0 }] });
    await user.selectOptions(screen.getByRole("combobox", { name: "How" }), "equal");
    expect(shown()).toEqual({ mode: "equal", people: [{ user: "u1" }, { user: "u2" }] });
  });

  test("with the disabled flag nothing can be changed", () => {
    render(<Harness initial={{ mode: "parts", people: [{ user: "u1", value: 2 }] }} disabled />);
    expect(screen.getByRole("checkbox", { name: "Split this entry" })).toBeDisabled();
    expect(screen.getByRole("combobox", { name: "How" })).toBeDisabled();
    expect(screen.getByRole("textbox", { name: "Parts for Ada" })).toBeDisabled();
  });

  test("a split with a person who left can be shown", () => {
    render(<Harness initial={{ mode: "equal", people: [{ user: "u9" }] }} />);
    expect(screen.getByRole("checkbox", { name: "Ada" })).not.toBeChecked();
  });
});
