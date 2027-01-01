"use client";

import { useEffect, useRef } from "react";
import { leaveTo } from "@/lib/form-visit";
import type { FormDesign, FormQuestion, FormThanks } from "@/lib/api";

const WAIT_MS = 3000;
// The server's sentence after a form is sent. A thank-you page with no words of its own does not say thank you twice.
const SENT = "Thank you. Your answer is in.";

/** The end page: its title and text, the score and the right answers when sent, and the address to go to. */
export function VisitEnd({ design, thanks, questions }: { design: FormDesign; thanks: FormThanks; questions: FormQuestion[] }) {
  // Only an https address is followed, and only after the page has been read for a while.
  const goTo = design.go_to?.startsWith("https://") ? design.go_to : null;

  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);

  useEffect(() => {
    if (!goTo) return;
    const timer = setTimeout(() => leaveTo(goTo), WAIT_MS);
    return () => clearTimeout(timer);
  }, [goTo]);

  const status = thanks.thanks === SENT && design.end.title === "Thank you" && !design.end.text ? "Your answer is in." : thanks.thanks;

  return (
    <>
      <h1 tabIndex={-1} ref={heading}>
        {design.end.title}
      </h1>
      {design.end.text && <p className="mt-4 whitespace-pre-line">{design.end.text}</p>}
      <p role="status" className="mt-6">
        {status}
      </p>
      {thanks.score !== undefined && (
        <p className="mt-4">
          Your score: {thanks.score} of {thanks.out_of}.
        </p>
      )}
      {thanks.right && (
        <ul className="mt-4 grid gap-1">
          {Object.entries(thanks.right).map(([key, name]) => (
            <li key={key}>
              {questions.find((question) => question.key === key)?.label ?? key}: {name}
            </li>
          ))}
        </ul>
      )}
      {goTo && (
        <p className="mt-6">
          <a href={goTo} rel="noreferrer" className="link">
            Go on
          </a>{" "}
          You will go there by yourself in 3 seconds.
        </p>
      )}
    </>
  );
}
