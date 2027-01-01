"use client";

import { useId, useState } from "react";
import { QuestionDialog } from "@/components/forms-app/question-dialog";
import { QuestionRow } from "@/components/forms-app/question-row";
import type { FormDesign, FormQuestion, FormQuestionKind } from "@/lib/api";
import {
  addPage,
  addQuestion,
  editPage,
  keysTaken,
  KIND_WORDS,
  moveQuestion,
  moveQuestionToPage,
  newQuestion,
  removePage,
  removeQuestion,
  replaceQuestion,
} from "@/lib/form-design";
import { questionsBefore, targetsAfter } from "@/lib/form-logic";

const MAX_PAGES = 30;
const MAX_QUESTIONS = 100;

/** The questions of the page chosen above, with its words, and the page list. Every change is kept until Save. */
export function Builder({ design, index, disabled, onDesign, onPage }: { design: FormDesign; index: number; disabled: boolean; onDesign: (design: FormDesign) => void; onPage: (index: number) => void }) {
  const id = useId();
  const page = design.pages[index];
  const [editing, setEditing] = useState<number | null>(null);
  const [kind, setKind] = useState<FormQuestionKind>("text");
  const [label, setLabel] = useState("");
  const total = design.pages.reduce((sum, item) => sum + item.questions.length, 0);

  function add(event: React.FormEvent) {
    event.preventDefault();
    const words = label.trim();
    onDesign(addQuestion(design, index, newQuestion(kind, words, keysTaken(design))));
    setLabel("");
  }

  return (
    <section aria-labelledby={`${id}-heading`} className="min-w-0">
      <h2 id={`${id}-heading`} className="text-lg font-medium">
        Questions
      </h2>
      <div className="mt-3 flex flex-wrap items-end gap-3">
        <div>
          <label htmlFor={`${id}-page`}>Page</label>
          <select id={`${id}-page`} className="input block" value={index} disabled={disabled} onChange={(event) => onPage(Number(event.target.value))}>
            {design.pages.map((item, at) => (
              <option key={item.key} value={at}>
                {item.title ? `Page ${at + 1}: ${item.title}` : `Page ${at + 1}`}
              </option>
            ))}
          </select>
        </div>
        <button type="button" className="button-quiet" disabled={disabled || design.pages.length >= MAX_PAGES} onClick={() => { onDesign(addPage(design)); onPage(design.pages.length); }}>
          Add a page
        </button>
        <button
          type="button"
          className="button-quiet"
          disabled={disabled || design.pages.length < 2 || page.questions.length > 0}
          onClick={() => {
            onDesign(removePage(design, index));
            onPage(Math.max(0, index - 1));
          }}
        >
          Remove this page
        </button>
      </div>
      {page.questions.length > 0 && design.pages.length > 1 && <p className="mt-2 text-muted">A page with questions cannot be removed. Move its questions first.</p>}
      <div className="mt-3 grid gap-3">
        <div>
          <label htmlFor={`${id}-title`}>Page title</label>
          <input id={`${id}-title`} className="input w-full" maxLength={200} value={page.title} disabled={disabled} onChange={(event) => onDesign(editPage(design, index, { title: event.target.value }))} />
        </div>
        <div>
          <label htmlFor={`${id}-text`}>Page text</label>
          <textarea id={`${id}-text`} className="input w-full" rows={2} value={page.text} disabled={disabled} onChange={(event) => onDesign(editPage(design, index, { text: event.target.value }))} />
        </div>
      </div>
      {page.questions.length === 0 && <p className="mt-4">No questions on this page yet. Add one below.</p>}
      <ol className="mt-4 grid gap-3">
        {page.questions.map((question, at) => (
          <QuestionRow
            key={question.key}
            question={question}
            first={at === 0}
            last={at === page.questions.length - 1}
            pages={design.pages.length}
            page={index}
            disabled={disabled}
            onMove={(delta) => onDesign(moveQuestion(design, index, at, delta))}
            onMoveToPage={(to) => onDesign(moveQuestionToPage(design, index, at, to))}
            onChange={() => setEditing(at)}
            onRemove={() => onDesign(removeQuestion(design, index, at))}
          />
        ))}
      </ol>
      <form className="mt-6 panel grid gap-3" onSubmit={add} aria-labelledby={`${id}-add`}>
        <h3 id={`${id}-add`} className="font-medium">
          Add a question
        </h3>
        <label htmlFor={`${id}-kind`}>Kind of question</label>
        <select id={`${id}-kind`} className="input" value={kind} disabled={disabled} onChange={(event) => setKind(event.target.value as FormQuestionKind)}>
          {(Object.keys(KIND_WORDS) as FormQuestionKind[]).map((item) => (
            <option key={item} value={item}>
              {KIND_WORDS[item]}
            </option>
          ))}
        </select>
        <label htmlFor={`${id}-label`}>Question</label>
        <input id={`${id}-label`} className="input" maxLength={200} value={label} disabled={disabled} onChange={(event) => setLabel(event.target.value)} />
        {total >= MAX_QUESTIONS && <p>A form has at most {MAX_QUESTIONS} questions.</p>}
        <div>
          <button type="submit" className="button" disabled={disabled || label.trim() === "" || total >= MAX_QUESTIONS}>
            Add question
          </button>
        </div>
      </form>
      <QuestionDialog
        question={editing === null ? null : page.questions[editing]}
        earlier={questionsBefore(design, index, editing ?? 0)}
        targets={targetsAfter(design, index)}
        quiz={design.quiz}
        onSave={(changed: FormQuestion) => {
          onDesign(replaceQuestion(design, index, editing as number, changed));
          setEditing(null);
        }}
        onClose={() => setEditing(null)}
      />
    </section>
  );
}
