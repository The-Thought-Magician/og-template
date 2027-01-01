import { KIND_WORDS } from "@/lib/form-design";
import type { FormDesign } from "@/lib/api";

/** The pages and questions of a form as a list, for a person who may read the form but not change it. */
export function Outline({ design }: { design: FormDesign }) {
  return (
    <section aria-labelledby="outline-heading" className="grid gap-4">
      <h2 id="outline-heading" className="text-lg font-medium">
        Questions
      </h2>
      <p>Only a member of the team can change the questions.</p>
      {design.pages.map((page, at) => (
        <section key={page.key} aria-label={page.title || `Page ${at + 1}`} className="panel">
          <h3 className="font-medium">{page.title ? `Page ${at + 1}: ${page.title}` : `Page ${at + 1}`}</h3>
          {page.text && <p className="mt-1">{page.text}</p>}
          {page.questions.length === 0 ? (
            <p className="mt-2 text-muted">This page is empty.</p>
          ) : (
            <ol className="mt-2 grid gap-1">
              {page.questions.map((question) => (
                <li key={question.key}>
                  {question.kind === "section" ? `Section: ${question.label}` : question.label} ({KIND_WORDS[question.kind]}
                  {question.required ? ", required" : ""})
                </li>
              ))}
            </ol>
          )}
        </section>
      ))}
    </section>
  );
}
