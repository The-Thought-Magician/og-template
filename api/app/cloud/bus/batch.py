"""Batches: one transfer that carries many messages, as the client's send_batch sends it.

The transfer's message format is 0x80013700. Its message has one data section for each message
of the batch, and each data section holds that message's full encoded AMQP message, as it was
sent. The messages are kept as they came, so the wire passes each one on unchanged.
"""

from __future__ import annotations

from app.cloud.bus.codec import CodecError, decode_message

BATCH_FORMAT = 0x80013700
# The size of one batch in the standard tier. Not confirmed for the premium tier.
MAX_BATCH_BYTES = 256 * 1024


def split_batch(payload: bytes) -> list[bytes]:
    """The messages of a batch, each as it was sent. Every one must decode as a message."""
    message = decode_message(payload)
    if not message.data:
        raise CodecError("A batch has no messages.")
    for child in message.data:
        if not child:
            raise CodecError("A batch has an empty message.")
        decode_message(child)
    return list(message.data)


def batch_bytes(messages: list[bytes]) -> int:
    """The size of a batch for the limit: the messages' bytes, as the client counts them."""
    return sum(len(message) for message in messages)


__all__ = ["BATCH_FORMAT", "MAX_BATCH_BYTES", "batch_bytes", "split_batch"]
