"use client";

import { useId, useRef, useState } from "react";

/** A button that asks once before it acts. */
export function Ask({
  label,
  name,
  question,
  yes,
  no,
  disabled,
  onYes,
}: {
  label: string;
  /** What a screen reader calls the button, when the label alone does not say which. */
  name?: string;
  question: string;
  yes: string;
  no: string;
  disabled: boolean;
  onYes: () => void;
}) {
  const [asking, setAsking] = useState(false);
  const asked = useRef(false);
  const id = useId();

  if (!asking)
    return (
      <button
        type="button"
        className="button-quiet self-start"
        aria-label={name}
        disabled={disabled}
        // Focus comes back here after the question.
        ref={(button) => {
          // While the change runs the button cannot take focus, so this waits for it.
          if (button && !button.disabled && asked.current) {
            button.focus();
            asked.current = false;
          }
        }}
        onClick={() => {
          asked.current = true;
          setAsking(true);
        }}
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
          onClick={() => {
            setAsking(false);
            onYes();
          }}
        >
          {yes}
        </button>
        <button type="button" className="button-quiet" autoFocus onClick={() => setAsking(false)}>
          {no}
        </button>
      </div>
    </div>
  );
}
