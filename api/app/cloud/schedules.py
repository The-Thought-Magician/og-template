"""The EventBridge Scheduler API: schedules, schedule groups and their tags."""

import base64
import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import delete, select, tuple_
from sqlalchemy.dialects.postgresql import insert

from app.cloud import params, targets
from app.cloud.context import Context, wake_worker
from app.cloud.errors import CloudError, validation
from app.cloud.expressions import At, parse
from app.cloud.params import Params
from app.config import Settings
from app.models import CloudOccurrence, CloudSchedule, CloudScheduleGroup, CloudToken

DEFAULT = "default"
NAME = re.compile(r"[0-9a-zA-Z_.-]{1,64}")
TOKEN = re.compile(r"[a-zA-Z0-9_-]{1,64}")
MAX_TAGS = 50
# An at() time this far back still fires: it was meant as now.
AT_GRACE = timedelta(seconds=60)


def group_arn(settings: Settings, group: str) -> str:
    where = f"{settings.cloud_region}:{settings.cloud_account_id}"
    return f"arn:aws:scheduler:{where}:schedule-group/{group}"


def schedule_arn(settings: Settings, group: str, name: str) -> str:
    where = f"{settings.cloud_region}:{settings.cloud_account_id}"
    return f"arn:aws:scheduler:{where}:schedule/{group}/{name}"


def _name(request: Params, field: str, default: str | None = None) -> str:
    value = params.optional_text(request, field) or default
    if value is None or not NAME.fullmatch(value):
        raise validation(f"{field} is 1 to 64 letters, digits, - _ and dots.")
    return value


def allow_group(context: Context, group: str) -> str:
    if not context.caller.may_use_group(group):
        raise CloudError(
            "AccessDeniedException", f"This access key may not use the schedule group {group}."
        )
    return group


def _missing(what: str) -> CloudError:
    return CloudError("ResourceNotFoundException", f"{what} does not exist.")


async def find_group(context: Context, name: str, *, lock: bool = False) -> CloudScheduleGroup:
    if name == DEFAULT:
        # It always exists on Amazon, so it is made when first looked for.
        await context.session.execute(
            insert(CloudScheduleGroup).values(name=DEFAULT, tags={}).on_conflict_do_nothing()
        )
    group = await context.session.get(CloudScheduleGroup, name, with_for_update=lock)
    if group is None:
        raise _missing(f"Schedule group {name}")
    return group


async def once(
    context: Context,
    request: Params,
    operation: str,
    work: Callable[[], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Do `work` once for a ClientToken. A repeat gets the first answer."""
    token = params.optional_text(request, "ClientToken")
    if token is None:
        return await work()
    if not TOKEN.fullmatch(token):
        raise validation("ClientToken is 1 to 64 letters, digits, - and _.")
    content = json.dumps([operation, request], sort_keys=True)
    digest = hashlib.sha256(content.encode()).hexdigest()
    key = context.caller.key_id
    claimed = await context.session.scalar(
        insert(CloudToken)
        .values(token=token, key_id=key, digest=digest, answer={})
        .on_conflict_do_nothing()
        .returning(CloudToken.token)
    )
    row = await context.session.get_one(CloudToken, (token, key))
    if claimed is None:
        if row.digest != digest:
            raise CloudError("ConflictException", "This ClientToken was used for another request.")
        return row.answer
    row.answer = await work()
    return row.answer


async def _find(context: Context, request: Params) -> CloudSchedule:
    name = _name(request, "Name")
    group = allow_group(context, _name(request, "GroupName", DEFAULT))
    row = await context.session.scalar(
        select(CloudSchedule)
        .where(CloudSchedule.group_name == group, CloudSchedule.name == name)
        .with_for_update()
    )
    if row is None:
        raise _missing(f"Schedule {name}")
    return row


def _date(request: Params, field: str) -> float | None:
    """Timestamps arrive as seconds since 1970."""
    value = request.get(field)
    if value is None:
        return None
    if not isinstance(value, int | float) or not 0 <= value < 32503680000:
        raise validation(f"{field} must be a timestamp.")
    return float(value)


def _window(request: Params) -> dict[str, Any]:
    window = params.mapping(request, "FlexibleTimeWindow")
    mode, minutes = window.get("Mode"), window.get("MaximumWindowInMinutes")
    if mode == "OFF" and minutes is None:
        return {"Mode": "OFF"}
    if mode == "FLEXIBLE" and isinstance(minutes, int) and 1 <= minutes <= 1440:
        return {"Mode": "FLEXIBLE", "MaximumWindowInMinutes": minutes}
    raise validation("FlexibleTimeWindow is OFF, or FLEXIBLE with MaximumWindowInMinutes.")


def read_config(context: Context, request: Params) -> dict[str, Any]:
    """The fields of CreateSchedule and UpdateSchedule, checked."""
    expression = params.text(request, "ScheduleExpression")
    zone = params.optional_text(request, "ScheduleExpressionTimezone") or "UTC"
    parse(expression, zone)
    description = params.optional_text(request, "Description")
    if description is not None and len(description) > 512:
        raise validation("Description is at most 512 characters.")
    state = params.optional_text(request, "State") or "ENABLED"
    after = params.optional_text(request, "ActionAfterCompletion") or "NONE"
    if state not in ("ENABLED", "DISABLED") or after not in ("NONE", "DELETE"):
        raise validation("State is ENABLED or DISABLED, ActionAfterCompletion NONE or DELETE.")
    if request.get("KmsKeyArn") is not None:
        raise validation("This server has no key service, so KmsKeyArn is not supported.")
    start, end = _date(request, "StartDate"), _date(request, "EndDate")
    if start is not None and end is not None and end < start:
        raise validation("EndDate must be after StartDate.")
    target = params.mapping(request, "Target")
    targets.check(context, target)
    if "\0" in json.dumps([description, target], ensure_ascii=False):
        raise validation("A NUL character is not allowed.")
    config: dict[str, Any] = {
        "ScheduleExpression": expression,
        "ScheduleExpressionTimezone": zone,
        "State": state,
        "ActionAfterCompletion": after,
        "FlexibleTimeWindow": _window(request),
        "Target": target,
    }
    optional = {"Description": description, "StartDate": start, "EndDate": end}
    return config | {name: value for name, value in optional.items() if value is not None}


def timestamp(value: float) -> datetime:
    return datetime.fromtimestamp(value, UTC)


def first_time(config: dict[str, Any], now: datetime) -> tuple[datetime, datetime | None]:
    """The anchor of a new or changed schedule and when it is first due."""
    expression = parse(config["ScheduleExpression"], config["ScheduleExpressionTimezone"])
    once_only = isinstance(expression, At)
    start = None if once_only else config.get("StartDate")
    anchor = timestamp(start) if start is not None else now
    if config["State"] == "DISABLED":
        return anchor, None
    # A time exactly now counts.
    earliest = max(now, anchor) - (AT_GRACE if once_only else timedelta(microseconds=1))
    following = expression.next_after(earliest, anchor)
    end = None if once_only else config.get("EndDate")
    if following and end is not None and following > timestamp(end):
        following = None
    return anchor, following


async def create_schedule(context: Context, request: Params) -> dict[str, Any]:
    async def work() -> dict[str, Any]:
        name = _name(request, "Name")
        group = allow_group(context, _name(request, "GroupName", DEFAULT))
        config = read_config(context, request)
        await find_group(context, group)
        anchor, next_at = first_time(config, context.now)
        made = await context.session.scalar(
            insert(CloudSchedule)
            .values(
                group_name=group,
                name=name,
                config=config,
                created_at=context.now,
                modified_at=context.now,
                anchor=anchor,
                next_at=next_at,
            )
            .on_conflict_do_nothing()
            .returning(CloudSchedule.id)
        )
        if made is None:
            raise CloudError("ConflictException", f"Schedule {name} already exists.")
        await wake_worker(context.session)
        return {"ScheduleArn": schedule_arn(context.settings, group, name)}

    return await once(context, request, "CreateSchedule", work)


async def update_schedule(context: Context, request: Params) -> dict[str, Any]:
    async def work() -> dict[str, Any]:
        row = await _find(context, request)
        row.config = read_config(context, request)
        row.modified_at = context.now
        row.anchor, row.next_at = first_time(row.config, context.now)
        await context.session.execute(
            delete(CloudOccurrence).where(CloudOccurrence.schedule_id == row.id)
        )
        await wake_worker(context.session)
        return {"ScheduleArn": schedule_arn(context.settings, row.group_name, row.name)}

    return await once(context, request, "UpdateSchedule", work)


async def delete_schedule(context: Context, request: Params) -> dict[str, Any]:
    async def work() -> dict[str, Any]:
        await context.session.delete(await _find(context, request))
        return {}

    return await once(context, request, "DeleteSchedule", work)


def _times(row: CloudSchedule | CloudScheduleGroup) -> dict[str, float]:
    return {
        "CreationDate": row.created_at.timestamp(),
        "LastModificationDate": row.modified_at.timestamp(),
    }


async def get_schedule(context: Context, request: Params) -> dict[str, Any]:
    row = await _find(context, request)
    arn = schedule_arn(context.settings, row.group_name, row.name)
    return row.config | _times(row) | {"Arn": arn, "Name": row.name, "GroupName": row.group_name}


def _paging(request: Params) -> tuple[int, list[str] | None]:
    size = params.number(request, "MaxResults", 1, 100, 100)
    assert size is not None
    token = params.optional_text(request, "NextToken")
    if token is None:
        return size, None
    try:
        loaded: object = json.loads(base64.urlsafe_b64decode(token))
    except ValueError:
        loaded = None
    parts = cast("list[object]", loaded) if isinstance(loaded, list) else []
    if not parts or not all(isinstance(part, str) for part in parts):
        raise validation("NextToken is not valid.")
    return size, cast("list[str]", parts)


def _token(*parts: str) -> str:
    return base64.urlsafe_b64encode(json.dumps(parts).encode()).decode()


async def list_schedules(context: Context, request: Params) -> dict[str, Any]:
    size, after = _paging(request)
    mine = context.caller.group_prefix
    group = params.optional_text(request, "ScheduleGroup")
    prefix = params.optional_text(request, "NamePrefix") or ""
    state = params.optional_text(request, "State")
    if group is not None:
        allow_group(context, group)
        await find_group(context, group)
    if mine is None:
        return {"Schedules": []}
    query = select(CloudSchedule).where(
        CloudSchedule.group_name.startswith(mine, autoescape=True),
        CloudSchedule.name.startswith(prefix, autoescape=True),
    )
    if group is not None:
        query = query.where(CloudSchedule.group_name == group)
    if state is not None:
        query = query.where(CloudSchedule.config["State"].astext == state)
    if after is not None:
        if len(after) != 2:
            raise validation("NextToken is not valid.")
        query = query.where(tuple_(CloudSchedule.group_name, CloudSchedule.name) > tuple_(*after))
    order = query.order_by(CloudSchedule.group_name, CloudSchedule.name).limit(size + 1)
    rows = list(await context.session.scalars(order))
    answer: dict[str, Any] = {
        "Schedules": [
            _times(row)
            | {
                "Arn": schedule_arn(context.settings, row.group_name, row.name),
                "Name": row.name,
                "GroupName": row.group_name,
                "State": row.config["State"],
                "Target": {"Arn": row.config["Target"]["Arn"]},
            }
            for row in rows[:size]
        ]
    }
    if len(rows) > size:
        answer["NextToken"] = _token(rows[size - 1].group_name, rows[size - 1].name)
    return answer


def _tags(given: object) -> dict[str, str]:
    """A TagList as a map."""
    items = cast("list[object]", given) if isinstance(given, list) else None
    found: dict[str, str] = {}
    for item in items or []:
        tag = cast("dict[str, object]", item) if isinstance(item, dict) else {}
        key, value = tag.get("Key"), tag.get("Value")
        if (
            not isinstance(key, str)
            or not isinstance(value, str)
            or not 1 <= len(key) <= 128
            or not 1 <= len(value) <= 256
            or key.lower().startswith("aws:")
            or "\0" in key + value
        ):
            raise validation("A tag has a Key of 1 to 128 and a Value of 1 to 256 characters.")
        found[key] = value
    if items is None or len(found) > MAX_TAGS:
        raise validation(f"Tags is a list of at most {MAX_TAGS} tags.")
    return found


async def create_schedule_group(context: Context, request: Params) -> dict[str, Any]:
    async def work() -> dict[str, Any]:
        name = allow_group(context, _name(request, "Name"))
        tags = _tags(request.get("Tags", []))
        made = None
        if name != DEFAULT:
            made = await context.session.scalar(
                insert(CloudScheduleGroup)
                .values(name=name, tags=tags, created_at=context.now, modified_at=context.now)
                .on_conflict_do_nothing()
                .returning(CloudScheduleGroup.name)
            )
        if made is None:
            raise CloudError("ConflictException", f"Schedule group {name} already exists.")
        return {"ScheduleGroupArn": group_arn(context.settings, name)}

    return await once(context, request, "CreateScheduleGroup", work)


async def delete_schedule_group(context: Context, request: Params) -> dict[str, Any]:
    async def work() -> dict[str, Any]:
        name = allow_group(context, _name(request, "Name"))
        if name == DEFAULT:
            raise validation("The default group cannot be deleted.")
        # Its schedules go with it, at once rather than in a DELETING state.
        await context.session.delete(await find_group(context, name, lock=True))
        return {}

    return await once(context, request, "DeleteScheduleGroup", work)


def _group(context: Context, row: CloudScheduleGroup) -> dict[str, Any]:
    arn = group_arn(context.settings, row.name)
    return _times(row) | {"Arn": arn, "Name": row.name, "State": "ACTIVE"}


async def get_schedule_group(context: Context, request: Params) -> dict[str, Any]:
    name = allow_group(context, _name(request, "Name"))
    return _group(context, await find_group(context, name))


async def list_schedule_groups(context: Context, request: Params) -> dict[str, Any]:
    size, after = _paging(request)
    prefix = params.optional_text(request, "NamePrefix") or ""
    mine = context.caller.group_prefix
    if mine is None:
        return {"ScheduleGroups": []}
    await find_group(context, DEFAULT)
    query = select(CloudScheduleGroup).where(
        CloudScheduleGroup.name.startswith(mine, autoescape=True),
        CloudScheduleGroup.name.startswith(prefix, autoescape=True),
    )
    if after is not None:
        query = query.where(CloudScheduleGroup.name > after[0])
    order = query.order_by(CloudScheduleGroup.name).limit(size + 1)
    rows = list(await context.session.scalars(order))
    answer: dict[str, Any] = {"ScheduleGroups": [_group(context, row) for row in rows[:size]]}
    if len(rows) > size:
        answer["NextToken"] = _token(rows[size - 1].name)
    return answer


async def _tagged(context: Context, request: Params, *, lock: bool) -> CloudScheduleGroup:
    """Only schedule groups have tags."""
    arn = params.text(request, "ResourceArn")
    name = arn.rpartition("/")[2]
    if arn != group_arn(context.settings, name) or not NAME.fullmatch(name):
        raise validation("ResourceArn is the ARN of a schedule group on this server.")
    return await find_group(context, allow_group(context, name), lock=lock)


def _listed(tags: dict[str, Any]) -> dict[str, Any]:
    return {"Tags": [{"Key": key, "Value": value} for key, value in sorted(tags.items())]}


async def list_tags_for_resource(context: Context, request: Params) -> dict[str, Any]:
    return _listed((await _tagged(context, request, lock=False)).tags)


async def tag_resource(context: Context, request: Params) -> dict[str, Any]:
    group = await _tagged(context, request, lock=True)
    tags = group.tags | _tags(request.get("Tags"))
    if len(tags) > MAX_TAGS:
        raise validation(f"A schedule group has at most {MAX_TAGS} tags.")
    group.tags = tags
    return {}


async def untag_resource(context: Context, request: Params) -> dict[str, Any]:
    group = await _tagged(context, request, lock=True)
    keys = params.texts(request, "TagKeys")
    group.tags = {key: value for key, value in group.tags.items() if key not in keys}
    return {}
