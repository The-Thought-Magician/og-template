"use client";

import { useId, useRef, useState } from "react";
import { QuestionDialog } from "@/components/forms-app/question-dialog";
import { QuestionRow } from "@/components/forms-app/question-row";
import { useFocusAfter } from "@/components/forms-app/focus-after";
import { Talk } from "@/components/talk";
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
  placeQuestion,
  removePage,
  removeQuestion,
  replaceQuestion,
} from "@/lib/form-design";
import { questionsBefore, targetsAfter } from "@/lib/form-logic";

const MAX_PAGES = 30;
const MAX_QUESTIONS = 100;

/**
 * The questions of the page chosen above, with its words, and the page list. Every change is kept until Save.
 * After a change the focus goes to the place that took over, so a keyboard user does not lose their place.
 */
export function Builder({ design, index, disabled, onDesign, onPage }: { design: FormDesign; index: number; disabled: boolean; onDesign: (design: FormDesign) => void; onPage: (index: number) => void }) {
  const id = useId();
  const scope = useRef<HTMLElement>(null);
  const focusAfter = useFocusAfter(scope);
  const dragFrom = useRef<number | null>(null);
  const page = design.pages[index];
  const [editing, setEditing] = useState<number | null>(null);
  const [kind, setKind] = useState<FormQuestionKind>("text");
  const [label, setLabel] = useState("");
  const total = design.pages.reduce((sum, item) => sum + item.questions.length, 0);

  function add(event: React.FormEvent) {
    event.preventDefault();
    const question = newQuestion(kind, label.trim(), keysTaken(design));
    onDesign(addQuestion(design, index, question));
    setLabel("");
    focusAfter(`q-${question.key}`);
  }

  function move(at: number, delta: number) {
    const key = page.questions[at].key;
    focusAfter(`up-${key}`, `down-${key}`, `q-${key}`);
    onDesign(moveQuestion(design, index, at, delta));
  }

  function remove(at: number) {
    const neighbour = page.questions[at + 1] ?? page.questions[at - 1];
    focusAfter(neighbour ? `q-${neighbour.key}` : "add", "page");
    onDesign(removeQuestion(design, index, at));
  }

  function drop(to: number) {
    const from = dragFrom.current;
    dragFrom.current = null;
    if (from === null) return;
    focusAfter(`q-${page.questions[from].key}`);
    onDesign(placeQuestion(design, index, from, to));
  }

  return (
    <section ref={scope} aria-labelledby={`${id}-heading`} className="min-w-0">
      <h2 id={`${id}-heading`} className="text-lg font-medium">
        Questions
      </h2>
      <div className="mt-3 flex flex-wrap items-end gap-3">
        <div>
          <label htmlFor={`${id}-page`}>Page</label>
          <select id={`${id}-page`} data-focus="page" className="input block" value={index} disabled={disabled} onChange={(event) => onPage(Number(event.target.value))}>
            {design.pages.map((item, at) => (
              <option key={item.key} value={at}>
                {item.title ? `Page ${at + 1}: ${item.title}` : `Page ${at + 1}`}
              </option>
            ))}
          </select>
        </div>
        <button
          type="button"
          className="button-quiet"
          disabled={disabled || design.pages.length >= MAX_PAGES}
          onClick={() => {
            focusAfter("page");
            onDesign(addPage(design));
            onPage(design.pages.length);
          }}
        >
          Add a page
        </button>
        <button
          type="button"
          className="button-quiet"
          disabled={disabled || design.pages.length < 2 || page.questions.length > 0}
          onClick={() => {
            focusAfter("page");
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
          <Talk />
        </div>
        <div>
          <label htmlFor={`${id}-text`}>Page text</label>
          <textarea id={`${id}-text`} className="input w-full" rows={2} value={page.text} disabled={disabled} onChange={(event) => onDesign(editPage(design, index, { text: event.target.value }))} />
          <Talk />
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
            onMove={(delta) => move(at, delta)}
            onMoveToPage={(to) => {
              focusAfter("page");
              onDesign(moveQuestionToPage(design, index, at, to));
            }}
            onChange={() => setEditing(at)}
            onRemove={() => remove(at)}
            onDragStart={() => {
              dragFrom.current = at;
            }}
            onDragEnd={() => {
              dragFrom.current = null;
            }}
            onDrop={() => drop(at)}
          />
        ))}
      </ol>
      <form className="mt-6 panel grid gap-3" onSubmit={add} aria-labelledby={`${id}-add`}>
        <h3 id={`${id}-add`} data-focus="add" tabIndex={-1} className="font-medium">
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
        <Talk />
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
