"use client";

import { useId, useRef } from "react";
import { useFocusAfter } from "@/components/forms-app/focus-after";
import type { FormQuestion, FormRuleOp, FormRuleValue } from "@/lib/api";
import { canHaveLogic, namesOf, opsFor, OP_WORDS, startValue, valueFrom } from "@/lib/form-logic";

export type Target = { key: string; label: string };

/** The rules of one question, said as sentences: when it is shown, and where an answer sends the visitor. */
export function LogicEditor({
  question,
  earlier,
  targets,
  onChange,
}: {
  question: FormQuestion;
  earlier: FormQuestion[];
  targets: Target[];
  onChange: (changes: Pick<FormQuestion, "show_when" | "logic">) => void;
}) {
  return (
    <div className="grid gap-4">
      <ShowRule question={question} earlier={earlier} onChange={(show_when) => onChange({ show_when, logic: question.logic })} />
      {canHaveLogic(question.kind) && <Rules question={question} targets={targets} onChange={(logic) => onChange({ show_when: question.show_when, logic })} />}
    </div>
  );
}

/** "Show this only when [question] [is] [value]". */
function ShowRule({ question, earlier, onChange }: { question: FormQuestion; earlier: FormQuestion[]; onChange: (rule: FormQuestion["show_when"]) => void }) {
  const id = useId();
  const rule = question.show_when;
  const sources = earlier.filter((item) => opsFor(item.kind).length > 0);
  const source = sources.find((item) => item.key === rule?.question);

  return (
    <fieldset className="grid gap-2">
      <legend className="font-medium">Show it</legend>
      <label htmlFor={`${id}-when`}>Show this only when</label>
      <select
        id={`${id}-when`}
        className="input"
        value={rule?.question ?? ""}
        onChange={(event) => {
          const picked = sources.find((item) => item.key === event.target.value);
          onChange(picked ? { question: picked.key, op: opsFor(picked.kind)[0], value: startValue(picked) } : null);
        }}
      >
        <option value="">Always, with no rule</option>
        {sources.map((item) => (
          <option key={item.key} value={item.key}>
            {item.label}
          </option>
        ))}
      </select>
      {rule && source && (
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor={`${id}-op`} className="sr-only">
            How the answer is tested
          </label>
          <select id={`${id}-op`} className="input" value={rule.op} onChange={(event) => onChange({ ...rule, op: event.target.value as FormRuleOp })}>
            {opsFor(source.kind).map((op) => (
              <option key={op} value={op}>
                {OP_WORDS[op]}
              </option>
            ))}
          </select>
          <Value id={`${id}-value`} question={source} value={rule.value} label="Value" onChange={(value) => onChange({ ...rule, value })} />
        </div>
      )}
    </fieldset>
  );
}

/** "When the answer [is] [value] go to [page]", one line for each rule. */
function Rules({ question, targets, onChange }: { question: FormQuestion; targets: Target[]; onChange: (logic: FormQuestion["logic"]) => void }) {
  const id = useId();
  const ops = opsFor(question.kind);
  const scope = useRef<HTMLFieldSetElement>(null);
  const focusAfter = useFocusAfter(scope);
  return (
    <fieldset ref={scope} className="grid gap-2">
      <legend className="font-medium">Go to a page</legend>
      {question.logic.map((rule, at) => (
        <div key={at} className="flex flex-wrap items-center gap-2">
          <span>When the answer</span>
          <label htmlFor={`${id}-${at}-op`} className="sr-only">
            How the answer is tested
          </label>
          <select
            id={`${id}-${at}-op`}
            data-focus={`rule-${at}`}
            className="input"
            value={rule.op}
            onChange={(event) => onChange(question.logic.map((old, i) => (i === at ? { ...old, op: event.target.value as FormRuleOp } : old)))}
          >
            {ops.map((op) => (
              <option key={op} value={op}>
                {OP_WORDS[op]}
              </option>
            ))}
          </select>
          <Value id={`${id}-${at}-value`} question={question} value={rule.value} label="Answer" onChange={(value) => onChange(question.logic.map((old, i) => (i === at ? { ...old, value } : old)))} />
          <label htmlFor={`${id}-${at}-goto`}>go to</label>
          <select
            id={`${id}-${at}-goto`}
            className="input"
            value={rule.goto}
            onChange={(event) => onChange(question.logic.map((old, i) => (i === at ? { ...old, goto: event.target.value } : old)))}
          >
            {targets.map((target) => (
              <option key={target.key} value={target.key}>
                {target.label}
              </option>
            ))}
          </select>
          <button
            type="button"
            className="button-quiet"
            onClick={() => {
              focusAfter(`rule-${at}`, `rule-${at - 1}`, "add-rule");
              onChange(question.logic.filter((_, i) => i !== at));
            }}
          >
            Remove rule {at + 1}
          </button>
        </div>
      ))}
      <div>
        <button
          type="button"
          data-focus="add-rule"
          className="button-quiet"
          onClick={() => {
            focusAfter(`rule-${question.logic.length}`, "add-rule");
            onChange([...question.logic, { op: ops[0], value: startValue(question), goto: targets[0].key }]);
          }}
        >
          Add a rule
        </button>
      </div>
    </fieldset>
  );
}

/** The value a rule tests, as a tick, a choice, a number or words, by the kind of the question it tests. */
function Value({ id, question, value, label, onChange }: { id: string; question: FormQuestion; value: FormRuleValue; label: string; onChange: (value: FormRuleValue) => void }) {
  const names = namesOf(question);
  if (question.kind === "checkbox") {
    return (
      <select id={id} aria-label={label} className="input" value={String(value)} onChange={(event) => onChange(valueFrom("checkbox", event.target.value))}>
        <option value="true">Ticked</option>
        <option value="false">Not ticked</option>
      </select>
    );
  }
  if (names.length > 0) {
    return (
      <select id={id} aria-label={label} className="input" value={String(value)} onChange={(event) => onChange(event.target.value)}>
        {names.map((name) => (
          <option key={name} value={name}>
            {name}
          </option>
        ))}
      </select>
    );
  }
  const numeric = question.kind === "scale" || question.kind === "number" || question.kind === "rating";
  return (
    <input id={id} aria-label={label} className="input" type={numeric ? "number" : "text"} value={String(value)} onChange={(event) => onChange(valueFrom(question.kind, event.target.value))} />
  );
}
