"""Runs the expression trees of amazon_expr.py against one item, and applies update actions.

Everything here works on copies: an update returns a new item and leaves the one it read alone,
so a refused write leaves no change behind. A missing attribute makes a comparison false, as
DynamoDB does. Kinds that cannot be compared give false, except `<>`, which is true.
"""

import copy
from typing import Any

from app.cloud.call import Refused
from app.cloud.data import amazon_types as types
from app.cloud.data.amazon_expr import Names, invalid

Value = dict[str, Any]
Item = dict[str, Value]
Path = tuple[tuple[str, Any], ...]
TYPE_NAMES = {"S", "N", "B", "SS", "NS", "BS", "M", "L", "NULL", "BOOL"}


def _kind(value: Value) -> str:
    return next(iter(value))


def _body(value: Value) -> Any:
    return next(iter(value.values()))


def _mismatch(operand: str) -> Refused:
    return invalid(f"An operand in the update expression has an incorrect data type: {operand}")


def _get(item: Item, path: Path) -> Value | None:
    """The value at a path, or None when some step is missing or of the wrong kind."""
    current: Value | None = {"M": item}
    for step, arg in path:
        if current is None:
            return None
        kind, body = _kind(current), _body(current)
        if step == "name" and kind == "M":
            current = body.get(arg)
        elif step == "index" and kind == "L" and arg < len(body):
            current = body[arg]
        else:
            return None
    return current


def _parent(item: Item, path: Path, create: bool) -> tuple[Any, Any] | None:
    """The container that holds the last step, and that step's key. Creates missing maps when
    `create` is set; an update may only create the last step, never its parents."""
    container: Any = {"M": item}
    for step, arg in path[:-1]:
        kind = _kind(container)
        if step == "name" and kind == "M":
            nxt = _body(container).get(arg)
            if nxt is None:
                return None
            container = nxt
        elif step == "index" and kind == "L" and arg < len(_body(container)):
            container = _body(container)[arg]
        else:
            return None
    last, key = path[-1]
    if _kind(container) == "M" and last == "name":
        return _body(container), key
    if _kind(container) == "L" and last == "index":
        return _body(container), key
    return None


def set_path(item: Item, path: Path, value: Value) -> None:
    """Sets the value at a path. A list index past the end appends, as DynamoDB does."""
    target = _parent(item, path, create=False)
    if target is None:
        raise invalid("The document path provided in the update expression is invalid for update")
    holder, key = target
    if isinstance(holder, list):
        if key < len(holder):
            holder[key] = value
        else:
            holder.append(value)
    else:
        holder[key] = value


def remove_path(item: Item, path: Path) -> None:
    parent = _parent(item, path, create=False)
    if parent is None or _get(item, path) is None:
        return
    holder, key = parent
    if isinstance(holder, list):
        del holder[key]
    else:
        holder.pop(key, None)


def _set_union(left: Value, right: Value) -> Value:
    kind = _kind(left)
    if kind not in types.SETS or _kind(right) != kind:
        raise _mismatch("ADD")
    members = list(_body(left))
    seen = {types.key_text({types.SETS[kind]: m}) for m in members}
    for member in _body(right):
        text = types.key_text({types.SETS[kind]: member})
        if text not in seen:
            members.append(member)
            seen.add(text)
    return {kind: members}


def _set_difference(left: Value, right: Value) -> Value | None:
    kind = _kind(left)
    if kind not in types.SETS or _kind(right) != kind:
        raise _mismatch("DELETE")
    drop = {types.key_text({types.SETS[kind]: m}) for m in _body(right)}
    members = [m for m in _body(left) if types.key_text({types.SETS[kind]: m}) not in drop]
    return {kind: members} if members else None


def add_path(item: Item, path: Path, value: Value) -> None:
    current = _get(item, path)
    if _kind(value) == "N":
        if current is not None and _kind(current) != "N":
            raise _mismatch("ADD")
        base = types.decode_number(_body(current)) if current is not None else 0
        total = base + types.decode_number(_body(value))
        set_path(item, path, {"N": format(total.normalize(), "f")})
        return
    if current is None:
        set_path(item, path, value)
    else:
        set_path(item, path, _set_union(current, value))


def delete_path(item: Item, path: Path, value: Value) -> None:
    current = _get(item, path)
    if current is None:
        return
    remaining = _set_difference(current, value)
    if remaining is None:
        remove_path(item, path)
    else:
        set_path(item, path, remaining)


def evaluate_operand(node: tuple[Any, ...], item: Item, names: Names) -> Value | None:
    kind = node[0]
    if kind == "value":
        return names.value(node[1])
    if kind == "const":
        # A legacy value, written into the request's body; checked here before it is used.
        return types.check_value(node[1])
    if kind == "path":
        return _get(item, node[1])
    if kind == "size":
        return _size(evaluate_operand(node[1], item, names))
    if kind == "arith":
        return _arith(node, item, names)
    return _update_function(node, item, names)


def _size(value: Value | None) -> Value | None:
    if value is None:
        return None
    kind, body = _kind(value), _body(value)
    if kind == "S":
        count = len(body.encode())
    elif kind == "B":
        count = len(types._decode_blob(body))
    elif kind in ("SS", "NS", "BS", "L"):
        count = len(body)
    elif kind == "M":
        count = len(body)
    else:
        raise invalid(
            f"Incorrect operand type for operator or function; operator or function: "
            f"size, operand type: {kind}"
        )
    return {"N": str(count)}


def _arith(node: tuple[Any, ...], item: Item, names: Names) -> Value:
    _, sign, left, right = node
    a = evaluate_operand(left, item, names)
    b = evaluate_operand(right, item, names)
    if a is None or b is None or _kind(a) != "N" or _kind(b) != "N":
        raise _mismatch("SET")
    total = types.decode_number(_body(a)) + (1 if sign == "+" else -1) * types.decode_number(
        _body(b)
    )
    return {"N": format(types.decode_number(str(total)).normalize(), "f")}


def _update_function(node: tuple[Any, ...], item: Item, names: Names) -> Value | None:
    _, name, args = node
    if name == "if_not_exists":
        found = evaluate_operand(args[0], item, names)
        return found if found is not None else evaluate_operand(args[1], item, names)
    left = evaluate_operand(args[0], item, names)
    right = evaluate_operand(args[1], item, names)
    if left is None or right is None or _kind(left) != "L" or _kind(right) != "L":
        raise _mismatch("SET")
    return {"L": list(_body(left)) + list(_body(right))}


def _compare(op: str, left: Value | None, right: Value | None) -> bool:
    if op == "<>":
        if left is None or right is None:
            return left is not right
        return not types.equal(left, right)
    if left is None or right is None:
        return False
    if op == "=":
        return types.equal(left, right)
    if _kind(left) != _kind(right) or _kind(left) not in ("S", "N", "B"):
        return False
    order = types.compare(left, right)
    return {"<": order < 0, "<=": order <= 0, ">": order > 0, ">=": order >= 0}[op]


def _contains(container: Value, needle: Value) -> bool:
    kind = _kind(container)
    if kind == "S" and _kind(needle) == "S":
        return _body(needle) in _body(container)
    if kind == "B" and _kind(needle) == "B":
        return types._decode_blob(_body(needle)) in types._decode_blob(_body(container))
    if kind in types.SETS and _kind(needle) == types.SETS[kind]:
        return any(types.equal({types.SETS[kind]: m}, needle) for m in _body(container))
    if kind == "L":
        return any(types.equal(m, needle) for m in _body(container))
    return False


def _function(name: str, args: list[tuple[Any, ...]], item: Item, names: Names) -> bool:
    if name in ("attribute_exists", "attribute_not_exists"):
        found = evaluate_operand(args[0], item, names) is not None
        return found if name == "attribute_exists" else not found
    left = evaluate_operand(args[0], item, names)
    if name == "attribute_type":
        wanted = evaluate_operand(args[1], item, names)
        if wanted is None or _kind(wanted) != "S" or _body(wanted) not in TYPE_NAMES:
            raise invalid("Invalid AttributeType")
        return left is not None and _kind(left) == _body(wanted)
    right = evaluate_operand(args[1], item, names)
    if left is None or right is None:
        return False
    if name == "begins_with":
        if _kind(left) not in ("S", "B") or _kind(right) != _kind(left):
            return False
        if _kind(left) == "S":
            return _body(left).startswith(_body(right))
        return types._decode_blob(_body(left)).startswith(types._decode_blob(_body(right)))
    return _contains(left, right)


def evaluate(node: tuple[Any, ...], item: Item, names: Names) -> bool:
    """Whether the item meets the condition."""
    kind = node[0]
    if kind == "and":
        return evaluate(node[1], item, names) and evaluate(node[2], item, names)
    if kind == "or":
        return evaluate(node[1], item, names) or evaluate(node[2], item, names)
    if kind == "not":
        return not evaluate(node[1], item, names)
    if kind == "cmp":
        return _compare(
            node[1], evaluate_operand(node[2], item, names), evaluate_operand(node[3], item, names)
        )
    if kind == "between":
        value = evaluate_operand(node[1], item, names)
        low = evaluate_operand(node[2], item, names)
        high = evaluate_operand(node[3], item, names)
        return _compare(">=", value, low) and _compare("<=", value, high)
    if kind == "in":
        value = evaluate_operand(node[1], item, names)
        return value is not None and any(
            types.equal(value, found)
            for found in (evaluate_operand(option, item, names) for option in node[2])
            if found is not None
        )
    return _function(node[1], node[2], item, names)


def update_item(item: Item, actions: list[tuple[str, Any, Any]], names: Names) -> Item:
    """Applies the actions to a copy of the item, in the order the expression gives."""
    result = copy.deepcopy(item)
    for action, target, operand in actions:
        path = target[1]
        if action == "REMOVE":
            remove_path(result, path)
        elif action == "SET":
            value = evaluate_operand(operand, item, names)
            if value is None:
                raise invalid(
                    "The provided expression refers to an attribute that does not exist in the item"
                )
            set_path(result, path, value)
        elif action == "ADD":
            add_path(result, path, _required(operand, item, names))
        else:  # DELETE: the parser gives no other action.
            delete_path(result, path, _required(operand, item, names))
    return result


def _required(operand: tuple[Any, ...], item: Item, names: Names) -> Value:
    """The value an ADD or DELETE adds or removes. Its operand is a value or a constant of a
    legacy request, and neither can be missing from the item, so it always evaluates."""
    value = evaluate_operand(operand, item, names)
    assert value is not None, "an ADD or DELETE operand always has a value"
    return value


def project(item: Item, paths: list[tuple[Any, ...]]) -> Item:
    """The item with only the paths given. A nested path keeps its parents as maps; a list
    element keeps its place in a one-item list (not confirmed against the cloud)."""
    shown: Item = {}
    for path_node in paths:
        path = path_node[1]
        source = _get(item, path)
        if source is not None:
            _place(shown, path, source)
    return shown


def _place(shown: Item, path: Path, value: Value) -> None:
    if len(path) == 1:
        shown[path[0][1]] = value
        return
    (_, arg), rest = path[0], path[1:]
    holder = shown.get(arg)
    if holder is None:
        holder = {"M": {}}
        shown[arg] = holder
    _place_into(holder, rest, value)


def _place_into(holder: Value, path: Path, value: Value) -> None:
    """Places the value under the path in a shown holder. project has found the source at the
    path, so every name step is in a map and every index step is in a list."""
    step, arg = path[0]
    if step == "name":
        if len(path) == 1:
            _body(holder)[arg] = value
        else:
            nxt = _body(holder).get(arg) or {"M": {}}
            _body(holder)[arg] = nxt
            _place_into(nxt, path[1:], value)
        return
    # A list element keeps its place in a one-item list: the element is the value, or the map
    # the rest of the path names.
    element: Value = value if len(path) == 1 else {"M": {}}
    holder.clear()
    holder["L"] = [element]
    if len(path) > 1:
        _place_into(element, path[1:], value)
