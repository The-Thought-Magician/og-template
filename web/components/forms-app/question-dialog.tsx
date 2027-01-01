"use client";

import { useId, useState } from "react";
import { Dialog } from "@/components/forms-app/dialog";
import { ListEditor } from "@/components/forms-app/list-editor";
import { LogicEditor, type Target } from "@/components/forms-app/logic-editor";
import { Talk } from "@/components/talk";
import type { FormQuestion } from "@/lib/api";
import { LIST_KINDS, problemWith } from "@/lib/form-design";
import { namesOf } from "@/lib/form-logic";

const MAX_ROWS = 20;

/** Changes the words, help, required mark, choices and rows of one question. Its kind does not change. */
export function QuestionDialog({
  question,
  earlier,
  targets,
  quiz,
  onSave,
  onClose,
}: {
  question: FormQuestion | null;
  earlier: FormQuestion[];
  targets: Target[];
  quiz: boolean;
  onSave: (question: FormQuestion) => void;
  onClose: () => void;
}) {
  return (
    <Dialog label="Change the question" open={question !== null} onClose={onClose}>
      {question && <Fields key={question.key} question={question} earlier={earlier} targets={targets} quiz={quiz} onSave={onSave} onClose={onClose} />}
    </Dialog>
  );
}

function Fields({ question, earlier, targets, quiz, onSave, onClose }: { question: FormQuestion; earlier: FormQuestion[]; targets: Target[]; quiz: boolean; onSave: (question: FormQuestion) => void; onClose: () => void }) {
  const id = useId();
  const [draft, setDraft] = useState(question);
  const [error, setError] = useState("");
  const section = question.kind === "section";
  const lists = LIST_KINDS.includes(question.kind);

  function save(event: React.FormEvent) {
    event.preventDefault();
    const trimmed: FormQuestion = {
      ...draft,
      label: draft.label.trim(),
      help: draft.help.trim(),
      required: section ? false : draft.required,
      choices: draft.choices.map((choice) => ({ ...choice, name: choice.name.trim() })),
      rows: draft.rows.map((row) => ({ ...row, label: row.label.trim() })),
    };
    const problem = problemWith(trimmed);
    if (problem) setError(problem);
    else onSave(trimmed);
  }

  return (
    <form className="grid gap-3" onSubmit={save}>
      <h2 className="text-lg font-medium">Change the question</h2>
      <label htmlFor={`${id}-label`}>{section ? "Title" : "Question"}</label>
      <input id={`${id}-label`} className="input" maxLength={200} value={draft.label} onChange={(event) => setDraft({ ...draft, label: event.target.value })} />
      <Talk />
      <label htmlFor={`${id}-help`}>{section ? "Text" : "Help text"}</label>
      <textarea id={`${id}-help`} className="input" rows={2} maxLength={500} value={draft.help} onChange={(event) => setDraft({ ...draft, help: event.target.value })} />
      <Talk />
      {!section && (
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={draft.required} onChange={(event) => setDraft({ ...draft, required: event.target.checked })} />
          Required
        </label>
      )}
      {quiz && (question.kind === "choice" || question.kind === "yes_no") && (
        <div className="grid gap-2">
          <label htmlFor={`${id}-right`}>Right answer</label>
          <select id={`${id}-right`} className="input" value={draft.correct ?? ""} onChange={(event) => setDraft({ ...draft, correct: event.target.value || null })}>
            <option value="">No right answer</option>
            {namesOf(draft).map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </div>
      )}
      <LogicEditor question={draft} earlier={earlier} targets={targets} onChange={(changes) => setDraft({ ...draft, ...changes })} />
      {lists && (
        <ListEditor
          legend="Choices"
          word="Choice"
          items={draft.choices}
          text={(choice) => choice.name}
          rename={(choice, name) => ({ ...choice, name })}
          add={() => ({ name: "", colour: "blue" })}
          max={Infinity}
          onChange={(choices) => setDraft({ ...draft, choices })}
        />
      )}
      {question.kind === "matrix" && (
        <ListEditor
          legend="Rows"
          word="Row"
          items={draft.rows}
          text={(row) => row.label}
          rename={(row, label) => ({ ...row, label })}
          add={() => ({ label: "" })}
          max={MAX_ROWS}
          onChange={(rows) => setDraft({ ...draft, rows })}
        />
      )}
      {error && <p role="alert">{error}</p>}
      <div className="flex gap-3">
        <button type="submit" className="button">
          Save the question
        </button>
        <button type="button" className="button-quiet" onClick={onClose}>
          Cancel
        </button>
      </div>
    </form>
  );
}
