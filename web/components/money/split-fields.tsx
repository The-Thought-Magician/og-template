"use client";

import { useState } from "react";
import type { Person, Split } from "@/lib/api";
import { amountText, parseUnits, payerName } from "@/lib/money";

const MODES = { equal: "Equal", parts: "By parts", exact: "Exact amounts" } as const;
type Mode = keyof typeof MODES;

/** Whether the entry is split, how, and between whom. A typed amount that is not valid is sent as null, and the server says so. */
export function SplitFields({ value, onChange, people, decimals, disabled }: { value: Split | null; onChange: (split: Split | null) => void; people: Person[]; decimals: number; disabled: boolean }) {
  const [typed, setTyped] = useState<Record<string, string>>({});

  if (value === null)
    return (
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={false} disabled={disabled} onChange={() => onChange({ mode: "equal", people: people.map((person) => ({ user: person.user_id })) })} />
        Split this entry
      </label>
    );

  const mode = value.mode;
  const shared = (id: string) => value.people.find((item) => item.user === id);
  const start = (next: Mode) => (next === "parts" ? 1 : 0);

  function changeMode(next: Mode) {
    setTyped({});
    onChange({ mode: next, people: value!.people.map((item) => ({ user: item.user, ...(next === "equal" ? {} : { value: start(next) }) })) });
  }

  function toggle(id: string, on: boolean) {
    const rest = value!.people.filter((item) => item.user !== id);
    onChange({ mode, people: on ? [...rest, { user: id, ...(mode === "equal" ? {} : { value: start(mode) }) }] : rest });
  }

  function amount(id: string, text: string) {
    setTyped({ ...typed, [id]: text });
    const number = mode === "parts" ? (/^[1-9]\d*$/.test(text.trim()) ? Number(text) : null) : parseUnits(text, decimals);
    onChange({ mode, people: value!.people.map((item) => (item.user === id ? { user: id, value: number } : item)) });
  }

  return (
    <div className="flex flex-col gap-3">
      <label className="flex items-center gap-2">
        <input type="checkbox" checked disabled={disabled} onChange={() => onChange(null)} />
        Split this entry
      </label>
      <fieldset className="flex flex-col gap-3 border-l-2 border-border pl-4">
        <legend>How it is split</legend>
        <label className="flex flex-col gap-1">
          How
          <select className="input" disabled={disabled} value={mode} onChange={(event) => changeMode(event.target.value as Mode)}>
            {(Object.keys(MODES) as Mode[]).map((item) => (
              <option key={item} value={item}>
                {MODES[item]}
              </option>
            ))}
          </select>
        </label>
        {people.map((person) => {
          const current = shared(person.user_id);
          const name = payerName([person], person.user_id);
          const only = value.people.length === 1 && current !== undefined;
          const shown = typed[person.user_id] ?? (mode === "parts" ? String(current?.value ?? 1) : amountText(current?.value ?? 0, decimals));
          return (
            <div key={person.user_id} className="flex flex-wrap items-center gap-3">
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={current !== undefined} disabled={disabled || only} onChange={(event) => toggle(person.user_id, event.target.checked)} />
                {name}
              </label>
              {current !== undefined && mode === "parts" && (
                <label className="flex items-center gap-2">
                  Parts for {name}
                  <input className="input w-24" inputMode="numeric" disabled={disabled} value={shown} onChange={(event) => amount(person.user_id, event.target.value)} />
                </label>
              )}
              {current !== undefined && mode === "exact" && (
                <label className="flex items-center gap-2">
                  Amount for {name}
                  <input className="input w-32" inputMode="decimal" disabled={disabled} value={shown} onChange={(event) => amount(person.user_id, event.target.value)} />
                </label>
              )}
            </div>
          );
        })}
        {mode === "exact" && <p className="text-sm text-muted">The amounts must add up to the whole amount.</p>}
      </fieldset>
    </div>
  );
}
