# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Azure clients (azure-communication-email and openai) against a running server.

It prints each check that passed. It sends no real email: the server's mail sender must be a test
sender, and the mail switch must be on only for this run.

It is not part of the test run. Set these first, with the values `key add --cloud azure-mail` and
`key add --cloud azure-ai` printed:

    AZURE_MAILAI_URL          the server address, for example http://127.0.0.1:8200
    AZURE_MAIL_ACCESS_KEY     the access key of the azure-mail key (the accesskey of the string)
    AZURE_MAIL_SENDER         a sender address that starts with the key's mail prefix
    AZURE_MAIL_TO             the address the test email goes to
    AZURE_AI_API_KEY          the api-key of the azure-ai key
    AZURE_AI_DEPLOYMENT       a deployment name that starts with the key's ai prefix

Then run:
    uv run --with azure-communication-email --with openai python tests/live/cloud_mailai_azure.py
"""

import os
import sys
from collections.abc import Callable

from azure.communication.email import EmailClient
from openai import AzureOpenAI, OpenAI

PASSED: list[str] = []


def check(label: str, action: Callable[[], object]) -> None:
    try:
        action()
    except Exception as error:
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        sys.exit(1)
    PASSED.append(label)
    print(f"passed {label}")


def main() -> None:
    url = os.environ["AZURE_MAILAI_URL"].rstrip("/")
    mail_key = os.environ["AZURE_MAIL_ACCESS_KEY"]
    sender = os.environ["AZURE_MAIL_SENDER"]
    to = os.environ["AZURE_MAIL_TO"]
    ai_key = os.environ["AZURE_AI_API_KEY"]
    deployment = os.environ["AZURE_AI_DEPLOYMENT"]

    def send_and_wait() -> None:
        client = EmailClient.from_connection_string(f"endpoint={url}/;accesskey={mail_key}")
        message = {
            "senderAddress": sender,
            "recipients": {"to": [{"address": to}]},
            "content": {"subject": "Live check", "plainText": "One line, sent by the live test."},
        }
        result = client.begin_send(message).result()
        if result.get("status") != "Succeeded":
            raise RuntimeError(f"the send ended as {result.get('status')}")

    def chat_answers() -> None:
        client = AzureOpenAI(azure_endpoint=url, api_key=ai_key, api_version="2024-10-21")
        answer = client.chat.completions.create(
            model=deployment,
            messages=[{"role": "user", "content": "Say one word."}],
            max_tokens=20,
        )
        if not answer.choices[0].message.content:
            raise RuntimeError("the chat answer is empty")

    def responses_answer() -> None:
        client = OpenAI(base_url=f"{url}/openai/v1/", api_key=ai_key)
        answer = client.responses.create(
            model=deployment, input="Say one word.", max_output_tokens=20
        )
        if not answer.output_text:
            raise RuntimeError("the responses answer is empty")

    check("a signed send is accepted and its result is succeeded", send_and_wait)
    check("a chat completion is answered by the app's provider", chat_answers)
    check("a responses answer is given in the v1 shape", responses_answer)
    print(f"{len(PASSED)} checks passed")


if __name__ == "__main__":
    main()
