# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Google Gen AI client (Vertex AI, REST) against a running server.

It prints each check that passed, and exits 1 if one failed. It is not part of the test run.
The answers come from the app's own AI provider, so it spends a request of the key's app user's
daily limit for each answer it asks for.

Set these first, with the key file that `key add --cloud google --ai PREFIX --ai-user EMAIL`
printed:

    MAILAI_GOOGLE_ENDPOINT    the server address, for example http://127.0.0.1:8200
    GOOGLE_KEY_FILE           the service account key file, as a path
    MAILAI_GOOGLE_LOCATION    optional: the server's region, default us-east-1
    MAILAI_GOOGLE_MODEL       optional: the model name the client asks for, default gemini-2.5-flash

Then run:
    uv run --with google-genai python tests/live/cloud_mailai_google.py
"""

import os
import sys
from collections.abc import Callable
from typing import Any

from google import genai
from google.genai import errors, types
from google.oauth2 import service_account

PASSED: list[str] = []
FAILED: list[str] = []


def check[T](label: str, action: Callable[[], T]) -> T | None:
    try:
        result = action()
    except Exception as error:  # Every failure is reported, and the run goes on.
        FAILED.append(f"{label}: {type(error).__name__}: {error}")
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        return None
    PASSED.append(label)
    print(f"passed {label}")
    return result


def refused(label: str, code: int, action: Callable[[], Any]) -> None:
    """The call must be refused with this HTTP status, as the cloud would."""

    def expect() -> None:
        try:
            action()
        except errors.APIError as error:
            if error.code != code:
                raise AssertionError(f"answered {error.code}, expected {code}") from None
            return
        raise AssertionError(f"accepted, expected a refusal with {code}")

    check(label, expect)


def text_of(response: types.GenerateContentResponse) -> str:
    if not response.text:
        raise AssertionError("the answer has no text")
    return response.text


def main() -> None:
    endpoint = os.environ["MAILAI_GOOGLE_ENDPOINT"].rstrip("/")
    location = os.environ.get("MAILAI_GOOGLE_LOCATION", "us-east-1")
    model = os.environ.get("MAILAI_GOOGLE_MODEL", "gemini-2.5-flash")
    credentials = service_account.Credentials.from_service_account_file(
        os.environ["GOOGLE_KEY_FILE"],
        scopes=["https://www.googleapis.com/auth/cloud-platform"],
    )
    client = genai.Client(
        vertexai=True,
        project="live-project",
        location=location,
        credentials=credentials,
        http_options=types.HttpOptions(base_url=f"{endpoint}/", api_version="v1beta1"),
    )

    check(
        "generate_content answers with text",
        lambda: text_of(client.models.generate_content(model=model, contents="Say hello.")),
    )
    check(
        "generate_content with a system instruction and maxOutputTokens",
        lambda: text_of(
            client.models.generate_content(
                model=model,
                contents="Name a colour.",
                config=types.GenerateContentConfig(
                    system_instruction="Answer with one word.", max_output_tokens=20
                ),
            )
        ),
    )

    def stream_text() -> str:
        pieces = [
            chunk.text or ""
            for chunk in client.models.generate_content_stream(model=model, contents="Count to 3.")
        ]
        joined = "".join(pieces)
        if not joined:
            raise AssertionError("the stream has no text")
        return joined

    check("generate_content_stream streams text", stream_text)

    refused(
        "count_tokens is refused as not built",
        501,
        lambda: client.models.count_tokens(model=model, contents="Count me."),
    )
    refused(
        "temperature is refused as not built",
        400,
        lambda: client.models.generate_content(
            model=model,
            contents="Say hello.",
            config=types.GenerateContentConfig(temperature=0.2),
        ),
    )
    other = genai.Client(
        vertexai=True,
        project="live-project",
        location="eu-west-9",
        credentials=credentials,
        http_options=types.HttpOptions(base_url=f"{endpoint}/", api_version="v1beta1"),
    )
    refused(
        "another location is refused",
        404,
        lambda: other.models.generate_content(model=model, contents="Say hello."),
    )

    print(f"{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
