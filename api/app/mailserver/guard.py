"""Guards that the listeners share: connection slots per address, and bytes sent before TLS.

A listener counts its open connections per IP address, so that one client cannot take every slot.
A client that sends bytes before STARTTLS or before the TLS handshake has finished is refused,
because bytes read in plain text before TLS starts would be taken as part of the encrypted
session (the STARTTLS injection attack, CVE-2011-0411 and its IMAP and SMTP cousins).
"""

from asyncio import StreamReader


def admit(counts: dict[str, int], ip: str, total: int, per_ip: int) -> bool:
    """Take one slot for this address. False when the total or this address is full."""
    if sum(counts.values()) >= total or counts.get(ip, 0) >= per_ip:
        return False
    counts[ip] = counts.get(ip, 0) + 1
    return True


def release(counts: dict[str, int], ip: str) -> None:
    """Give back the slot of this address."""
    left = counts.get(ip, 0) - 1
    if left > 0:
        counts[ip] = left
    else:
        counts.pop(ip, None)


def has_buffered_input(reader: StreamReader) -> bool:
    """True when the client sent more bytes than the line it has just read.

    The reader holds them in its buffer. Python keeps that buffer in a private attribute, and a
    test checks that it is still there on each Python version this server runs on.
    """
    return bool(getattr(reader, "_buffer", b""))


def has_control(text: str) -> bool:
    """True when the text has a control character or a space, which no address or name may have."""
    return any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in text)
