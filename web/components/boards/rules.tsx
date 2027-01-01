"use client";

import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { Icon } from "@/components/icon";
import { SidePanel } from "@/components/side-panel";
import { useSession } from "@/components/session";
import { api, type ApiError, type Board, type Rule, type RuleAction, type RuleTrigger } from "@/lib/api";
import { personName } from "@/lib/boards";
import { canChange } from "./card-parts";
import type { Act } from "./use-board";

const MAX_DAYS = 365;

/** A rule in words: when the trigger happens, then the action. A list or label is named; a person is named too. */
export function ruleSentence(rule: Rule, board: Board): string {
  return `${whenWords(rule.trigger, board)}, ${thenWords(rule.action, board)}.`;
}

// A list that was archived after the rule was made is no longer in the board's lists.
function listName(board: Board, id: string): string {
  return board.lists.find((list) => list.id === id)?.title ?? "an archived list";
}

// A label that was deleted after the rule was made is no longer in the board's labels.
function labelName(board: Board, id: string): string {
  return board.labels.find((label) => label.id === id)?.name ?? "a deleted label";
}

// A person who left the board after the rule was made is no longer in the board's people.
function personText(board: Board, id: string): string {
  const person = board.people.find((item) => item.user_id === id);
  return person ? personName(person) : "someone who left";
}

function whenWords(trigger: RuleTrigger, board: Board): string {
  switch (trigger.kind) {
    case "created":
      return `When a card is created in ${listName(board, trigger.list_id)}`;
    case "moved":
      return `When a card is moved to ${listName(board, trigger.list_id)}`;
    case "labelled":
      return `When a card gets the label ${labelName(board, trigger.label_id)}`;
    case "checklists_done":
      return trigger.list_id ? `When a card's checklists are all done in ${listName(board, trigger.list_id)}` : "When a card's checklists are all done";
  }
}

function thenWords(action: RuleAction, board: Board): string {
  switch (action.kind) {
    case "move":
      return `move it to ${listName(board, action.to_list_id)}`;
    case "label":
      return `add the label ${labelName(board, action.with_label_id)}`;
    case "unlabel":
      return `remove the label ${labelName(board, action.with_label_id)}`;
    case "assign":
      return `assign ${personText(board, action.user_id)}`;
    case "tick":
      return "tick all its items";
    case "done":
      return "mark the due date done";
    case "due_in":
      return action.days === 0 ? "set the due date to today" : `set the due date in ${action.days} ${action.days === 1 ? "day" : "days"}`;
    case "archive":
      return "archive it";
  }
}

/** What the form holds. An empty string is a choice not made yet. */
type Form = {
  when: RuleTrigger["kind"] | "";
  list: string;
  label: string;
  then: RuleAction["kind"] | "";
  toList: string;
  withLabel: string;
  person: string;
  days: string;
};

const blank: Form = { when: "", list: "", label: "", then: "", toList: "", withLabel: "", person: "", days: "1" };

function dayCount(text: string): number | null {
  const days = Number(text);
  return text.trim() !== "" && Number.isInteger(days) && days >= 0 && days <= MAX_DAYS ? days : null;
}

function triggerOf(form: Form): RuleTrigger | null {
  switch (form.when) {
    case "created":
    case "moved":
      return form.list ? { kind: form.when, list_id: form.list } : null;
    case "labelled":
      return form.label ? { kind: "labelled", label_id: form.label } : null;
    case "checklists_done":
      return { kind: "checklists_done", list_id: form.list || null };
    default:
      return null;
  }
}

function actionOf(form: Form): RuleAction | null {
  switch (form.then) {
    case "move":
      return form.toList ? { kind: "move", to_list_id: form.toList } : null;
    case "label":
      return form.withLabel ? { kind: "label", with_label_id: form.withLabel } : null;
    case "unlabel":
      return form.withLabel ? { kind: "unlabel", with_label_id: form.withLabel } : null;
    case "assign":
      return form.person ? { kind: "assign", user_id: form.person } : null;
    case "due_in": {
      const days = dayCount(form.days);
      return days === null ? null : { kind: "due_in", days };
    }
    case "tick":
    case "done":
    case "archive":
      return { kind: form.then };
    default:
      return null;
  }
}

/** The body to send, or null while a choice the rule needs is missing. */
function ruleBody(form: Form): { trigger: RuleTrigger; action: RuleAction } | null {
  const trigger = triggerOf(form);
  const action = actionOf(form);
  return trigger && action ? { trigger, action } : null;
}

export function Rules({ board, version, act }: { board: Board; version: number; act: Act }) {
  const { fail } = useSession();
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [error, setError] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  // The form for a new rule is in a panel, so that the list of rules is what the page shows.
  const [making, setMaking] = useState(false);

  useEffect(() => {
    let ignore = false;
    api<Rule[]>("GET", `/api/boards/${board.id}/rules`).then(
      (answer) => {
        if (ignore) return;
        setRules(answer);
        setError("");
      },
      (failure: ApiError) => {
        if (!ignore) setError(fail(failure));
      },
    );
    return () => {
      ignore = true;
    };
  }, [board.id, version, fail]);

  async function remove(rule: Rule) {
    const worked = await act(() => api("DELETE", `/api/rules/${rule.id}`), "Deleted the rule.");
    // The row goes, so the focus goes to the heading that stays.
    if (worked) heading.current?.focus();
  }

  const editable = canChange(board);
  return (
    <section aria-label="Rules" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 ref={heading} tabIndex={-1} className="text-base font-medium">
          Rules
        </h2>
        {editable && (
          <button type="button" className="button" onClick={() => setMaking(true)}>
            <Icon name="plus" />
            New rule
          </button>
        )}
      </div>
      <p className="text-sm text-muted">A rule never starts another rule.</p>
      {error && <p role="alert">{error}</p>}
      {!rules && !error && <p>Loading</p>}
      {rules &&
        (rules.length === 0 ? (
          <p>No rules yet.</p>
        ) : (
          <ul className="list">
            {rules.map((rule) => {
              const sentence = ruleSentence(rule, board);
              return (
                <li key={rule.id} className="flex flex-wrap items-center justify-between gap-3 px-3 py-2.5">
                  <span>{sentence}</span>
                  {editable && (
                    <button type="button" className="button-quiet" aria-label={`Delete rule: ${sentence}`} onClick={() => remove(rule)}>
                      Delete
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        ))}
      {editable && (
        <SidePanel title="New rule" open={making} onClose={() => setMaking(false)}>
          <RuleForm board={board} act={act} onDone={() => setMaking(false)} />
        </SidePanel>
      )}
    </section>
  );
}

function RuleForm({ board, act, onDone }: { board: Board; act: Act; onDone: () => void }) {
  const [form, setForm] = useState<Form>(blank);
  const daysId = useId();
  const [sending, setSending] = useState(false);
  const body = ruleBody(form);
  const lists = board.lists.map((list) => [list.id, list.title] as const);
  const labels = board.labels.map((label) => [label.id, label.name] as const);
  const people = board.people.map((person) => [person.user_id, personName(person)] as const);

  function set(change: Partial<Form>) {
    setForm({ ...form, ...change });
  }

  async function make(event: FormEvent) {
    event.preventDefault();
    // The button is off while the body is null, so it is never null here.
    setSending(true);
    const worked = await act(() => api("POST", `/api/boards/${board.id}/rules`, body!), "Made the rule.");
    setSending(false);
    // The form is emptied and its panel shut only when the rule was made, so a failure keeps the choices.
    if (worked) {
      setForm(blank);
      onDone();
    }
  }

  return (
    <form onSubmit={make} className="flex flex-col gap-4" aria-label="Make a rule">
      <div className="flex flex-wrap items-end gap-4">
        <Pick label="When" value={form.when} blank="Choose" options={whens} onChange={(value) => set({ when: value as Form["when"] })} />
        {(form.when === "created" || form.when === "moved") && <Pick label="List" value={form.list} blank="Choose a list" options={lists} onChange={(list) => set({ list })} />}
        {form.when === "checklists_done" && <Pick label="List" value={form.list} blank="Any list" options={lists} onChange={(list) => set({ list })} />}
        {form.when === "labelled" && <Pick label="Label" value={form.label} blank="Choose a label" options={labels} onChange={(label) => set({ label })} />}
      </div>
      <div className="flex flex-wrap items-end gap-4">
        <Pick label="Then" value={form.then} blank="Choose" options={thens} onChange={(value) => set({ then: value as Form["then"] })} />
        {form.then === "move" && <Pick label="Move to" value={form.toList} blank="Choose a list" options={lists} onChange={(toList) => set({ toList })} />}
        {(form.then === "label" || form.then === "unlabel") && (
          <Pick label="Which label" value={form.withLabel} blank="Choose a label" options={labels} onChange={(withLabel) => set({ withLabel })} />
        )}
        {form.then === "assign" && <Pick label="Person" value={form.person} blank="Choose a person" options={people} onChange={(person) => set({ person })} />}
        {form.then === "due_in" && (
          <div className="flex flex-col gap-1 text-sm">
            <label htmlFor={daysId}>Days from now</label>
            <input id={daysId} type="number" min={0} max={MAX_DAYS} step={1} className="input w-24" value={form.days} onChange={(event) => set({ days: event.target.value })} />
          </div>
        )}
      </div>
      <button type="submit" className="button self-start" disabled={!body || sending}>
        Make the rule
      </button>
    </form>
  );
}

const whens: [string, string][] = [
  ["created", "a card is created in"],
  ["moved", "a card is moved to"],
  ["labelled", "a card gets the label"],
  ["checklists_done", "a card's checklists are all done"],
];

const thens: [string, string][] = [
  ["move", "move it to"],
  ["label", "add the label"],
  ["unlabel", "remove the label"],
  ["assign", "assign"],
  ["tick", "tick all its items"],
  ["done", "mark the due date done"],
  ["due_in", "set the due date"],
  ["archive", "archive it"],
];

/** A select with its label. The blank option is the choice not made yet. */
function Pick({ label, value, blank, options, onChange }: { label: string; value: string; blank: string; options: readonly (readonly [string, string])[]; onChange: (value: string) => void }) {
  const id = useId();
  return (
    <div className="flex flex-col gap-1 text-sm">
      <label htmlFor={id}>{label}</label>
      <select id={id} className="input" value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">{blank}</option>
        {options.map(([optionValue, text]) => (
          <option key={optionValue} value={optionValue}>
            {text}
          </option>
        ))}
      </select>
    </div>
  );
}
