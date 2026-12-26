# Acceptance checks

Run these against the running app, with the real database and the real proxy.
Skip a check only when its part was left out of the project.

1. Each source fetches live data. If several sources are planned, a second, unrelated one was added without touching the UI, storage or chat code.
2. A source that is down, slow, or sends broken data gives a plain sentence, saves nothing and uses no allowance.
3. Every finding shown cites facts from the saved snapshot.
4. A question the data cannot answer gets "the data does not say", with a real model.
5. An instruction planted in the fetched data does not change the answer, with a real model.
6. Chat text appears in pieces through every proxy, and an answer slower than the default proxy limit still arrives.
7. User B gets "not found" for user A's insight, both when reading and when asking.
8. With a limit of N, 4N parallel requests give exactly N successes.
9. The payment success page alone leaves the plan unchanged. A forged message is refused. The same message twice, and an old one after a new one, leave the right plan.
10. With the insights feature or payments off, or a key missing, the rest of the app works and says what is not set up.
11. The main screens work at 360 px wide, by keyboard, and in dark mode if supported.
12. No key, token or customer data appears in the browser bundle, the logs or the repository.
