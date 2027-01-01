# The personal assistant

A chat assistant for one person, on the web and in Telegram.
It reads the mail this app has received, writes and sends email, keeps a calendar, reminders and notes.
It uses Claude Haiku 5.5 through Anthropic's official SDK.
It has no shell. Its browser is optional, see [The browser](#the-browser).

## Set it up

1. Sign up in the web app and confirm your email.
2. Set these in `api/.env`:

```
ASSISTANT_ENABLED=true
ASSISTANT_OWNER_EMAIL=you@example.com
ANTHROPIC_API_KEY=...
EMAIL_PROVIDER=resend
EMAIL_FROM=Your Name <you@your-domain.example>
```

3. In `api/`, run `uv run alembic upgrade head`, then restart the API.
4. For reminders, scheduled prompts and Telegram, also run `uv run python -m app.assistant`.
   `deploy/og-assistant.service` keeps it running.
   Only one copy runs; a second one says so and ends.

Without the first two settings there is no Assistant page and every `/api/assistant` route answers 404.
It answers 404 to everyone except the owner's account with a confirmed email.

| Setting | Default | Meaning |
|---|---|---|
| `ASSISTANT_DAILY_LIMIT_USD` | `1` | The start value of each person's daily limit, in US dollars |
| `ASSISTANT_MAX_LIMIT_USD` | none | Nobody may set a daily limit above this |
| `ASSISTANT_KEY` | none | Seals the Google grants; needed before Google can be connected |
| `ASSISTANT_GOOGLE_CLIENT_ID` and `_SECRET` | none | Turn on Google mail and calendar, see below |
| `ASSISTANT_TIMEZONE` | `Asia/Kolkata` | Where your day starts, and how times without a zone are read |
| `ASSISTANT_MODEL` | `claude-haiku-5-5` | Only models with a price in `app/assistant/budget.py` are called |
| `TELEGRAM_BOT_TOKEN` | none | Turns Telegram on |
| `ASSISTANT_BROWSER_URL` | none | Turns the browser on, with the address of its Chrome; see [The browser](#the-browser) |

It reads the mail that `app.mail` collects, see [mail.md](mail.md).

### Google mail and calendar

These let the assistant read and write the owner's Gmail and Google Calendar.
Nothing here was tried with a real account; the tests use fakes that answer as Google's documented examples.

1. In Google Cloud, make a project and turn on the Gmail API and the Google Calendar API.
2. Set the OAuth consent screen to an external user type.
   While its publishing status is "Testing", Google gives refresh tokens that expire after 7 days, so a connection must be made again each week.
   Publishing the app removes that limit but needs Google's review.
3. Make an OAuth client of the type "Web application".
   Its redirect URI is your web origin, `WEB_ORIGIN`, followed by `/api/assistant/google/callback`.
4. Put the client ID and secret in `ASSISTANT_GOOGLE_CLIENT_ID` and `ASSISTANT_GOOGLE_CLIENT_SECRET`.
5. Make `ASSISTANT_KEY` a long random text, for example with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
   It seals the refresh tokens in the database; losing it means connecting again.
6. Restart the API, then connect mail or calendar on the Assistant page.

Mail asks for `https://www.googleapis.com/auth/gmail.modify`, which reads, writes drafts and labels, and moves to the bin, but never deletes for good.
Calendar asks for `https://www.googleapis.com/auth/calendar.events`.
Each is asked for only when you turn it on, and "Disconnect" revokes it at Google and deletes it here.
If Google does not give the permission asked for, nothing is saved and the page says which one was not ticked.
Access tokens are kept in memory until a minute before they end.

### Telegram

1. In Telegram, ask `@BotFather` for a new bot and put its token in `TELEGRAM_BOT_TOKEN`.
2. Restart `app.assistant`.
3. On the Assistant page press "Get a link code" and send `/start <code>` to your bot within 10 minutes.

Only that one account is heard.
Messages from anyone else, from groups and from other bots are ignored without a reply.
Forwarded messages are not read, because the words in them are not yours.

## Voice notes

Send your bot a voice note, or press "Record a voice note" on the Assistant page.
The words are shown first, so a wrong word is seen, and are then handled exactly as a typed message.
Saying "yes, send it" approves nothing: only the button does.
It is off until `TRANSCRIBE_PROVIDER` is set.

A note may be up to 5 minutes and 20 MB.
The audio is held in memory only and is never written to disk or the database.
The words it heard are kept like any message.
Telegram and the recording page follow the same rules as for typed text: forwarded notes are not heard.
A caption on a voice note is not read.

### Our own, on this computer

It uses [whisper.cpp](https://github.com/ggml-org/whisper.cpp) (MIT) with the multilingual `small` model (MIT).
Nothing leaves the computer.
It needs Linux with `cmake`, a C++ compiler and `ffmpeg`.

```
sudo apt install cmake g++ ffmpeg
cd api
uv run python -m scripts.get_whisper
```

This downloads about 500 MB to `~/.local/share/og-transcribe`, checks each file against its SHA-256 and builds the program.
Then set `TRANSCRIBE_PROVIDER=whisper_cpp` in `api/.env` and restart the API and `app.assistant`.

Each note runs `ffmpeg` and then `whisper-cli`, both ending after it.
Each is capped at 1.5 GB of address space and 4 minutes.
The API and `app.assistant` each do one note at a time, so both together can use twice the memory.
`WHISPER_CPP_THREADS` (4), `WHISPER_CPP_MODEL` and `WHISPER_CPP_BIN` change the defaults.

Speed, memory and accuracy in Hindi, English and mixed speech have not been measured on this program yet.
Try a few notes before you rely on it.

| | whisper.cpp | [faster-whisper](https://github.com/SYSTRAN/faster-whisper) |
|---|---|---|
| Licence | MIT | MIT |
| To install | a 3.5 MB program (measured), built from source | Python packages |
| `small` model | 466 MiB on disk, about 852 MB of memory (its README) | 1477 MB of memory with int8 on a CPU (its README) |
| Hindi and mixed speech | the same Whisper models | the same Whisper models |

whisper.cpp was picked for the lower memory and because it adds no Python package.

### A service instead

Set `TRANSCRIBE_PROVIDER` and the key. The audio of each note is then sent to that service, which may charge for it.
That cost is not counted in the daily AI limit.
None of these has been tried with a real account.

| Value | Settings |
|---|---|
| `openai` | `OPENAI_API_KEY` |
| `groq` | `GROQ_API_KEY` |
| `mistral` | `MISTRAL_API_KEY` |
| `deepgram` | `DEEPGRAM_API_KEY` |
| `assemblyai` | `ASSEMBLYAI_API_KEY` |
| `elevenlabs` | `ELEVENLABS_API_KEY` |
| `azure` | `AZURE_SPEECH_KEY`, `AZURE_SPEECH_RESOURCE` |
| `google` | `GOOGLE_APPLICATION_CREDENTIALS`; notes of up to 1 minute only |

## What it does alone and what it asks

| It does alone | It asks first |
|---|---|
| Search and read mail | Send an email |
| List, create and change calendar events | Delete an event |
| List and create reminders | Delete a reminder |
| List, save and change notes and memory | Delete a note |
| Tell the time | Create a reminder or scheduled prompt after reading text from others |
| Search and read Gmail, list labels, make drafts, change labels | Send a draft or move a thread to the bin |
| List Google Calendar events, busy times, create and change events | Create or change an event with guests; delete an event |

An approval shows the exact recipient, subject and text, built by the program and not by the AI.
Only your press of Approve, on the page or in Telegram, runs it, and it runs exactly what was shown, once.
"Yes" typed in the chat is not approval, and neither is anything written in an email.
An approval expires after a day.

Small actions have an Undo button in the activity list.
Undo does not work after the thing has changed again.
Google Calendar changes have no Undo; change or delete the event in Google Calendar.
Gmail label changes and draft changes can be undone, and a draft is never sent without your approval.
Once the chat has read text from others, label changes, draft changes and Google Calendar creates or changes ask too.
Making a draft does not ask, because nothing is sent.

Gmail's own labels that bin or hide mail are refused: TRASH, SPAM, and every system label except INBOX, STARRED, IMPORTANT and UNREAD.
An approval to send shows To, Cc, Bcc, Reply-To, each attachment's name and size, the message id, and, when there is an HTML part, its text.
Gmail gives a draft a new message id at each edit, so a draft changed after it was shown is not sent.
A draft with copies, files or an HTML part cannot be changed here; change it in Gmail.
A draft that answers a thread keeps its reply headers, and so does a change to it.
Moving a thread to the bin shows how many messages it has, and is refused if that has changed.

An id with a day after an underscore, such as `abc_20270101T090000Z`, changes or deletes only that day of a repeating event.
Moving only the start of an event keeps its length.
Giving a time to a whole-day event makes it a timed one.
A change is not made when the event has changed since it was asked, for example when guests were added.
A list with more events than one page says so.

### Text from other people

Email is written by strangers, and it can try to give the assistant orders.
The assistant gets such text only as the result of a tool, marked as data.
Once a chat has read any of it, creating a reminder or a scheduled prompt asks you first,
because a reminder is sent to your phone later and a scheduled prompt runs by itself.
Events, notes and memory written in such a chat are marked, stay out of the assistant's instructions,
and make any later chat that reads them careful in the same way.
Saving a note yourself on the page removes its mark.
"New chat" starts a clean one.

Calendar events and notes stay on your computer, so they still run alone.
If a later version syncs the calendar or invites people, those tools must start asking.

What a hostile email can still do:

- Make the answer say false or misleading things, or include a bad link. Read links before opening them.
- Fill your calendar and notes with junk, or overwrite them. Undo takes it back.
- Put a convincing request in front of you to approve. Read the recipient and the text every time.
- Use up the day's AI limit.

Words you paste into the chat yourself are taken as your words.

## The browser

The assistant can use a web site you have an account on, such as a parcel page or a bill.
It uses a Chrome with its own empty profile on this computer, and you sign in to your sites there by hand.
The app never starts that Chrome and never sees a password.

Start that Chrome with this command, and leave it open while you use the assistant:

```
google-chrome --user-data-dir=$HOME/.og-assistant-chrome --remote-debugging-port=9224 --remote-debugging-address=127.0.0.1
```

Set `ASSISTANT_BROWSER_URL=http://127.0.0.1:9224` in `api/.env` and restart the API and `python -m app.assistant`.
The address must be an IP address on this computer, with a port; the settings refuse any other.
Empty means off, and then the assistant has no browser tools.

Then sign in to each site in that Chrome window, by hand.
On the Assistant page, under Browser, add each site.
Only you can add or remove one.
The assistant uses only the sites on that list, and the names under them, over https on port 443.
A name must resolve to a public address.

The assistant can:

- open a page of one of your sites, read its text, its buttons and its fields, and follow a plain link;
- type into a box or choose in a list, without pressing Enter;
- click a button or a link, but only after you press Approve.
  The approval shows the page address and title, the control, where a link goes, the text near the control (such as an amount to pay), and each box on the page, ticked or not.

It never reads or types a password, a one-time code, a card number, a security code or a PIN.
A link or an address with a word such as delete, remove, cancel, unsubscribe, refund, checkout, purchase, log out or sign out is not followed, and neither is one with pay, buy, order, confirm, accept, approve, submit, send or transfer as a word of its own in its path or query, such as `/pay` or `Pay now`; the assistant asks you to approve a click instead.
Words in the address's host name are not read, and `/orders/42` or `/payments` is followed.
The check ignores spaces, dashes and escapes.
A letter that is not plain English does not count by itself.
While the assistant is on a site, the page may load only public addresses, and it may go only to your sites; anything else is stopped.
Text of a web page is written by others, like an email, so the assistant treats it as information only.

The limits:

- Any program on this computer can use that Chrome while it runs.
- Some sites refuse to sign in there.
- A page that saves while you type is saved without a question.
- Pictures are not read.
- Frames and parts drawn outside the page's normal tree are not read.
- A payment that goes to a bank's site stops, unless that site is on your list.
- The address check looks up a name before the assistant goes there, and Chrome looks it up again, so the two can differ.
- Connections a page opens with WebSocket are not stopped.

## Reactions

In Telegram the assistant puts one emoji on each message you send, and a later one replaces the earlier.

| Moment | When | Normal emoji |
|---|---|---|
| seen | the message arrived, before the AI is asked | 👀 🤓 |
| done | it was answered and nothing below applies | 👍 👌 💯 |
| saved | a reminder or event was saved or changed | ✍ 🫡 🤝 |
| waiting | something waits for your approval | 🤔 🙏 |
| failed | a tool call failed or was refused, or there was no answer | 😢 💔 |
| stopped | the daily limit is used up, or "Stop everything" is on | 😴 🥱 |

One is picked from the set, not the same one twice in a row.
The app decides the moment from what `Gate.call` recorded, never from the AI's words.
The AI may choose an emoji that fits, such as 🎉, which replaces done or saved and nothing else.
It uses 👎 🤬 🤮 💩 🤡 🖕 only if you added one to a set.

Change them by saying so, in Telegram or on the page:

- "use 🔥 when something is done"
- "add ❤ to the ones for reminders"
- "no reaction when you see a message"
- "stop reacting"
- "go back to the normal ones"
- "which reactions do you use?"

A change works at once, can be undone in the activity list, and asks for approval after the chat has read text from others.
Only the emoji [Telegram allows bots](https://core.telegram.org/bots/api#reactiontypeemoji) can be used; the list is in `app/assistant/reactions.py`.

Messages that are ignored or forwarded get no reaction.
A reaction is sent once; if that fails, one log line says so and the reply is unaffected.
Your own reactions on messages are not read, so they approve nothing.
Approving later does not change the emoji on the message that asked.
The page does not list the current sets; ask the assistant.

The fixed emoji cost no AI tokens of their own, but the three reaction tools are sent with every AI call.
A chosen emoji costs a second call only when the AI wrote no answer in the same reply.

## After an update

A chat only works with the model and the tools it was started with.
When an update or a new `ASSISTANT_MODEL` changes them, your next message starts a new chat by itself, and the answer says so.
The old messages are not carried over; your memory notes are.
Approvals still waiting can be decided as before.

To upgrade, run `uv run alembic upgrade head`, then restart both the API and `app.assistant`, so that they agree.

## Your own daily limit

Each person sets their own limit on the account page, and it works at the next call.
A request limit counts every AI request you make, in a team or outside one; the lower of your limit and the team's stops a call, and the sentence says which.
The assistant's dollar limit is yours too; it starts at `ASSISTANT_DAILY_LIMIT_USD`, and it never goes above `ASSISTANT_MAX_LIMIT_USD` when that is set.
0 means no use today.

## Spending

Before each AI call its worst possible cost is set aside, and the real cost replaces it afterwards.
Two calls at the same moment cannot pass the limit together.
The prices are Anthropic's, from [the pricing page](https://platform.claude.com/docs/en/about-claude/pricing), and are kept in `app/assistant/budget.py`.
Check them when Anthropic changes its prices.
If a call's cost is unknown, for example because the connection dropped, its worst cost stays counted.
When the day's money is used up the assistant says so, scheduled prompts wait for the next day, and reminders still arrive.

## Reminders, restarts and stopping

A reminder that was due while the computer was off is sent once when it is back, and says when it was due.
A repeating one is then sent at its next future time; the missed times in between are not sent one by one.
A message to Telegram is never sent twice.
If the program ends while sending, the page shows "May not have arrived on Telegram".
Without Telegram, reminders are only listed on the page.
Linking Telegram sends approvals that are still waiting and what happens from then on, not older messages.

If the program ends while a tool is running, the tool is not run again.
You are told that it is not known whether it happened, so check before you try again.
A chat message that was waiting for an answer when the program stopped is dropped, so send it again.

"Stop everything" refuses every tool call and approval, holds reminders and scheduled prompts,
and takes effect in the running program too.
Held reminders are sent late after you turn it on again.

## Limits

- Replies with the right headers need `EMAIL_PROVIDER` `resend`, `smtp` or the development outbox.
  With another platform it can only send new emails.
- It sends plain text to one address, with no attachments.
- It reads mail text, not attachments.
- Mail search looks at the newest 500 messages.
- A very long chat stops answering; start a new one.

## Not built yet

Spoken replies, SMS, phone calls and payments.
Calendar sync and invitations sent without the owner's approval.

## For developers

Every tool call passes `Gate.call` in `app/assistant/gate.py`.
A tool is a `Tool` in a module's `TOOLS` list, and it cannot be registered without a level.
A small tool must also say whether text from others makes it ask.
A new way to talk to the assistant is a file with the methods in `app/assistant/channel.py`.

The page uses `/api/assistant` and `/api/assistant/...`, described by the types in `web/lib/api.ts`.
`GET /api/auth/me` also returns `assistant`, true for the owner.
