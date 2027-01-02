"""The errors of the registries. Each part says a fault in its own kinds; each cloud names its own
error for a kind.

The store raises `Fault` with a kind, never a cloud's code. Each cloud's module turns a `Fault` into
its own refusal
with `to_refused`, and the OCI part turns it into the distribution spec's error list.
"""

from collections.abc import Mapping

from app.cloud.call import Refused


class Fault(Exception):
    """A registry call failed. `kind` is one of the kinds of the store; `message` is one plain
    sentence."""

    def __init__(self, kind: str, message: str, status: int = 400) -> None:
        super().__init__(kind, message, status)
        self.kind = kind
        self.message = message
        self.status = status


def to_refused(fault: Fault, codes: Mapping[str, str]) -> Refused:
    """The cloud's refusal for a fault. A kind the cloud does not name falls back to its generic
    error."""
    return Refused(codes.get(fault.kind, codes["other"]), fault.message, fault.status)


def oci_error(code: str, message: str, detail: object = None) -> dict[str, list[dict[str, object]]]:
    """One entry of the distribution spec's error list."""
    entry: dict[str, object] = {"code": code, "message": message}
    if detail is not None:
        entry["detail"] = detail
    return {"errors": [entry]}
