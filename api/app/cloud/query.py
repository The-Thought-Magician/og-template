"""The older SQS query protocol: form values in, XML out."""

from typing import Any, cast
from xml.sax.saxutils import escape

from app.cloud.errors import CloudError, invalid

NAMESPACE = "http://queue.amazonaws.com/doc/2012-11-05/"
LISTS = {
    "AttributeName": "AttributeNames",
    "MessageSystemAttributeName": "MessageSystemAttributeNames",
    "MessageAttributeName": "MessageAttributeNames",
    "TagKey": "TagKeys",
}
MAPS = {"Attribute": ("Attributes", "Name"), "Tag": ("Tags", "Key")}
ATTRIBUTES = {
    "MessageAttribute": "MessageAttributes",
    "MessageSystemAttribute": "MessageSystemAttributes",
}
ENTRIES = (
    "SendMessageBatchRequestEntry",
    "DeleteMessageBatchRequestEntry",
    "ChangeMessageVisibilityBatchRequestEntry",
)
Tree = dict[str, Any]
NAMED = {
    "Attributes": ("Attribute", "Name"),
    "MessageAttributes": ("MessageAttribute", "Name"),
    "Tags": ("Tag", "Key"),
}
SINGLE = {"QueueUrls": "QueueUrl", "queueUrls": "QueueUrl", "Messages": "Message"}


def _tree(form: dict[str, str]) -> Tree:
    """A.1.B=x becomes {"A": {"1": {"B": "x"}}}."""
    root: Tree = {}
    for key, value in form.items():
        node = root
        *path, last = key.split(".")
        for part in path:
            node = node.setdefault(part, {})
            if not isinstance(node, dict):
                raise invalid(f"The parameter {key} cannot be read.")
        node[last] = value
    return root


def _numbered(node: object) -> list[Any]:
    if not isinstance(node, dict) or not all(key.isdigit() for key in node):
        raise invalid("A list parameter is numbered from 1.")
    return [node[key] for key in sorted(node, key=int)]


def _pairs(node: object, name: str, value: str) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for item in _numbered(node):
        if not isinstance(item, dict) or not isinstance(item.get(name), str) or value not in item:
            raise invalid(f"A map parameter has a {name} and a {value}.")
        found[item[name]] = item[value]
    return found


def _structure(tree: Tree) -> Tree:
    result: Tree = {}
    for key, node in tree.items():
        if key in LISTS:
            result[LISTS[key]] = _numbered(node)
        elif key in MAPS:
            field, name = MAPS[key]
            result[field] = _pairs(node, name, "Value")
        elif key in ATTRIBUTES:
            result[ATTRIBUTES[key]] = _pairs(node, "Name", "Value")
        elif key in ENTRIES:
            items = _numbered(node)
            result["Entries"] = [_structure(i) if isinstance(i, dict) else i for i in items]
        else:
            result[key] = node
    return result


def request(form: dict[str, str]) -> tuple[str, Tree]:
    """The action and its parameters, shaped as the JSON protocol has them."""
    values = _structure(_tree(form))
    action = values.pop("Action", None)
    values.pop("Version", None)
    if not isinstance(action, str):
        raise CloudError("InvalidAction", "The request has no Action.")
    # CreateQueue names its tags in lower case.
    if action == "CreateQueue" and "Tags" in values:
        values["tags"] = values.pop("Tags")
    return action, values


def _element(name: str, value: object) -> str:
    if isinstance(value, dict):
        items = cast("dict[str, object]", value).items()
        inner = "".join(_member(key, item) for key, item in items)
    elif isinstance(value, bool):
        inner = "true" if value else "false"
    else:
        # A carriage return would be read back as a line feed.
        inner = escape(str(value), {"\r": "&#13;"})
    return f"<{name}>{inner}</{name}>"


def _named(name: str, key_name: str, items: dict[str, object]) -> str:
    return "".join(_element(name, {key_name: key, "Value": value}) for key, value in items.items())


def _member(key: str, value: object) -> str:
    """Lists and maps are flat in this protocol: one element per item."""
    if key in NAMED:
        element, key_name = NAMED[key]
        return _named(element, key_name, cast("dict[str, object]", value))
    if isinstance(value, list):
        name = SINGLE.get(key, key)
        return "".join(_element(name, item) for item in cast("list[object]", value))
    return _element(key, value)


def answer(action: str, result: Tree, request_id: str) -> str:
    if "Successful" in result:
        result = {
            f"{action}ResultEntry": result["Successful"],
            "BatchResultErrorEntry": result["Failed"],
        }
    if "Results" in result:
        result = {"ListMessageMoveTasksResultEntry": result["Results"]}
    inner = "".join(_member(key, value) for key, value in result.items())
    metadata = _element("ResponseMetadata", {"RequestId": request_id})
    return (
        f'<?xml version="1.0"?><{action}Response xmlns="{NAMESPACE}">'
        f"<{action}Result>{inner}</{action}Result>{metadata}</{action}Response>"
    )


def error(failure: CloudError, request_id: str) -> str:
    fault = "Receiver" if failure.status >= 500 else "Sender"
    detail = _element(
        "Error", {"Type": fault, "Code": failure.query_code, "Message": failure.message}
    )
    return (
        f'<?xml version="1.0"?><ErrorResponse xmlns="{NAMESPACE}">{detail}'
        f"<RequestId>{request_id}</RequestId></ErrorResponse>"
    )
