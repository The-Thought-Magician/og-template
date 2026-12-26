"""What a schedule may deliver to: our own queues, and nothing else."""

import json
import re
from dataclasses import dataclass
from typing import Any, cast

from app.cloud import params, queues
from app.cloud.context import Context
from app.cloud.errors import validation
from app.cloud.params import Params
from app.config import Settings

UNIVERSAL = "arn:aws:scheduler:::aws-sdk:sqs:sendMessage"
ROLE = re.compile(r"arn:aws[a-z-]*:iam::\d{12}:role/[\w+=,.@/-]+")
MAX_INPUT = 256 * 1024
FIELDS = {"Arn", "RoleArn", "Input", "RetryPolicy", "DeadLetterConfig", "SqsParameters"}


@dataclass(frozen=True)
class Delivery:
    queue: str
    # The SendMessage request, before placeholders are filled in.
    request: dict[str, Any]


def _universal(settings: Settings, given: str) -> Delivery:
    try:
        loaded: object = json.loads(given)
    except ValueError:
        loaded = None
    request = cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}
    url, body = request.get("QueueUrl"), request.get("MessageBody")
    parts = url.rstrip("/").split("/") if isinstance(url, str) else []
    if len(parts) < 2 or parts[-2] != settings.cloud_account_id or not isinstance(body, str):
        raise validation("Input is JSON with the QueueUrl of a queue here and a MessageBody.")
    return Delivery(parts[-1], request)


def read(settings: Settings, target: Params) -> Delivery:
    """The delivery a Target describes. The same reading is used to check and to deliver."""
    arn = params.text(target, "Arn")
    given = params.optional_text(target, "Input")
    if arn == UNIVERSAL:
        if "SqsParameters" in target:
            raise validation("SqsParameters is for a queue's ARN, not the universal target.")
        return _universal(settings, given or "")
    name = queues.name_in_arn(settings, arn)
    if name is None:
        raise validation(
            f"This server delivers only to its own SQS queues, by ARN or with {UNIVERSAL}. "
            f"{arn} is not supported."
        )
    url = f"http://127.0.0.1:{settings.cloud_port}/{settings.cloud_account_id}/{name}"
    request: dict[str, Any] = {"QueueUrl": url}
    if given is not None:
        request["MessageBody"] = given
    group = params.mapping(target, "SqsParameters").get("MessageGroupId")
    if group is not None:
        if not isinstance(group, str) or not 1 <= len(group) <= 128:
            raise validation("MessageGroupId is 1 to 128 characters.")
        request["MessageGroupId"] = group
    return Delivery(name, request)


def check(context: Context, target: Params) -> None:
    """Refuse what could never be delivered, and queues the caller's key may not use."""
    unknown = sorted(set(target) - FIELDS)
    if unknown:
        raise validation(f"This server does not support {', '.join(unknown)}.")
    if not ROLE.fullmatch(params.text(target, "RoleArn")):
        raise validation("RoleArn must be the ARN of an IAM role.")
    given = params.optional_text(target, "Input")
    if given is not None and not 1 <= len(given.encode()) <= MAX_INPUT:
        raise validation("Input is from 1 byte to 256 KB.")
    queues.allow(context, read(context.settings, target).queue)
    policy = params.mapping(target, "RetryPolicy")
    for name, low, high in (
        ("MaximumEventAgeInSeconds", 60, 86400),
        ("MaximumRetryAttempts", 0, 185),
    ):
        value = policy.get(name, low)
        if not isinstance(value, int) or not low <= value <= high:
            raise validation(f"{name} is from {low} to {high}.")
    if "DeadLetterConfig" in target:
        dead = params.mapping(target, "DeadLetterConfig").get("Arn")
        name = queues.name_in_arn(context.settings, dead) if isinstance(dead, str) else None
        if name is None or name.endswith(".fifo"):
            raise validation("The dead letter queue is a standard queue here, given by its ARN.")
        queues.allow(context, name)
