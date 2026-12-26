"""The one filter every shipped log line goes through."""

import pytest

from app.redact import clean

SECRET = "x8Kq2mZ4tR9wB6nY1cV3hJ5lP0sD7fGa"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("mail to reader@example.com failed", "mail to [email] failed"),
        ("mail to first.last+tag@mail.example.co.in", "mail to [email]"),
        ("GET /api/x?email=reader%40example.com", "GET /api/x?[removed]"),
        ("user root@localhost", "user [email]"),
        ("call +91 98765 43210 now", "call [phone] now"),
        ("call +1-555-123-4567.", "call [phone]."),
        ("call (555) 123-4567", "call [phone]"),
        ("call 555-123-4567", "call [phone]"),
        ("sms to 9876543210 failed", "sms to [phone] failed"),
        ("phone=12025550123", "phone=[secret]"),
        ('{"mobile": "020 7946 0958"}', '{"mobile": [secret]}'),
    ],
)
def test_emails_and_phone_numbers_are_removed(line: str, expected: str) -> None:
    assert clean(line) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "GET https://api.example.com/v1/x?key=abc&n=1 failed",
            "GET https://api.example.com/[removed] failed",
        ),
        (
            "db postgresql://app:hunter2@db.internal:5432/app",
            "db postgresql://db.internal:5432/[removed]",
        ),
        (
            "POST https://api.telegram.org/bot123456:AbCdEf/sendMessage",
            "POST https://api.telegram.org/[removed]",
        ),
        (
            "POST https://hooks.slack.com/services/T0/B0/XXXX",
            "POST https://hooks.slack.com/[removed]",
        ),
        ("see https://example.com/page#token=abc", "see https://example.com/[removed]"),
        ("open https://example.com now", "open https://example.com now"),
        (
            '"GET /api/auth/confirm?token=abc123 HTTP/1.1" 200',
            '"GET /api/auth/confirm?[removed] HTTP/1.1" 200',
        ),
    ],
)
def test_addresses_lose_their_query_path_and_password(line: str, expected: str) -> None:
    assert clean(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        f"Authorization: Bearer {SECRET}",
        "Authorization: Basic dXNlcjpwYXNzd29yZA==",
        f"api_key={SECRET}",
        "password='hunter2 with spaces'",
        '{"client_secret": "hunter2"}',
        "RESEND_API_KEY=re_123",
        "Cookie: session=hunter2",
        "key sk{}-ant-api03-hunter2hunter2hunter2",
        "stripe sk{}_live_hunter2hunter2",
        "github gh{}p_hunter2hunter2hunter2hunter2",
        "slack xo{}xb-1234567890-hunter2hunter2",
        "aws AK{}IAIOSFODNN7EXAMPLE",
        "google AI{}zaSyA-hunter2hunter2hunter2hunter2hu",
        "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcDEF123_-hunter2",
        "vault hv{}s.CAESIJ-hunter2hunter2",
        "bot 123456789:hunter2hunter2hunter2hunter2hunter2",
        "-----BEGIN PRIVATE KEY-----\nMIIEhunter2\n-----END PRIVATE KEY-----",
        f"value {SECRET}",
    ],
)
def test_keys_and_tokens_are_removed(line: str) -> None:
    # "{}" keeps secret scanners from taking a made-up key for a real one.
    found = clean(line.replace("{}", ""))
    for secret in ("hunter2", SECRET, "dXNlcjpwYXNzd29yZA", "re_123", "IOSFODNN7"):
        assert secret not in found
    assert "[secret]" in found


@pytest.mark.parametrize(
    "line",
    [
        "at 2026-12-26 10:18:33.673090+00:00",
        "at 2026-12-26T10:18:33+05:30",
        "epoch 1767323045 and 1767323045000",
        "job 3f2b8c1a-9d4e-4f7a-b2c1-0e5d6a7b8c9d done",
        "mail 4521 is given up",
        "took 123456 ms on port 5432",
        "app.platforms.queue.service_bus failed",
        "invoice amount 1999 INR, version 1.57.0, address 127.0.0.1",
    ],
)
def test_times_ids_and_ordinary_words_are_kept(line: str) -> None:
    assert clean(line) == line


def test_a_long_line_without_anything_private_is_quick() -> None:
    line = "a" * 50_000 + " " + "1 " * 20_000 + "@" + "." * 20_000
    assert clean(line)
