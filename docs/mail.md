# Mail to your domain

Mail sent to your addresses is kept in Postgres and sent on to a personal inbox.
The machine that runs this needs no open ports, because it asks for new mail.

## What happens to a mail

1. Resend receives it for your domain.
2. Every 30 seconds the machine asks Resend for new mail and stores the original bytes.
3. If it was sent to one of `MAIL_ADDRESSES`, it is sent on to `MAIL_FORWARD_TO`.
4. Anything else is kept in the `mail_messages` table and not sent on.

After the machine was off, it reads back until it reaches mail it already has.
It can only get what Resend still keeps, which depends on your Resend plan.

## Set it up

1. Add your domain in Resend and turn on receiving.
   If the domain already has mail elsewhere, use a subdomain, or that mail stops arriving.
2. In `api/`, run `uv run python -m scripts.mail_dns <domain id>` with `RESEND_API_KEY` set.
   Add the records it prints at your DNS host, then run it again.
   It only reads, and never changes DNS.
3. Set these in `api/.env`:

```
DATABASE_URL=postgresql+psycopg://...
INBOX_PROVIDER=resend
RESEND_API_KEY=...
MAIL_ADDRESSES=hello@example.com,support@example.com
MAIL_FORWARD_TO=you@personal.example
SMTP_HOST=smtp.resend.com
SMTP_PORT=587
SMTP_USERNAME=resend
SMTP_PASSWORD=...
```

4. Run `uv run alembic upgrade head`, then `uv run python -m app.mail --once` to try it.
5. To keep it running, follow the steps at the top of `deploy/og-mail.service`.

The key must be allowed to read received mail, so a send-only key is not enough.
Any SMTP server with STARTTLS works, if it lets you send as your own addresses.

Only `MAIL_FORWARD_TO` gets the forwarded copy, also when the mail had other addresses in To or Cc.
Resend does not document this, so it was checked with a real mail on 2026-12-26.
With another SMTP server, send one such test mail first.

## What a forwarded mail looks like

```
From: "Ann Lee via hello@example.com" <hello@example.com>
Reply-To: Ann Lee <ann@other.example>
X-Forwarded-By: hello@example.com
To: hello@example.com
Subject: Hi there
```

To, Cc, Subject, Date, Message-ID and the body stay as they were, with attachments and HTML.
The SMTP server may still replace the Message-ID.
Replying goes to the original sender.
Signature and delivery headers, such as `DKIM-Signature` and `Received`, are removed.

Some mail is kept and not sent on, to stop loops:
mail this program already forwarded, automatic bounces, and mail from one of your own addresses.

## When sending fails

It waits 1 minute, then twice as long each time, at most 6 hours, and gives up after 5 days of waiting.
A permanent refusal (5xx) is not tried again.
When the daily or monthly quota is used up, everything waits until after midnight UTC.

To try the given up mail again:

```sql
UPDATE mail_messages SET next_attempt_at = now(), attempts = 0
WHERE forwarded_at IS NULL AND next_attempt_at IS NULL;
```

This also checks mail that was kept on purpose, which is kept again.

## Limits

- Resend's free plan counts received and sent mail together: 100 a day and 3000 a month.
  So about 50 mails a day can be received and forwarded.
- A raw message over 40 MB is not collected. It gets an empty row, and stays at Resend.
- Your SMTP server may refuse a very large message or very long body lines.
- A mail can arrive twice if the server took it and then the machine stopped or the answer was lost.
- If one message keeps failing to download, newer mail waits behind it and the log says `collect failed`.
- Spam is forwarded too, under your own address.
- Stored mail is never deleted by this program.
