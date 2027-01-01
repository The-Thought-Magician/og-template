"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AnswersList } from "@/components/forms-app/answers-list";
import { Empty } from "@/components/empty";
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
      <p role="alert">
        {error}
      </p>
    );
  }
  if (!results) {
    return (
      <p role="status">
        Loading
      </p>
    );
  }

  const names = choiceNames(design);
  const active = results.days.filter((day) => day.started + day.finished + day.answers > 0);
  // The bar of the question where most people left is the full width; the others are shares of it.
  const maxLeft = Math.max(1, ...Object.values(results.counts.left));

  return (
    <div className="grid gap-8">
      <section aria-labelledby="results-counts" className="grid gap-2">
        <h2 id="results-counts" className="sr-only">
          Visits
        </h2>
        <dl className="grid grid-cols-3 divide-x divide-border overflow-hidden rounded-lg border border-border">
          {[
            ["Started", results.counts.started],
            ["Finished", results.counts.finished],
            ["Answers", results.counts.answers],
          ].map(([label, value]) => (
            <div key={label} className="p-3 sm:p-4">
              <dt className="text-xs text-muted">{label}</dt>
              <dd className="text-xl tabular-nums">{value}</dd>
            </div>
          ))}
        </dl>
      </section>
      {/* With no answers at all, the sections would each say there is nothing; one line says it instead. */}
      {results.counts.answers === 0 && results.questions.every((question) => question.answered === 0) ? (
        <Empty icon="chart-column" title="No answers yet." />
      ) : (
        <>
        <section aria-labelledby="results-left" className="grid gap-2">
          <h2 id="results-left" className="text-base font-medium">
            Where people left
          </h2>
          {Object.keys(results.counts.left).length === 0 ? (
            <Empty icon="chart-column" title="Nobody has left at a question." />
          ) : (
            <ul className="list">
              {Object.entries(results.counts.left).map(([key, count]) => (
                <li key={key} className="grid gap-1 px-3 py-2">
                  <span className="flex items-center justify-between gap-3">
                    <span className="min-w-0 break-words">{results.questions.find((question) => question.key === key)?.label ?? key}</span>
                    <span className="tabular-nums">{count}</span>
                  </span>
                  <span aria-hidden="true" className="block h-1 overflow-hidden rounded-full bg-border">
                    <span className="block h-full rounded-full bg-accent" style={{ width: `${(count / maxLeft) * 100}%` }} />
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
        <section aria-labelledby="results-days" className="grid gap-2">
          <h2 id="results-days" className="text-base font-medium">
            By day
          </h2>
          {active.length === 0 ? (
            <p>Nothing in the last 90 days.</p>
          ) : (
            <div className="overflow-x-auto">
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
          <h2 id="results-single" className="text-base font-medium">
            Single answers
          </h2>
          <AnswersList tableId={tableId} design={design} />
        </section>
        <section aria-labelledby="results-questions" className="grid gap-2">
          <h2 id="results-questions" className="text-base font-medium">
            Questions
          </h2>
          {results.questions.length === 0 && <p>No questions with answers yet.</p>}
          {results.questions.map((question) => (
            <QuestionResults key={question.key} question={question} names={names} />
          ))}
        </section>
        </>
      )}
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
