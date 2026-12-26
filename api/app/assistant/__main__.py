"""`python -m app.assistant` runs Telegram, reminders and scheduled prompts until stopped."""

import asyncio
import logging
import signal
import sys

from app.assistant import worker
from app.config import Settings


async def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # httpx logs full addresses, and the Telegram address holds the token.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop.set)
    settings = Settings()  # pyright: ignore[reportCallIssue]  (values come from the environment)
    return await worker.run(settings, stop)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
