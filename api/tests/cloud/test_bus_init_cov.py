"""A link detaches through its close hook, and a link that has no hook detaches quietly."""

from app.cloud.bus import Link, Peer


async def test_a_link_with_no_close_hook_detaches_without_error() -> None:
    link = Link(name="l", address="orders-1", role="send", filters={}, peer=Peer())
    await link.detach("amqp:link:detach-forced", "stopped")
    await link.detach()


async def test_a_link_detaches_through_its_close_hook_with_the_condition_and_description() -> None:
    calls: list[tuple[str, str]] = []

    async def close(condition: str, description: str) -> None:
        calls.append((condition, description))

    link = Link(name="l", address="orders-1", role="send", filters={}, peer=Peer(), _close=close)
    await link.detach("amqp:link:detach-forced", "stopped")
    assert calls == [("amqp:link:detach-forced", "stopped")]
