"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AnswersList } from "@/components/forms-app/answers-list";
import { QuestionResults } from "@/components/forms-app/question-results";
import { useSession } from "@/components/session";
import { type ApiError, formApps, type FormDesign, type FormResults } from "@/lib/api";
import { choiceNames, downloadAnswers } from "@/lib/form-results";

/** What the people who came to the form did: the counts, where they left, each question's answers, and the CSV. */
export function Results({ formId, bookId, tableId, title, design }: { formId: string; bookId: string; tableId: string; title: string; design: FormDesign }) {
  const { fail } = useSession();
  const [results, setResults] = useState<FormResults | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    formApps.results(formId).then(setResults, (failure: ApiError) => setError(fail(failure)));
  }, [formId, fail]);

  async function download() {
    setBusy(true);
    setProblem("");
    try {
      await downloadAnswers(tableId, title);
    } catch (failure) {
      setProblem(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  if (error) {
    return (
      <p role="alert" className="mt-4">
        {error}
      </p>
    );
  }
  if (!results) {
    return (
      <p role="status" className="mt-4">
        Loading
      </p>
    );
  }

  const names = choiceNames(design);
  const active = results.days.filter((day) => day.started + day.finished + day.answers > 0);

  return (
    <div className="grid gap-8">
      <section aria-labelledby="results-counts">
        <h2 id="results-counts" className="text-lg font-medium">
          Visits
        </h2>
        <ul className="mt-2 grid gap-1">
          <li>Started: {results.counts.started}</li>
          <li>Finished: {results.counts.finished}</li>
          <li>Answers: {results.counts.answers}</li>
        </ul>
      </section>
      <section aria-labelledby="results-left">
        <h2 id="results-left" className="text-lg font-medium">
          Where people left
        </h2>
        {Object.keys(results.counts.left).length === 0 ? (
          <p className="mt-2">Nobody has left at a question.</p>
        ) : (
          <table className="mt-2 w-full text-left">
            <thead>
              <tr>
                <th scope="col">Question</th>
                <th scope="col">Left here</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(results.counts.left).map(([key, count]) => (
                <tr key={key}>
                  <td>{results.questions.find((question) => question.key === key)?.label ?? key}</td>
                  <td>{count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      <section aria-labelledby="results-days">
        <h2 id="results-days" className="text-lg font-medium">
          By day
        </h2>
        {active.length === 0 ? (
          <p className="mt-2">Nothing in the last 90 days.</p>
        ) : (
          <div className="mt-2 overflow-x-auto">
            <table className="w-full text-left">
              <thead>
                <tr>
                  <th scope="col">Day</th>
                  <th scope="col">Started</th>
                  <th scope="col">Finished</th>
                  <th scope="col">Answers</th>
                </tr>
              </thead>
              <tbody>
                {active.map((day) => (
                  <tr key={day.day}>
                    <td>{day.day}</td>
                    <td>{day.started}</td>
                    <td>{day.finished}</td>
                    <td>{day.answers}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <section aria-labelledby="results-single" className="grid gap-2">
        <h2 id="results-single" className="text-lg font-medium">
          Single answers
        </h2>
        <AnswersList tableId={tableId} design={design} />
      </section>
      <section aria-labelledby="results-questions" className="grid gap-2">
        <h2 id="results-questions" className="text-lg font-medium">
          Questions
        </h2>
        {results.questions.length === 0 && <p>No questions with answers yet.</p>}
        {results.questions.map((question) => (
          <QuestionResults key={question.key} question={question} names={names} />
        ))}
      </section>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className="button" disabled={busy} onClick={() => void download()}>
          Download the answers as CSV
        </button>
        <Link href={`/tables/${bookId}?table=${tableId}`} className="link">
          Open the answers in the table
        </Link>
        {problem && <p role="alert">{problem}</p>}
      </div>
    </div>
  );
}
