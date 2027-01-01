"use client";

import { notFound } from "next/navigation";
import { useState } from "react";
import { useSession } from "@/components/session";
import { formVisit, type FormThanks } from "@/lib/api";
import { useFragmentToken, useIsClient } from "@/lib/fragment-token";

/** Confirms an answer sent from a link in an email. Nothing is confirmed until the button is pressed, so a mail scanner that opens the link does not send it. */
export default function Confirm() {
  const ready = useIsClient();
  const { config } = useSession();
  if (!config.forms_app) notFound();
  return <div className="px-4 py-10">{ready && <ConfirmAnswer />}</div>;
}

function ConfirmAnswer() {
  const token = useFragmentToken();
  const { fail } = useSession();
  const [thanks, setThanks] = useState<FormThanks | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  if (token === null) {
    return (
      <p role="alert" className="mt-6">
        This link is not complete. Open the link from your email again.
      </p>
    );
  }

  async function confirm() {
    setBusy(true);
    setProblem("");
    try {
      setThanks(await formVisit.confirm(token as string));
    } catch (failure) {
      setProblem(fail(failure));
      setBusy(false);
    }
  }

  if (thanks) {
    return (
      <p role="status" className="mt-6">
        {thanks.thanks}
      </p>
    );
  }
  return (
    <div className="panel mt-6 flex max-w-sm flex-col gap-4">
      <h1>Confirm your answer</h1>
      <p>Press the button to send your answer. Nothing is sent until you do.</p>
      {problem && <p role="alert">{problem}</p>}
      <button type="button" className="button self-start" disabled={busy} onClick={() => void confirm()}>
        Confirm my answer
      </button>
    </div>
  );
}
