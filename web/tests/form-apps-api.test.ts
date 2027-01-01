import { expect, test } from "vitest";
import { formApps, formVisit, type FormDesign } from "@/lib/api";
import { json, serve } from "./server";

const design: FormDesign = {
  pages: [],
  step: "question",
  colour: "blue",
  cover: "",
  button: "Send",
  end: { title: "Thank you", text: "" },
  go_to: null,
  opens_at: null,
  closes_at: null,
  most_answers: null,
  one_answer_an_email: false,
  closed_text: "This form is closed.",
  quiz: false,
  quiz_answers: false,
  embed_sites: [],
};

test("reads and makes form apps on their routes", async () => {
  const calls = serve({
    "GET /api/teams/t1/form-apps": () => json([]),
    "GET /api/teams/t1/form-app-templates": () => json([{ key: "quiz", title: "Quiz", about: "" }]),
    "POST /api/teams/t1/form-apps": () => json({ id: "a1" }, 201),
    "POST /api/teams/t1/form-apps/describe": () => json({ title: "Trip", design }, 201),
    "GET /api/form-apps/a1": () => json({ id: "a1", design }),
    "POST /api/form-apps/a1/design": () => new Response(null, { status: 204 }),
    "GET /api/form-apps/a1/results": () => json({ counts: { started: 0, finished: 0, answers: 0, left: {} }, days: [], questions: [] }),
  });
  await expect(formApps.list("t1")).resolves.toEqual([]);
  await expect(formApps.templates("t1")).resolves.toEqual([{ key: "quiz", title: "Quiz", about: "" }]);
  await expect(formApps.make("t1", { title: "Survey", template: "quiz" })).resolves.toEqual({ id: "a1" });
  await expect(formApps.describe("t1", "A trip form")).resolves.toEqual({ title: "Trip", design });
  await expect(formApps.show("a1")).resolves.toEqual({ id: "a1", design });
  await expect(formApps.saveDesign("a1", { design, confirm: true })).resolves.toBeUndefined();
  await expect(formApps.results("a1")).resolves.toEqual({ counts: { started: 0, finished: 0, answers: 0, left: {} }, days: [], questions: [] });
  expect(calls.map((call) => call.route)).toEqual([
    "GET /api/teams/t1/form-apps",
    "GET /api/teams/t1/form-app-templates",
    "POST /api/teams/t1/form-apps",
    "POST /api/teams/t1/form-apps/describe",
    "GET /api/form-apps/a1",
    "POST /api/form-apps/a1/design",
    "GET /api/form-apps/a1/results",
  ]);
  expect(calls[2].body).toEqual({ title: "Survey", template: "quiz" });
  expect(calls[3].body).toEqual({ text: "A trip form" });
  expect(calls[5].body).toEqual({ design, confirm: true });
});

test("counts a visit step and confirms an answer from its email", async () => {
  const calls = serve({
    "POST /api/forms/progress": () => new Response(null, { status: 204 }),
    "POST /api/forms/confirm": () => json({ thanks: "Thank you. Your answer is in.", score: 1, out_of: 2 }, 201),
  });
  await expect(formVisit.progress({ token: "t", event: "start" })).resolves.toBeUndefined();
  await expect(formVisit.progress({ token: "t", event: "left", question: "mood" })).resolves.toBeUndefined();
  await expect(formVisit.confirm("link-token")).resolves.toEqual({ thanks: "Thank you. Your answer is in.", score: 1, out_of: 2 });
  expect(calls.map((call) => call.route)).toEqual([
    "POST /api/forms/progress",
    "POST /api/forms/progress",
    "POST /api/forms/confirm",
  ]);
  expect(calls[1].body).toEqual({ token: "t", event: "left", question: "mood" });
  expect(calls[2].body).toEqual({ token: "link-token" });
});
