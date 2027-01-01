"use client";

import { useId } from "react";
import { countedOnly, countedWords, groupWords, percentOf } from "@/lib/form-results";
import type { FormResults } from "@/lib/api";

export type QuestionCount = FormResults["questions"][number];

/**
 * One question's answers as bars, with the same numbers in a table beside them. The words of visitors and files
 * are only counted: they have no bars.
 */
export function QuestionResults({ question, names }: { question: QuestionCount; names: Record<string, string> }) {
  const id = useId();
  return (
    <section aria-labelledby={`${id}-heading`} className="panel mt-4 min-w-0">
      <h3 id={`${id}-heading`} className="font-medium">
        {question.label}
      </h3>
      {countedOnly(question.kind) ? (
        <p className="text-muted">{countedWords(question.answered)}</p>
      ) : (
        <>
          <p className="text-muted">{question.answered === 1 ? "1 answer" : `${question.answered} answers`}</p>
          {question.groups.length === 0 ? <p className="mt-2">No answers yet.</p> : <GroupTable question={question} names={names} />}
        </>
      )}
    </section>
  );
}

function GroupTable({ question, names }: { question: QuestionCount; names: Record<string, string> }) {
  const largest = Math.max(1, ...question.groups.map((group) => group.count));
  return (
    <div className="mt-2 overflow-x-auto">
      <table className="w-full text-left">
        <caption className="sr-only">Answers to {question.label}</caption>
        <thead>
          <tr>
            <th scope="col">Answer</th>
            <th scope="col">Count</th>
            <th scope="col">Share</th>
            <th scope="col">Chart</th>
          </tr>
        </thead>
        <tbody>
          {question.groups.map((group, at) => (
            <tr key={`${at}-${String(group.key)}`}>
              <td className="break-words">{groupWords(group.key, names)}</td>
              <td>{group.count}</td>
              <td>{percentOf(group.count, question.answered)}%</td>
              <td className="w-1/2">
                <div aria-hidden="true" className="h-3 rounded" style={{ width: `${(group.count / largest) * 100}%`, background: `var(--series-${(at % 6) + 1})` }} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
