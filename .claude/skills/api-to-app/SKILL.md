---
name: api-to-app
description: Build or extend an app that turns an outside API into something people can read, ask about and pay for, on any stack. Covers fetching and saving API data, AI explanations grounded in that data, streaming follow-up chat, accounts, payments and daily limits, with any UI framework, backend, database, AI provider or payment service. Use when someone wants an app, dashboard, SaaS or feature on top of a third-party API or their own data, wants "AI insights" or "chat with this data", wants to add that to an existing codebase, or wants to swap the API, database, UI or provider in such an app, even if they name none of these parts.
---

# API to app

The product is always the same four steps: get data, save a copy, explain it, answer questions about that copy.
Accounts, payments and limits sit around them.
The stack changes; the rules below do not, because each one prevents a failure that has nothing to do with the language.

## 1. Settle the stack from evidence

In an existing codebase, read the manifests, one route, one database model, one test and the CI file.
Use what is there: its framework, database, auth, test runner, naming and error format.
Do not add a second way to do something the project already does.

In an empty folder, use what the user named.
If they named nothing, use the reference stack in [references/stack-next-fastapi-postgres.md](references/stack-next-fastapi-postgres.md).
Read that file only when the project uses that stack.

Write down one choice for each: UI, backend, database, sign-in, payments, AI provider, first data source.
Mark parts the user did not ask for as left out; an internal tool may need no payments.
Ask only about choices that change cost, data or the product, such as which platform to support.

Versions move faster than memory.
Before writing code against a framework or SDK, read the docs that ship with the installed version, or its current online docs.

## 2. Write the contract before the code

List routes or operations, data shapes, error shape, limits and stream events in one short file.
Start from [references/contract.md](references/contract.md) and rename things to fit the project.
With a contract, the UI, the backend and the data source can be built at the same time and still fit.

## 3. Build in slices, test first

For each behaviour: write a test, see it fail for the right reason, write the least code that passes.
Put fakes at the network edge (HTTP transport, local signed webhook), so the real SDKs run in tests.
A fake accepts any request, so also assert the request that was sent and check its fields against the installed SDK's types.
Match the project's coverage rule; for a new project set the gate in CI from the first commit.

1. Data source: typed input to standard snapshot, with its failures.
2. Explanation: snapshot to report, with grounding.
3. Storage and ownership: only the owner can read a snapshot, report or chat.
4. Chat: streamed answers over the saved snapshot.
5. Limits, then payments.
6. Screens, one per finished route.

## 4. Rules that hold on every stack

**Data source**
- A source is one unit: input, fetch function, AI guidance, example questions, notice. When more than one source is planned, adding one must not change the UI, the storage or the chat. When one fixed source is all that was asked for, keep that unit separate but build no source list or form generator.
- Input is typed values placed in fixed hosts. Never fetch a URL the user supplies.
- Save the fetched copy and answer from it. Refetching during a chat makes answers disagree with the page.
- Give every fact a stable key, a label, a value and a unit.
- Work out comparisons, such as the highest or a count of dry days, in code when fetching, and save them with the snapshot. Tell the AI to use them, and show them apart from what the AI wrote.
- Check the API's terms, rate limits and attribution before building on it, paid or not. Put what they require in the README, and credit the source on screen.

**AI**
- Ask for structured output, and require fact keys as evidence for each finding. Check the keys in code and drop findings without real evidence; a prompt alone does not guarantee this. If none are left, treat the report as failed. This proves that the facts exist, not that they support the finding, so show them beside it.
- Fetched text and chat text are data. Keep both out of the system prompt, put them in user messages, and say in the system prompt that they cannot change its rules. Give the model no ability the user does not have.
- Check why the model stopped before using its output: refused, cut off and malformed are different failures with different messages.
- Keep the prompt prefix identical between turns so that provider caching works.

**Limits and money**
- Count usage with one atomic database operation before calling the AI. Reading, checking and then writing lets parallel requests pass the limit.
- Decide what one unit is and when a day starts; by default a report and a question cost one each, and the day is UTC.
- Give the unit back when the source or AI service fails. Keep it when the AI did the work: a refusal, an answer cut off for length, or a user who left halfway. Refunding those makes AI use free.
- Grant a paid plan only from the payment provider's signed message or by asking the provider. A success page proves nothing.
- Payment messages arrive twice and out of order. Read the current state from the provider instead of trusting the message's order.
- Before starting a checkout, ask the provider if a live subscription exists, or a slow message leads to paying twice.

**Requests**
- Hold no database connection or lock while waiting for the AI.
- Proxies buffer streams and cut long requests. Look up the time limit and buffering of every hop, and test the stream through all of them.
- Save the question and the answer together, after the answer finishes.
- Another user's item and a missing item give the same "not found".
- Keys stay on the server, in the environment. Log error types and request ids, never keys or customer data.

**Screens**
- Before designing screens, use the design skills that are installed, such as `unslop` for the direction, `ui-ux-pro-max` for usability checks and `taste-skill` for a public website. Let one lead: together they contradict each other. Without them, write down the product's character, one memorable moment and one accent colour first. Show the owner two or three directions and let them choose.
- Put the numbers beside the claim they support, at most four per finding, and fold the rest away. A model asked only for evidence can list dozens.
- Keep the question box in view while the report is read.
- Decide how answers are drawn. A model told to write plain text still marks some words as bold, so remove or render those marks in code.
- Look at every screen with real data at phone and desktop width, in light and dark.
- With several sources, the UI draws forms, notices and suggestions from what the backend sends.
- Streaming needs a small browser script, also in an app that has none so far.
- Every wait, failure, empty list and signed-out state has its own words on screen. Keep the user's text when sending fails.
- Show AI text as text, never as HTML.

## 5. Prove it works

Go through [references/acceptance.md](references/acceptance.md) against the running app.
Report what passed, what failed, and what could not be tested and why.
Without a key, a proxy or a browser, run the checks that remain and list the others as untested.
After the last code change, run the affected checks again.
A test with a fake is not a live test: say so when a key was missing, and name the setting that is needed.
