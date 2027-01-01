"use client";

import { useId, useRef, useState } from "react";
import { Empty } from "@/components/empty";
import { Icon } from "@/components/icon";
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
 * A new question is filled in a side panel, so the list stays in place. After a change the focus goes to the
 * place that took over, so a keyboard user does not lose their place.
 */
export function Builder({ design, index, disabled, onDesign, onPage }: { design: FormDesign; index: number; disabled: boolean; onDesign: (design: FormDesign) => void; onPage: (index: number) => void }) {
  const id = useId();
  const scope = useRef<HTMLElement>(null);
  const focusAfter = useFocusAfter(scope);
  const dragFrom = useRef<number | null>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  const page = design.pages[index];
  // The question being changed, by its place on the page, or the new one being filled in.
  const [editing, setEditing] = useState<number | null>(null);
  const [adding, setAdding] = useState<FormQuestion | null>(null);
  const [menu, setMenu] = useState(false);
  // The page's title, text and removal sit behind Page settings, so the builder starts with the questions.
  const [settings, setSettings] = useState(false);
  const total = design.pages.reduce((sum, item) => sum + item.questions.length, 0);
  const full = total >= MAX_QUESTIONS;

  // The menu is gone once a kind is chosen, so the focus moves to its button first: the panel gives focus back there.
  function start(kind: FormQuestionKind) {
    setMenu(false);
    addButton.current?.focus();
    setAdding(newQuestion(kind, "", keysTaken(design)));
  }

  function move(at: number, delta: number) {
    const key = page.questions[at].key;
    focusAfter(`more-${key}`, `q-${key}`);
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
    <section ref={scope} aria-labelledby={`${id}-heading`} className="flex min-h-0 flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <h2 id={`${id}-heading`} className="text-base font-medium">
          Questions
        </h2>
        <div className="relative">
          {/* A plain list of buttons, so Tab moves through the kinds. The menu roles would promise arrow keys. */}
          <button
            ref={addButton}
            type="button"
            data-focus="add"
            aria-expanded={menu}
            aria-controls={`${id}-kinds`}
            className="button"
            disabled={disabled || full}
            onClick={() => setMenu(!menu)}
            onKeyDown={(event) => {
              if (event.key === "Escape") setMenu(false);
            }}
          >
            <Icon name="plus" />
            Add a question
          </button>
          {menu && (
            <div
              id={`${id}-kinds`}
              role="group"
              aria-label="Kind of question"
              className="absolute right-0 z-20 mt-1 grid w-60 max-w-[calc(100vw-2rem)] gap-0.5 rounded-lg border border-border bg-surface p-1 shadow-sm"
              onKeyDown={(event) => {
                if (event.key === "Escape") setMenu(false);
              }}
            >
              {(Object.keys(KIND_WORDS) as FormQuestionKind[]).map((item) => (
                <button key={item} type="button" className="list-row min-h-9 rounded-md py-1.5 pointer-coarse:min-h-11" onClick={() => start(item)}>
                  {KIND_WORDS[item]}
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
      {full && <p className="text-muted">A form has at most {MAX_QUESTIONS} questions.</p>}
      <div className="flex flex-wrap items-end gap-3">
        <div className="field">
          <label htmlFor={`${id}-page`}>Page</label>
          <select id={`${id}-page`} data-focus="page" className="input" value={index} disabled={disabled} onChange={(event) => onPage(Number(event.target.value))}>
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
        <button type="button" className="button-plain" aria-expanded={settings} aria-controls={`${id}-settings`} onClick={() => setSettings(!settings)}>
          Page settings
        </button>
      </div>
      {settings && (
        <div id={`${id}-settings`} className="grid gap-3">
          <div className="field">
            <label htmlFor={`${id}-title`}>Page title</label>
            <input id={`${id}-title`} className="input w-full" maxLength={200} value={page.title} disabled={disabled} onChange={(event) => onDesign(editPage(design, index, { title: event.target.value }))} />
            <Talk />
          </div>
          <div className="field">
            <label htmlFor={`${id}-text`}>Page text</label>
            <textarea id={`${id}-text`} className="input w-full" rows={2} value={page.text} disabled={disabled} onChange={(event) => onDesign(editPage(design, index, { text: event.target.value }))} />
            <Talk />
          </div>
          {page.questions.length > 0 && design.pages.length > 1 && <p className="text-muted">A page with questions cannot be removed. Move its questions first.</p>}
          <div>
            <button
              type="button"
              className="button-plain"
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
        </div>
      )}
      {page.questions.length === 0 ? (
        <Empty icon="clipboard-list" title="No questions on this page yet. Add one above." />
      ) : (
        <ol className="list">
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
      )}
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
      <QuestionDialog
        question={adding}
        adding
        earlier={questionsBefore(design, index, page.questions.length)}
        targets={targetsAfter(design, index)}
        quiz={design.quiz}
        onSave={(made: FormQuestion) => {
          onDesign(addQuestion(design, index, made));
          setAdding(null);
          focusAfter(`q-${made.key}`);
        }}
        onClose={() => setAdding(null)}
      />
    </section>
  );
}
