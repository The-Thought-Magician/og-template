"use client";

import { useEffect, useId, useRef, useState } from "react";

/** A button that asks once before it acts. */
export function Ask({
  label,
  name,
  question,
  yes,
  no,
  disabled,
  plain,
  onYes,
}: {
  label: string;
  /** What a screen reader calls the button, when the label alone does not say which. */
  name?: string;
  question: string;
  yes: string;
  no: string;
  disabled: boolean;
  /** Shows the first button as a small action with no border, for a row of small actions. */
  plain?: boolean;
  /** Starts the change. When it returns a promise, focus goes back after that promise settles. */
  onYes: () => unknown;
}) {
  const [asking, setAsking] = useState(false);
  const [, setSettled] = useState(0);
  const button = useRef<HTMLButtonElement>(null);
  // Set when a question is answered and focus has not gone back yet.
  const back = useRef(false);
  const id = useId();

  // Runs after every render. Focus goes back only when the change is done, the button can take it,
  // and nothing else has the focus; then it is not asked for again.
  useEffect(() => {
    // A question is answered only when the button is shown, so it is there whenever focus is asked for.
    if (!back.current || button.current!.disabled) return;
    back.current = false;
    if (document.activeElement === document.body) button.current!.focus();
  });

  if (!asking)
    return (
      <button
        ref={button}
        type="button"
        className={plain ? "button-plain self-start" : "button-quiet self-start"}
        aria-label={name}
        disabled={disabled}
        onClick={() => setAsking(true)}
      >
        {label}
      </button>
    );
  return (
    <div role="group" aria-labelledby={id} className="flex flex-col gap-2">
      <p id={id}>{question}</p>
      <div className="flex flex-wrap gap-3">
        <button
          type="button"
          className="button"
          disabled={disabled}
          onClick={async () => {
            setAsking(false);
            await onYes();
            back.current = true;
            setSettled((count) => count + 1);
          }}
        >
          {yes}
        </button>
        <button
          type="button"
          className="button-quiet"
          autoFocus
          onClick={() => {
            back.current = true;
            setAsking(false);
          }}
        >
          {no}
        </button>
      </div>
    </div>
  );
}
