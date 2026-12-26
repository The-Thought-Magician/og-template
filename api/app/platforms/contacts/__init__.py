"""Contacts in a customer system. A platform file has PLATFORM and `connect(http) -> Contacts`.

A platform whose API can add a note to a contact also has `add_note`; the others do not.
"""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class Contact:
    email: str
    first_name: str = ""
    last_name: str = ""


class Contacts(Protocol):
    async def save(self, contact: Contact) -> str:
        """Create the contact, or update the one with this email, and return the platform's id.

        An empty name changes nothing. Raises PlatformError.
        """
        ...


@runtime_checkable
class Notes(Protocol):
    async def add_note(self, contact_id: str, text: str) -> None:
        """`contact_id` is what `save` returned. Raises PlatformError."""
        ...


def known(**fields: str) -> dict[str, str]:
    """The fields that have a value, so that an empty one never overwrites what is stored."""
    return {name: value for name, value in fields.items() if value}


def full_name(contact: Contact) -> str:
    return " ".join(part for part in (contact.first_name, contact.last_name) if part)
