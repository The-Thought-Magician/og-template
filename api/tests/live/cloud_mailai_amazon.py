# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official AWS SDK for Python (boto3) clients of SES v2, SES v1 and Bedrock Runtime
against a running server. It prints each check that passed.

It is not part of the test run. Make the key with `key add --mail ops@ --ai anthropic.`, then set
these, with the values the key add command printed:

    AWS_MAIL_URL             the server address, for example http://127.0.0.1:8200
    AWS_ACCESS_KEY_ID        the key the server printed
    AWS_SECRET_ACCESS_KEY    its secret
    MAIL_FROM                a From address that starts with the key's --mail prefix
    MAIL_TO                  the one recipient; the app's mail sender must accept it
    AWS_REGION               optional, the region the server signs for (us-east-1 by default)

Then run, with the server started by scripts/cloud_try.sh and CLOUD_MAIL_SEND and CLOUD_AI switched
on:
    uv run --with boto3 python tests/live/cloud_mailai_amazon.py

Each check that sends a message or asks a model costs one use of the key's daily limit.
"""

import os
import sys
from collections.abc import Callable

import boto3
from botocore.exceptions import ClientError

PASSED: list[str] = []


def check(label: str, action: Callable[[], object]) -> None:
    try:
        action()
    except Exception as error:
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        sys.exit(1)
    PASSED.append(label)
    print(f"passed {label}")


def client(service: str) -> object:
    return boto3.client(
        service,
        endpoint_url=os.environ["AWS_MAIL_URL"],
        region_name=os.environ.get("AWS_REGION", "us-east-1"),
        aws_access_key_id=os.environ["AWS_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["AWS_SECRET_ACCESS_KEY"],
    )


def main() -> None:
    sender = os.environ["MAIL_FROM"]
    recipient = os.environ["MAIL_TO"]
    ses2 = client("sesv2")
    ses1 = client("ses")
    bedrock = client("bedrock-runtime")
    message = {"Subject": {"Data": "Check", "Charset": "UTF-8"}, "Body": {"Text": {"Data": "Hi"}}}

    check("ses v2 get account", lambda: ses2.get_account())
    check(
        "ses v2 send email",
        lambda: ses2.send_email(
            FromEmailAddress=sender,
            Destination={"ToAddresses": [recipient]},
            Content={"Simple": message},
        ),
    )
    check("ses v1 get send quota", lambda: ses1.get_send_quota())
    check(
        "ses v1 send email",
        lambda: ses1.send_email(
            Source=sender, Destination={"ToAddresses": [recipient]}, Message=message
        ),
    )
    check(
        "ses v2 refuses a raw message by name",
        lambda: refused(
            lambda: ses2.send_email(
                FromEmailAddress=sender,
                Destination={"ToAddresses": [recipient]},
                Content={"Raw": {"Data": b"x"}},
            )
        ),
    )
    check(
        "bedrock converse",
        lambda: bedrock.converse(
            modelId="anthropic.claude-live",
            messages=[{"role": "user", "content": [{"text": "Say hi."}]}],
        ),
    )
    check(
        "bedrock converse stream",
        lambda: list(
            bedrock.converse_stream(
                modelId="anthropic.claude-live",
                messages=[{"role": "user", "content": [{"text": "Say hi."}]}],
            )["stream"]
        ),
    )
    print(f"{len(PASSED)} checks passed")


def refused(action: Callable[[], object]) -> None:
    """Passes when the server refuses the call; fails when it accepts it."""
    try:
        action()
    except ClientError:
        return
    raise AssertionError("the call was accepted, but it must be refused")


if __name__ == "__main__":
    main()
