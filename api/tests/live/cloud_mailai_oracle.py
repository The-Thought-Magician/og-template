# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Oracle mail and AI checks with Oracle's official Python SDK, against this project's server.

It is not part of the normal test run. From api/:

    uv run --with oci python tests/live/cloud_mailai_oracle.py

MAILAI_ORACLE_ENDPOINT is our server's address, such as http://127.0.0.1:8210. The rest comes from
the environment: ORACLE_CHECK_REGION, ORACLE_CHECK_TENANCY, ORACLE_CHECK_USER,
ORACLE_CHECK_FINGERPRINT and ORACLE_CHECK_KEY_FILE (the key config values the server printed), and
MAILAI_ORACLE_COMPARTMENT, the compartment id the key was made with. MAILAI_ORACLE_FROM is an
address
the key may send from (its --mail prefix), and MAILAI_ORACLE_TO is the address that receives the
test
email. MAILAI_ORACLE_MODEL is a model id the key may use (its --ai prefix). The server must have
CLOUD_MAILAI_ORACLE_SEND_ENABLED and CLOUD_MAILAI_ORACLE_AI_ENABLED set to
true, and its key must have --mail, --ai and --ai-user. Nothing is sent to a real cloud by this
script
when the endpoint is our server.
"""

import os
import sys
import traceback
from collections.abc import Callable
from typing import Any

import oci
from oci.exceptions import ServiceError

FAILURES: list[str] = []


def env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"Set {name}.")
    return value


def check(name: str, work: Callable[[], None]) -> None:
    try:
        work()
    except Exception:
        FAILURES.append(name)
        print(f"FAIL {name}")
        traceback.print_exc()
    else:
        print(f"PASS {name}")


def expect_service_error(status: int, work: Callable[[], Any]) -> None:
    try:
        work()
    except ServiceError as error:
        assert error.status == status, (error.status, error.code, error.message)
        return
    raise AssertionError(f"expected HTTP {status}")


def main() -> None:
    endpoint = env("MAILAI_ORACLE_ENDPOINT")
    compartment = env("MAILAI_ORACLE_COMPARTMENT")
    config = {
        "user": env("ORACLE_CHECK_USER"),
        "tenancy": env("ORACLE_CHECK_TENANCY"),
        "fingerprint": env("ORACLE_CHECK_FINGERPRINT"),
        "key_file": env("ORACLE_CHECK_KEY_FILE"),
        "region": env("ORACLE_CHECK_REGION"),
    }
    oci.config.validate_config(config)
    sender = env("MAILAI_ORACLE_FROM")
    receiver = env("MAILAI_ORACLE_TO")
    mail = oci.email_data_plane.EmailDPClient(config, service_endpoint=endpoint)
    ai = oci.generative_ai_inference.GenerativeAiInferenceClient(config, service_endpoint=endpoint)
    models = oci.email_data_plane.models
    chat_models = oci.generative_ai_inference.models

    def submit() -> None:
        details = models.SubmitEmailDetails(
            sender=models.Sender(
                sender_address=models.EmailAddress(email=sender, name="Check"),
                compartment_id=compartment,
            ),
            recipients=models.Recipients(to=[models.EmailAddress(email=receiver)]),
            subject="Check of the mail sender",
            body_text="One line of text from the check.",
        )
        answer = mail.submit_email(details).data
        assert answer.message_id and answer.envelope_id, answer

    def raw_is_refused() -> None:
        expect_service_error(
            501,
            lambda: mail.submit_raw_email(
                "message/rfc822", compartment, sender, receiver, b"Subject: x\r\n\r\nx\r\n"
            ),
        )

    def chat() -> None:
        request = chat_models.GenericChatRequest(
            api_format="GENERIC",
            messages=[
                chat_models.UserMessage(content=[chat_models.TextContent(text="Say one word.")])
            ],
            max_tokens=20,
        )
        details = chat_models.ChatDetails(
            compartment_id=compartment,
            serving_mode=chat_models.OnDemandServingMode(model_id=env("MAILAI_ORACLE_MODEL")),
            chat_request=request,
        )
        answer = ai.chat(details).data
        assert answer.model_id, answer
        text = answer.chat_response.choices[0].message.content[0].text
        assert text, answer

    def stream_is_refused() -> None:
        request = chat_models.GenericChatRequest(
            api_format="GENERIC",
            messages=[chat_models.UserMessage(content=[chat_models.TextContent(text="Hi")])],
            is_stream=True,
        )
        details = chat_models.ChatDetails(
            compartment_id=compartment,
            serving_mode=chat_models.OnDemandServingMode(model_id=env("MAILAI_ORACLE_MODEL")),
            chat_request=request,
        )
        expect_service_error(400, lambda: ai.chat(details))

    check("submit an email through the app's sender", submit)
    check("submit a raw email is refused with a sentence", raw_is_refused)
    check("chat answers and names the model", chat)
    check("streamed chat is refused until built", stream_is_refused)
    if FAILURES:
        sys.exit(f"{len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")


if __name__ == "__main__":
    main()
