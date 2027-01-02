"""Replies on the bus: the status a client reads from the application properties.

A reply is correlated with its request by the request's message id, which the client sends
new for each request. The wire encodes the reply and sends it on the link it came in on.
"""

from __future__ import annotations

from typing import Any

from app.cloud.bus.codec import Message


def reply_to(
    request: Message, status: int, text: str, value: Any = None, error: str = ""
) -> Message:
    """A reply to `request`. `error` is a Service Bus condition such as com.microsoft:timeout."""
    application: dict[str, Any] = {"status-code": status, "status-description": text}
    if error:
        application["error-condition"] = error
    return Message(
        properties={"correlation-id": request.properties.get("message-id")},
        application=application,
        value=value,
    )


__all__ = ["reply_to"]
