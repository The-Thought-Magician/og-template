"""Reads a Google REST address into what it asks for, and the request's query and JSON body."""

import json
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused, Request
from app.cloud.secrets.google_values import NAME, PROJECT, bad

NOT_FOUND = Refused("NOT_FOUND", "Method not found.", 404)

# The route of each address shape and method, and the verb after the colon, if any.
ACTIONS: dict[tuple[str, str, str | None], str] = {
    ("secrets", "POST", None): "create_secret",
    ("secrets", "GET", None): "list_secrets",
    ("secret", "GET", None): "get_secret",
    ("secret", "PATCH", None): "update_secret",
    ("secret", "DELETE", None): "delete_secret",
    ("secret", "POST", "addVersion"): "add_version",
    ("secret", "POST", "rotateSecret"): "refuse_rotation",
    ("secret", "POST", "enableManagedRotation"): "refuse_rotation",
    ("secret", "GET", "getIamPolicy"): "refuse_iam",
    ("secret", "POST", "setIamPolicy"): "refuse_iam",
    ("secret", "POST", "testIamPermissions"): "refuse_iam",
    ("versions", "GET", None): "list_versions",
    ("version", "GET", None): "get_version",
    ("version", "GET", "access"): "access_version",
    ("version", "POST", "enable"): "change_version",
    ("version", "POST", "disable"): "change_version",
    ("version", "POST", "destroy"): "change_version",
    ("backups", "POST", None): "create_backup",
    ("backups", "GET", None): "list_backups",
    ("backup", "GET", None): "get_backup",
    ("backup", "PATCH", None): "update_backup",
    ("backup", "DELETE", None): "delete_backup",
    ("backup", "POST", "restore"): "restore_backup",
    ("operations", "GET", None): "list_operations",
    ("operation", "GET", None): "get_operation",
    ("operation", "POST", "cancel"): "cancel_operation",
    ("location", "GET", None): "get_location",
    ("locations", "GET", None): "list_locations",
}
# Addresses that exist only inside a location, since backups and operations are regional.
REGIONAL = frozenset({"backups", "backup", "operations", "operation"})


@dataclass(frozen=True)
class Place:
    """The project, and the location if the address has one."""

    project: str
    location: str | None

    @property
    def scope(self) -> str:
        """Where a secret of this place is kept: `projects/p` or `projects/p/locations/l`."""
        base = f"projects/{self.project}"
        return base if self.location is None else f"{base}/locations/{self.location}"


@dataclass(frozen=True)
class Route:
    action: str
    place: Place
    # The secret, backup, operation or location id, and the version number or alias.
    item: str | None
    version: str | None
    verb: str | None


def name_of(text: str, what: str) -> str:
    if NAME.fullmatch(text) is None:
        raise bad(f"The {what} {text!r} is not valid.")
    return text


def _shape(rest: list[str], has_location: bool) -> tuple[str, str | None, str | None]:
    """The shape of the part after the project and location, with its ids."""
    if not rest:
        if has_location:
            return "location", None, None
        raise NOT_FOUND
    head = rest[0]
    if head == "locations" and len(rest) == 1 and not has_location:
        return "locations", None, None
    if head == "secrets" and len(rest) == 1:
        return "secrets", None, None
    if head == "secrets" and len(rest) >= 2:
        secret = name_of(rest[1], "secret id")
        if len(rest) == 2:
            return "secret", secret, None
        if rest[2:] == ["versions"]:
            return "versions", secret, None
        if len(rest) == 4 and rest[2] == "versions":
            return "version", secret, rest[3]
    if head == "backups" and len(rest) == 1:
        return "backups", None, None
    if head == "backups" and len(rest) == 2:
        return "backup", name_of(rest[1], "backup id"), None
    if head == "operations" and len(rest) == 1:
        return "operations", None, None
    if head == "operations" and len(rest) == 2:
        return "operation", name_of(rest[1], "operation id"), None
    raise NOT_FOUND


def route(request: Request) -> Route:
    """Raises a refusal for an address this server does not have, or a bad id in it."""
    path, _, verb = unquote(request.raw_path).partition(":")
    if not path.startswith("/v1/projects/"):
        raise NOT_FOUND
    segments = path[len("/v1/projects/") :].split("/")
    project = segments[0]
    if PROJECT.fullmatch(project) is None:
        raise bad("The project id is not valid.")
    rest = segments[1:]
    location = None
    if len(rest) >= 2 and rest[0] == "locations":
        location = name_of(rest[1], "location")
        rest = rest[2:]
    shape, item, version = _shape(rest, location is not None)
    if shape in REGIONAL and location is None:
        raise NOT_FOUND
    key = (shape, request.method, verb or None)
    if key not in ACTIONS:
        raise NOT_FOUND
    return Route(ACTIONS[key], Place(project, location), item, version, verb or None)


def query(request: Request) -> dict[str, str]:
    """The query values. Values of a name given twice are the last one."""
    return dict(parse_qsl(request.query, keep_blank_values=True))


def body(request: Request) -> dict[str, object]:
    """The JSON object in the body; an empty body is an empty object."""
    if not request.body:
        return {}
    try:
        data: object = json.loads(request.body)
    except (ValueError, RecursionError):
        raise bad("The request body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise bad("The request body must be a JSON object.")
    return data


def only(data: dict[str, object], allowed: frozenset[str]) -> None:
    """Refuses a field the resource does not have, as Google's parser does."""
    for field in data:
        if field not in allowed:
            raise bad(f"Unknown field {field!r}.")


def camel(path: str) -> str:
    """`version_aliases` and `versionAliases` name the same field in an update mask."""
    head, *rest = path.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def page_size(query: dict[str, str], default: int, cap: int) -> int:
    """0 or no value means the default; a bigger value is cut to the cap, as Google does."""
    try:
        size = int(query.get("pageSize", "0"))
    except ValueError:
        raise bad("pageSize must be a whole number.") from None
    if size < 0:
        raise bad("pageSize cannot be negative.")
    return min(size or default, cap)


def page_after(call: Call, query: dict[str, str], digest: str, key: str = "after") -> int | None:
    """Where the list continues, from the page token. A token of another list is refused."""
    token = query.get("pageToken")
    if not token:
        return None
    try:
        position = secret_store.open_page(
            auth.server_secret(call.settings), token, "google", digest
        )
    except secret_store.PageError:
        raise bad("The page token is not valid for this list.") from None
    found = position.get(key)
    if not isinstance(found, int) or isinstance(found, bool) or found < 0:
        raise bad("The page token is not valid for this list.")
    return found


def page_token(call: Call, digest: str, position: dict[str, object]) -> str:
    return secret_store.seal_page(auth.server_secret(call.settings), "google", digest, position)
