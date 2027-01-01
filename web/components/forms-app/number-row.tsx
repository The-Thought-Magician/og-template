"use client";

/** The numbers a scale and a rating offer: a scale from 0 to 10, a rating from 1 to 5. */
export const NUMBERS = { scale: { from: 0, to: 10 }, rating: { from: 1, to: 5 } };

/**
 * The boxes of a scale or a rating: one radio button for each number, drawn as a box 44 px high that wraps on a
 * phone. Each is a real radio button, so the keyboard and a screen reader get the numbers.
 */
export function NumberRow({ name, from, to, value, disabled, onChange }: { name: string; from: number; to: number; value?: unknown; disabled?: boolean; onChange?: (value: number) => void }) {
  const numbers = Array.from({ length: to - from + 1 }, (_, at) => from + at);
  return (
    <div className="flex flex-wrap gap-2">
      {numbers.map((number) => (
        <label
          key={number}
          className="flex min-h-11 min-w-11 cursor-pointer items-center justify-center rounded-lg border border-control px-3 has-[:checked]:bg-accent has-[:checked]:text-accent-foreground has-[:disabled]:cursor-default has-[:disabled]:opacity-60 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-accent"
        >
          <input type="radio" name={name} value={number} checked={value === number} disabled={disabled} className="sr-only" onChange={() => onChange?.(number)} />
          {number}
        </label>
      ))}
    </div>
  );
}
