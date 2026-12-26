"""Reading and changing DNS records. A platform file has PLATFORM and `connect(http) -> Dns`.

A change is one record: added, changed or removed. Every platform reads the zone again before it
writes, and refuses when the record to change is no longer as the plan saw it. A platform that
cannot write something exactly refuses, and never writes a near miss.
"""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import ClassVar, Protocol


@dataclass(frozen=True)
class Record:
    # Relative to the zone: "@" is the zone itself.
    name: str
    type: str
    value: str
    ttl: int | None = None
    # For MX, where the platform keeps it apart from the value.
    priority: int | None = None
    # What the platform calls this record. Not part of what a record is.
    ref: str = field(default="", compare=False)


@dataclass(frozen=True)
class Change:
    """No `before` is an add, no `after` a removal."""

    before: Record | None
    after: Record | None

    @property
    def record(self) -> Record:
        found = self.before or self.after
        assert found
        return found


class DnsRefused(Exception):
    """Why nothing was written. The text is safe to show."""


class Dns(Protocol):
    # Whether all records of one name and type share one TTL.
    shared_ttl: ClassVar[bool]

    async def records(self, zone: str) -> list[Record]: ...

    async def apply(self, zone: str, change: Change) -> None:
        """Raises DnsRefused or PlatformError."""
        ...


def relative(name: str, zone: str) -> str:
    """A platform's full name as a name in the zone."""
    name, zone = name.rstrip(".").lower(), zone.rstrip(".").lower()
    if name == zone:
        return "@"
    if not name.endswith(f".{zone}"):
        raise DnsRefused("A record is outside this zone. Check the platform's zone setting.")
    return name.removesuffix(f".{zone}")


def absolute(name: str, zone: str) -> str:
    """A name in the zone as a full name, without the final dot."""
    return zone.rstrip(".") if name == "@" else f"{name}.{zone.rstrip('.')}"


def find(records: Sequence[Record], change: Change) -> Record | None:
    """The record a change is about, as it is now. For an add, checks it is not there yet."""
    if change.before is None:
        new = change.record
        if any((r.name, r.type, r.value) == (new.name, new.type, new.value) for r in records):
            raise DnsRefused("That record is already there.")
        return None
    found = [r for r in records if r == change.before]
    if len(found) != 1:
        raise DnsRefused(
            "The zone changed since the plan was made, so nothing was written."
            if not found
            else "Two records look the same, so this cannot tell which one to change."
        )
    return found[0]


class PerRecord(ABC):
    """Platforms that create, update and delete one record at a time."""

    shared_ttl: ClassVar[bool] = False
    # Types whose whole meaning is a name, a value, a TTL and a priority.
    writable: ClassVar[frozenset[str]] = frozenset(
        {"A", "AAAA", "ALIAS", "CNAME", "MX", "NS", "TXT"}
    )

    @abstractmethod
    async def records(self, zone: str) -> list[Record]: ...

    @abstractmethod
    async def create(self, zone: str, record: Record) -> None: ...

    @abstractmethod
    async def update(self, zone: str, before: Record, after: Record) -> None: ...

    @abstractmethod
    async def delete(self, zone: str, record: Record) -> None: ...

    async def apply(self, zone: str, change: Change) -> None:
        wanted = change.record
        if wanted.type not in self.writable:
            raise DnsRefused(f"This platform's {wanted.type} records cannot be written exactly.")
        if change.after and change.after.type == "MX" and change.after.priority is None:
            raise DnsRefused("An MX record needs --priority.")
        current = find(await self.records(zone), change)
        if current is None:
            assert change.after
            await self.create(zone, change.after)
        elif change.after is None:
            await self.delete(zone, current)
        else:
            await self.update(zone, current, change.after)


@dataclass(frozen=True)
class RecordSet:
    """Every value of one name and type, as the platforms that write whole sets keep them."""

    name: str
    type: str
    ttl: int
    values: tuple[str, ...]
    # What the platform needs to write the set back without losing anything.
    raw: object = field(default=None, compare=False)


class SetBased(ABC):
    """Platforms that write every value of a name and type at once.

    Values are written as the platform writes them, so an MX priority is part of the value.
    """

    shared_ttl: ClassVar[bool] = True

    @abstractmethod
    async def sets(self, zone: str) -> list[RecordSet]: ...

    @abstractmethod
    async def write(self, zone: str, old: RecordSet | None, new: RecordSet | None) -> None:
        """Replace `old` with `new`. No `old` creates the set, no `new` deletes it."""
        ...

    async def records(self, zone: str) -> list[Record]:
        return [
            Record(s.name, s.type, value, s.ttl)
            for s in await self.sets(zone)
            for value in s.values
        ]

    async def apply(self, zone: str, change: Change) -> None:
        wanted = change.record
        if change.after and change.after.priority is not None:
            raise DnsRefused("Write the priority in the value, such as '10 mail.example.com.'.")
        found = [s for s in await self.sets(zone) if (s.name, s.type) == (wanted.name, wanted.type)]
        if len(found) > 1:
            raise DnsRefused("This platform has several sets for that name and type.")
        old = found[0] if found else None
        values = list(old.values) if old else []
        records = [Record(wanted.name, wanted.type, v, old.ttl) for v in values] if old else []
        current = find(records, change)
        ttl = (change.after.ttl if change.after else None) or (old.ttl if old else 3600)
        if current is None:
            assert change.after
            values.append(change.after.value)
        elif change.after is None:
            values.remove(current.value)
        else:
            if change.after.value != current.value and change.after.value in values:
                raise DnsRefused("That record is already there.")
            values[values.index(current.value)] = change.after.value
        if not values:
            new = None
        elif old:
            new = replace(old, ttl=ttl, values=tuple(values))
        else:
            new = RecordSet(wanted.name, wanted.type, ttl, tuple(values))
        await self.write(zone, old, new)
