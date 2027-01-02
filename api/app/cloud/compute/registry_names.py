"""Names, tags, digests and upload ids of the registries, checked before any of them is used.

The checks follow the OCI distribution spec. A name that fails a check is never put in SQL by
itself: the database
gets it only as a bound value, and a path is never built from it.
"""

import re

from app.cloud.compute.registry_errors import Fault

_SEGMENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
NAME = re.compile(rf"^{_SEGMENT}(?:/{_SEGMENT})*$")
TAG = re.compile(r"^[a-zA-Z0-9_][a-zA-Z0-9._-]{0,127}$")
DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")
UPLOAD_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAX_NAME = 255


def check_name(name: str) -> str:
    """A repository name is lowercase path segments, at most 255 characters."""
    if len(name) > MAX_NAME or NAME.match(name) is None:
        raise Fault(
            "name_invalid",
            "The repository name is not valid: use lowercase letters, digits and separators.",
        )
    return name


def check_tag(tag: str) -> str:
    """A tag is up to 128 letters, digits and the marks . _ -, and it does not start with a dash or
    a dot."""
    if TAG.match(tag) is None:
        raise Fault(
            "tag_invalid",
            "The tag is not valid: use letters, digits, dots, dashes and underscores.",
        )
    return tag


def check_digest(digest: str) -> str:
    """Only sha256 digests are made and checked here."""
    if DIGEST.match(digest) is None:
        raise Fault("digest_invalid", "The digest is not a sha256 digest of 64 hex characters.")
    return digest


def is_digest(reference: str) -> bool:
    return reference.startswith("sha256:")


def check_upload_id(upload_id: str) -> str:
    """An upload id is a random UUID made by this server."""
    if UPLOAD_ID.match(upload_id) is None:
        raise Fault("upload_unknown", "The upload is not known.", 404)
    return upload_id


def prefixes(name: str) -> list[str]:
    """Each way to cut a name at a slash, longest first: a/b/c gives a/b/c, a/b and a.

    A data-plane name is a repository's name, then an image name after a slash; the rows say where
    the repository ends.
    """
    parts = name.split("/")
    return ["/".join(parts[:n]) for n in range(len(parts), 0, -1)]
