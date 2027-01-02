# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Sends one error and one message with Sentry's official Python SDK to our own error tracking.

Run by hand at the end, against a server started with ERRORS_ENABLED=true. Set ERRORS_TEST_DSN to
the DSN of a project made on the errors screen, such as http://<key>@127.0.0.1:8000/<project>.
The SDK is not a project dependency: install it only for this check.
Nothing is written to the repository; the event is kept in the local database.
"""

import os
import sys

import sentry_sdk


def main() -> int:
    dsn = os.environ.get("ERRORS_TEST_DSN", "")
    if not dsn:
        print("Set ERRORS_TEST_DSN to a project's DSN.", file=sys.stderr)
        return 1
    sentry_sdk.init(dsn=dsn, release="live-check@1", environment="live", default_integrations=False)
    try:
        raise ValueError("live check: this is a test error")
    except ValueError:
        event_id = sentry_sdk.capture_exception()
    message_id = sentry_sdk.capture_message("live check: this is a test message", level="warning")
    sentry_sdk.flush(timeout=10)
    print(f"sent exception {event_id} and message {message_id}")
    return 0 if event_id and message_id else 1


if __name__ == "__main__":
    sys.exit(main())
