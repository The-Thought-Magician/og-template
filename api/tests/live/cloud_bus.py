# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Azure Service Bus client (azure-servicebus) against a running bus.

It prints each check that passed, and stops at the first one that fails.

It is not part of the test run. Set these first, with the lines `key add --cloud azure` printed:

    SERVICEBUS_CONNECTION_STRING  the connection string the server printed
    BUS_CUSTOM_ENDPOINT           optional, sb://host:port of CLOUD_BUS_PORT, when the client must
    dial that port
    BUS_CA_FILE                   optional, the CA file of the bus's certificate, when it is not
    trusted already
    BUS_QUEUE                     optional, the queue to use (orders-1 by default)

The key's prefix must cover the queue. The administration client is not run here, because it
reaches only https on the namespace host, so it needs a certificate for that host.
"""

import os
from datetime import UTC, datetime, timedelta

from azure.servicebus import (
    ServiceBusClient,
    ServiceBusMessage,
    ServiceBusReceiveMode,
    ServiceBusSubQueue,
    TransportType,
)


def check(name: str, ok: bool) -> None:
    if not ok:
        raise SystemExit(f"FAILED: {name}")
    print(f"ok: {name}")


def client_options() -> dict[str, str]:
    options: dict[str, str] = {}
    if endpoint := os.environ.get("BUS_CUSTOM_ENDPOINT"):
        options["custom_endpoint_address"] = endpoint
        # A custom endpoint defaults to AMQP over WebSockets; our bus speaks AMQP over TLS.
        options["transport_type"] = TransportType.Amqp
    if ca_file := os.environ.get("BUS_CA_FILE"):
        options["connection_verify"] = ca_file
    return options


def main() -> None:
    queue = os.environ.get("BUS_QUEUE", "orders-1")
    connection = os.environ["SERVICEBUS_CONNECTION_STRING"]
    with ServiceBusClient.from_connection_string(connection, **client_options()) as client:
        with client.get_queue_sender(queue) as sender:
            sender.send_messages(
                ServiceBusMessage("hello", application_properties={"kind": "live"})
            )
        check("a message is sent", True)

        with client.get_queue_receiver(queue, max_wait_time=5) as receiver:
            [message] = receiver.receive_messages(max_message_count=1, max_wait_time=5)
            check("the message comes back with its body", b"".join(message.body) == b"hello")
            receiver.abandon_message(message)
            check("an abandoned message is back", True)

            [again] = receiver.receive_messages(max_message_count=1, max_wait_time=5)
            receiver.dead_letter_message(again, reason="live", error_description="check")
            check("a message is dead lettered", True)

        with client.get_queue_receiver(
            queue, sub_queue=ServiceBusSubQueue.DEAD_LETTER, max_wait_time=5
        ) as dead:
            [letter] = dead.receive_messages(max_message_count=1, max_wait_time=5)
            check("the dead letter has its reason", letter.dead_letter_reason == "live")
            dead.complete_message(letter)

        with client.get_queue_sender(queue) as sender:
            sequence = sender.schedule_messages(
                ServiceBusMessage("later"), datetime.now(UTC) + timedelta(minutes=5)
            )
            sender.cancel_scheduled_messages(sequence)
            check("a scheduled message is cancelled", True)

        with client.get_queue_receiver(
            queue, receive_mode=ServiceBusReceiveMode.RECEIVE_AND_DELETE, max_wait_time=2
        ) as receiver:
            check("nothing is left behind", receiver.receive_messages(max_wait_time=2) == [])


if __name__ == "__main__":
    main()
