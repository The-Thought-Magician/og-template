"""Telegram, through its Bot API: https://core.telegram.org/bots/api

The token is part of every address, so no address is ever logged or put in an error.
"""

from typing import Any
from uuid import UUID

import httpx

from app.assistant.channel import Event, Pressed, Said
from app.platforms import PlatformError, call, read_answer

# Characters in one message. Counting UTF-16 units stays under it however Telegram counts.
LIMIT = 4096
WAIT = 50


def parts(text: str) -> list[str]:
    found: list[str] = []
    while text:
        end = len(text.encode("utf-16-le")[: LIMIT * 2].decode("utf-16-le", errors="ignore"))
        if end < len(text):
            line = text.rfind("\n", end // 2, end)
            if line > 0:
                found.append(text[:line])
                text = text[line + 1 :]
                continue
        found.append(text[:end])
        text = text[end:]
    return found


def _event(update: dict[str, Any]) -> Event:
    if pressed := update.get("callback_query"):
        answer, _, action = str(pressed.get("data", "")).partition(":")
        try:
            action_id = UUID(hex=action)
        except ValueError:
            return None
        if answer not in ("y", "n"):
            return None
        return Pressed(pressed["from"]["id"], action_id, answer == "y", pressed["id"])
    message = update.get("message")
    if not message or "text" not in message or "via_bot" in message:
        return None
    sender = message.get("from", {}).get("id")
    # Only a private chat, where the chat and the sender are one.
    if message["chat"]["type"] != "private" or message["chat"]["id"] != sender:
        return None
    forwarded = "forward_origin" in message
    return Said(sender, message["text"], forwarded, message["message_id"])


class Telegram:
    def __init__(self, http: httpx.AsyncClient, token: str) -> None:
        self.http = http
        self.token = token

    async def _call(self, method: str, body: dict[str, Any], wait: float = 10) -> object:
        request = self.http.build_request(
            "POST",
            f"https://api.telegram.org/bot{self.token}/{method}",
            json=body,
            timeout=wait,
        )
        response = await call("Telegram", self.http, request)
        return read_answer("Telegram", response, "result")

    async def react(self, recipient: int, message_id: int, emoji: str) -> None:
        reaction = [{"type": "emoji", "emoji": emoji}] if emoji else []
        body = {"chat_id": recipient, "message_id": message_id, "reaction": reaction}
        # Short, so that a slow answer does not hold up the next reaction for long.
        await self._call("setMessageReaction", body, 5)

    async def receive(self, offset: int) -> list[tuple[int, Event]]:
        body = {"offset": offset, "timeout": WAIT, "allowed_updates": ["message", "callback_query"]}
        updates: Any = await self._call("getUpdates", body, WAIT + 10)
        return [(update["update_id"], _event(update)) for update in updates]

    async def send(self, recipient: int, text: str, approval: UUID | None) -> None:
        pieces = parts(text)
        for number, piece in enumerate(pieces):
            body: dict[str, Any] = {
                "chat_id": recipient,
                "text": piece,
                # A preview would fetch the address, and an address can carry private words.
                "link_preview_options": {"is_disabled": True},
            }
            if approval and number == len(pieces) - 1:
                buttons = [
                    {"text": "Approve", "callback_data": f"y:{approval.hex}"},
                    {"text": "Refuse", "callback_data": f"n:{approval.hex}"},
                ]
                body["reply_markup"] = {"inline_keyboard": [buttons]}
            try:
                await self._call("sendMessage", body)
            except PlatformError:
                if number:
                    # Sending again would repeat the parts that already arrived.
                    raise PlatformError("Telegram", code="partly_sent") from None
                raise

    async def answer(self, reply_id: str, text: str) -> None:
        await self._call("answerCallbackQuery", {"callback_query_id": reply_id, "text": text[:200]})
