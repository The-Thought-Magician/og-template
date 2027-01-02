"""RDS and ElastiCache's query calls: a form post to `/`, with `Action` and `Version` in the form.

A list is written `Name.member.N` (or `Name.<Member>.N` when the member has its own name, as
RDS tags do: `Tags.Tag.1.Key`). The parser keeps every field as a flat key, and the helpers here
read the lists and the tags back. Nothing is put into SQL or a shell line; a key is only ever
compared with the names this server knows.
"""

import re
from dataclasses import dataclass, field
from urllib.parse import parse_qsl

from app.cloud.call import Refused

# The most fields one form may hold, as the queue server allows.
MAX_FIELDS = 1000
# The most tags one resource holds; every call that sets tags is checked against it.
MAX_TAGS = 50
INDEX = re.compile(r"[1-9][0-9]{0,3}")
NUMBER = re.compile(r"-?[0-9]{1,12}")


def _invalid(message: str) -> Refused:
    return Refused("InvalidParameterValue", message, 400)


@dataclass(frozen=True)
class Params:
    """The fields of one call, without Action and Version. Keys are as sent."""

    flat: dict[str, str] = field(default_factory=dict)

    def has(self, name: str) -> bool:
        return name in self.flat or any(key.startswith(name + ".") for key in self.flat)

    def top_names(self) -> set[str]:
        return {key.split(".", 1)[0] for key in self.flat}

    def reject(self, allowed: set[str], reasons: dict[str, str]) -> None:
        """Refuses any parameter the call must not use. Nothing is ignored silently."""
        for name in sorted(self.top_names() - allowed):
            reason = reasons.get(name, "This server does not take it.")
            raise Refused("UnsupportedOperation", f"{name}: {reason}", 400)

    def text(
        self, name: str, *, low: int = 0, high: int | None = None, required: bool = False
    ) -> str | None:
        value = self.flat.get(name)
        if value is None:
            if required:
                raise Refused("MissingParameter", f"The request must contain {name}.", 400)
            return None
        if len(value) < low or (high is not None and len(value) > high):
            raise _invalid(f"{name} is not a string of the allowed length.")
        return value

    def integer(self, name: str, low: int, high: int, *, required: bool = False) -> int | None:
        value = self.flat.get(name)
        if value is None:
            if required:
                raise Refused("MissingParameter", f"The request must contain {name}.", 400)
            return None
        if not NUMBER.fullmatch(value) or not low <= int(value) <= high:
            raise _invalid(f"{name} is outside its allowed range.")
        return int(value)

    def flag(self, name: str, default: bool = False) -> bool:
        value = self.flat.get(name)
        if value is None:
            return default
        if value not in ("true", "false"):
            raise _invalid(f"{name} must be true or false.")
        return value == "true"

    def items(self, name: str) -> list[dict[str, str]]:
        """The numbered items of a list, as dicts of their fields. A plain member has the key
        ``""``.

        Numbers must be 1 to N with no gaps and no repeats, as the cloud reads them.
        """
        found: dict[int, dict[str, str]] = {}
        prefix = name + "."
        for key, value in self.flat.items():
            if not key.startswith(prefix):
                continue
            # Shape: <Member>.<N>[.<Field>], where the member name is not checked.
            parts = key[len(prefix) :].split(".")
            if len(parts) < 2 or not INDEX.fullmatch(parts[1]):
                raise _invalid(f"The list {name} is numbered from 1.")
            index = int(parts[1])
            sub = ".".join(parts[2:])
            item = found.setdefault(index, {})
            if sub in item:
                raise _invalid(f"The list {name} repeats item {index}.")
            item[sub] = value
        if sorted(found) != list(range(1, len(found) + 1)):
            raise _invalid(f"The list {name} must be numbered 1 to {len(found)}.")
        return [found[index] for index in sorted(found)]

    def texts(self, name: str, limit: int = 100) -> list[str]:
        """A list of plain values, such as `VpcSecurityGroupIds.member.N`."""
        items = self.items(name)
        if len(items) > limit:
            raise _invalid(f"{name} holds more than {limit} items.")
        if any(set(item) != {""} for item in items):
            raise _invalid(f"{name} must hold plain values.")
        return [item[""] for item in items]

    def tags(self, name: str = "Tags") -> dict[str, str]:
        """Tags written `Tags.Tag.N.Key` and `Tags.Tag.N.Value`. A key may appear only once, and a
        resource holds at most MAX_TAGS, whichever call sets them."""
        found: dict[str, str] = {}
        for item in self.items(name):
            if set(item) != {"Key", "Value"}:
                raise _invalid(f"Each tag in {name} needs a Key and a Value.")
            if item["Key"] in found:
                raise _invalid(f"The tag {item['Key']} is given twice.")
            found[item["Key"]] = item["Value"]
        if len(found) > MAX_TAGS:
            raise Refused(
                "TagQuotaPerResourceExceeded", f"A resource holds at most {MAX_TAGS} tags.", 400
            )
        return found


def decode(text: str) -> tuple[str, Params]:
    """The action and its fields. Each value is read once; a NUL character is refused."""
    try:
        pairs = parse_qsl(text, keep_blank_values=True, max_num_fields=MAX_FIELDS)
    except ValueError:
        raise _invalid("The request has too many parameters.") from None
    flat: dict[str, str] = {}
    for key, value in pairs:
        if "\x00" in key or "\x00" in value:
            raise _invalid("A parameter holds a NUL character.")
        if key in flat:
            raise _invalid(f"The parameter {key} is repeated.")
        flat[key] = value
    action = flat.pop("Action", None)
    flat.pop("Version", None)
    if not action:
        raise Refused("MissingAction", "The request has no Action.", 400)
    return action, Params(flat)
