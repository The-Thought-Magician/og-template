import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
import { DealCard } from "@/components/crm/deal-card";
import { NoStageColumn } from "@/components/crm/no-stage-column";
import { StageColumn } from "@/components/crm/stage-column";
import type { Crm, CrmStage, Person, TableRow } from "@/lib/api";

// A deal card and a column on their own: the branches a board shows, one at a time.
const crm = { id: "c1" } as Crm;
const row = { id: "d1", cells: {} } as TableRow;
const stages = [
  { id: "s1", stage: "New", count: 0, total: "0", expected: "0", stale: [], stale_count: 0 },
  { id: "s2", stage: "Talking", count: 0, total: "0", expected: "0", stale: [], stale_count: 0 },
] as CrmStage[];
const ada: Person = { user_id: "u1", name: "Ada Lovelace", email: "ada@example.com", role: "owner" };
const bo: Person = { user_id: "u2", name: null, email: "bo@example.com", role: "member" };

function card(patch: Partial<Parameters<typeof DealCard>[0]> = {}) {
  const props = {
    crm,
    row,
    title: "Ada deal",
    company: "",
    money: "$1,200",
    closeDay: null,
    late: false,
    owner: undefined,
    staleDays: null,
    stages,
    stageId: "s1",
    busy: false,
    editable: true,
    dragging: false,
    onStart: vi.fn(),
    onChoose: vi.fn(),
    ...patch,
  };
  render(<ul>{<DealCard {...props} />}</ul>);
  return props;
}

describe("a deal card", () => {
  test("its name links to the record, and its value is shown", () => {
    card();
    expect(screen.getByRole("link", { name: "Ada deal" })).toHaveAttribute("href", "/crm/c1/d1");
    expect(screen.getByText("$1,200")).toBeInTheDocument();
  });

  test("a deal with no title is still named, and its company is shown when it has one", () => {
    card({ title: "", company: "Acme Ltd" });
    expect(screen.getByRole("link", { name: "Untitled deal" })).toBeInTheDocument();
    expect(screen.getByText("Acme Ltd")).toBeInTheDocument();
  });

  test("a close day shows its short date, and says that it closes", () => {
    card({ closeDay: "2027-01-05" });
    expect(screen.getByText("Closes")).toBeInTheDocument();
    expect(screen.getByText(/5 Jan/)).toBeInTheDocument();
  });

  test("a close day that has passed is shown as it is, for the person to act on", () => {
    card({ closeDay: "2026-12-01", late: true });
    expect(screen.getByText(/1 Dec/)).toBeInTheDocument();
  });

  test("a deal with no close day shows none", () => {
    card();
    expect(screen.queryByText("Closes")).toBeNull();
  });

  test("an owner is shown by initials, named when they have a name and by email when they have none", () => {
    card({ owner: ada });
    expect(screen.getByRole("img", { name: "Owner Ada Lovelace" })).toHaveTextContent("AL");
  });

  test("an owner with no name is named by email", () => {
    card({ owner: bo });
    expect(screen.getByRole("img", { name: "Owner bo@example.com" })).toBeInTheDocument();
  });

  test("a deal with no owner shows no owner", () => {
    card();
    expect(screen.queryByRole("img", { name: /Owner/ })).toBeNull();
  });

  test("a deal that stood too long says how many days it has been there", () => {
    card({ staleDays: 20 });
    expect(screen.getByText("20 days here")).toBeInTheDocument();
  });

  test("a deal in a stage is moved by its choice, which lists every stage", async () => {
    const user = userEvent.setup();
    const props = card();
    const choice = screen.getByRole("combobox", { name: "Move Ada deal to" });
    expect(choice).toHaveValue("s1");
    expect(choice).toBeEnabled();
    expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual(["New", "Talking"]);
    await user.selectOptions(choice, "s2");
    expect(props.onChoose).toHaveBeenCalledWith("s2");
  });

  test("a deal with no stage offers a choice that says so, and the card names the deal it moves", () => {
    card({ stageId: null, title: "" });
    expect(screen.getByRole("combobox", { name: "Move Untitled deal to" })).toHaveValue("");
    expect(screen.getByRole("option", { name: "No stage yet" })).toBeDisabled();
  });

  test("while the board is busy the choice is disabled", () => {
    card({ busy: true });
    expect(screen.getByRole("combobox", { name: "Move Ada deal to" })).toBeDisabled();
  });

  test("a drag starts on the card", () => {
    const props = card();
    fireEvent.pointerDown(screen.getByRole("listitem"), { pointerId: 1, button: 0 });
    expect(props.onStart).toHaveBeenCalledTimes(1);
  });

  test("a viewer has no choice and no drag, only the stage the column says", () => {
    const props = card({ editable: false });
    expect(screen.queryByRole("combobox")).toBeNull();
    fireEvent.pointerDown(screen.getByRole("listitem"), { pointerId: 1, button: 0 });
    expect(props.onStart).not.toHaveBeenCalled();
  });
});

describe("a stage column", () => {
  const talking = { ...stages[1], total: "2500", expected: "900", count: 2, stale_count: 1, stale: [{ id: "d2", name: "Bo deal", days: 20 }] } as CrmStage;

  test("its head says the stage, its count, its total and its expected value in whole units", () => {
    render(
      <StageColumn stage={talking} dot="bg-series-1" currency="USD" staleDays={14} empty={false}>
        <li>One</li>
      </StageColumn>,
    );
    expect(screen.getByRole("heading", { name: /^Talking/ })).toBeInTheDocument();
    expect(screen.getByText("$2,500")).toBeInTheDocument();
    expect(screen.getByText("$900 expected")).toBeInTheDocument();
    expect(screen.getByText("One")).toBeInTheDocument();
  });

  test("the deals standing too long are counted in words, with the days set", () => {
    render(
      <StageColumn stage={talking} dot="bg-series-1" currency="USD" staleDays={14} empty={false}>
        <li>One</li>
      </StageColumn>,
    );
    expect(screen.getByText("1 deal stood longer than 14 days.")).toBeInTheDocument();
  });

  test("a column that may take a deal has a plus button, which adds to this stage", async () => {
    const user = userEvent.setup();
    const onAdd = vi.fn();
    render(
      <StageColumn stage={talking} dot="bg-series-1" currency="USD" staleDays={14} empty={false} onAdd={onAdd}>
        <li>One</li>
      </StageColumn>,
    );
    await user.click(screen.getByRole("button", { name: "New deal in Talking" }));
    expect(onAdd).toHaveBeenCalledTimes(1);
  });

  test("a column that may not take a deal has no plus button", () => {
    render(
      <StageColumn stage={talking} dot="bg-series-1" currency="USD" staleDays={14} empty={false}>
        <li>One</li>
      </StageColumn>,
    );
    expect(screen.queryByRole("button", { name: /^New deal in/ })).toBeNull();
  });

  test("an empty column says so, and a column with none standing too long says nothing about it", () => {
    const fresh = { ...stages[0], count: 0, total: "0", expected: "0", stale_count: 0, stale: [] } as CrmStage;
    render(
      <StageColumn stage={fresh} dot="bg-series-2" currency="USD" staleDays={14} empty>
        {null}
      </StageColumn>,
    );
    expect(screen.getByText("No deals")).toBeInTheDocument();
    expect(screen.queryByText(/stood longer/)).toBeNull();
  });
});

describe("the column of deals with no stage", () => {
  test("it says how many deals it holds, and holds its deals", () => {
    render(
      <NoStageColumn count={2}>
        <li>Dee deal</li>
      </NoStageColumn>,
    );
    expect(screen.getByRole("heading", { name: "No stage" })).toBeInTheDocument();
    expect(screen.getByText("2 deals with no stage yet. Move one to a stage to count it.")).toBeInTheDocument();
    expect(screen.getByText("Dee deal")).toBeInTheDocument();
  });
});
