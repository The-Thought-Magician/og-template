"use client";

import { useSearchParams } from "next/navigation";

const MESSAGES = new Map([
  ["cancelled", "The sign-in was cancelled."],
  ["unverified", "That account has no verified email. Verify it there, or sign up with your email."],
]);

/** The reason a provider sign-in sent the visitor back to the log in page. */
export function SignInProblem() {
  const problem = useSearchParams().get("problem");
  if (!problem) return null;
  return (
    <p role="alert" className="mt-6 max-w-sm">
      {MESSAGES.get(problem) ?? "The sign-in did not work. Try again."}
    </p>
  );
}
