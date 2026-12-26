# How platforms are added

A feature, such as email, has one interface in `api/app/platforms/<feature>/__init__.py`.
The template's own version is the default. A platform is one more file in that folder, chosen with a setting.

- One file per platform. It holds `PLATFORM`, its own settings class with its environment names, and `connect(http)`. No other file changes, so many can be added at once.
- Only `httpx`, no vendor packages. Protocols that several platforms share, such as SMTP, S3 signing or OpenID Connect, are written once.
- Read the official documentation page before writing code. The test holds the sample request and response from that page, with its address. When the page cannot be read, the platform is not added. Nothing is written from memory.
- A feature that a platform does not have is declared as missing, never imitated.
- Every platform passes the common test of its feature, and those tests do not use the database.
- `tested` is `"live"` only after a real call succeeded. Otherwise it is `"fake"`.
- `docs/platforms.md` is generated from the files. CI fails when it is out of date.
- Errors carry the platform, the HTTP status and a short code. Never keys, bodies or personal data.
