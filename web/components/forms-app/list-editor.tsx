"use client";

import { useId } from "react";

/** A list of names, such as the choices of a question or the rows of a grid. Each item keeps what it was when it is renamed. */
export function ListEditor<T>({
  legend,
  word,
  items,
  text,
  rename,
  add,
  max,
  onChange,
}: {
  legend: string;
  word: string;
  items: T[];
  text: (item: T) => string;
  rename: (item: T, name: string) => T;
  add: () => T;
  max: number;
  onChange: (items: T[]) => void;
}) {
  const id = useId();
  return (
    <fieldset className="grid gap-2">
      <legend>{legend}</legend>
      {items.map((item, at) => (
        <div key={at} className="flex items-center gap-2">
          <input
            id={`${id}-${at}`}
            aria-label={`${word} ${at + 1}`}
            className="input min-w-0 flex-1"
            maxLength={200}
            value={text(item)}
            onChange={(event) => onChange(items.map((old, i) => (i === at ? rename(old, event.target.value) : old)))}
          />
          <button type="button" className="button-quiet" onClick={() => onChange(items.filter((_, i) => i !== at))}>
            Remove {word.toLowerCase()} {at + 1}
          </button>
        </div>
      ))}
      {items.length < max && (
        <div>
          <button type="button" className="button-quiet" onClick={() => onChange([...items, add()])}>
            Add {word.toLowerCase()}
          </button>
        </div>
      )}
    </fieldset>
  );
}
