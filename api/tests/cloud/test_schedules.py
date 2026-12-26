import json
from datetime import UTC, datetime
from typing import Any

import pytest

from .conftest import Aws, arn, refusal

ROLE = "arn:aws:iam::000000000000:role/scheduler"
UNIVERSAL = "arn:aws:scheduler:::aws-sdk:sqs:sendMessage"
GROUP = "arn:aws:scheduler:us-east-1:000000000000:schedule-group/"


def body(**changes: object) -> dict[str, Any]:
    made: dict[str, Any] = {
        "ScheduleExpression": "rate(1 day)",
        "FlexibleTimeWindow": {"Mode": "OFF"},
        "Target": {"Arn": arn("jobs"), "RoleArn": ROLE, "Input": "hi"},
        "State": "DISABLED",
    }
    return made | changes


def target(**changes: object) -> dict[str, Any]:
    return {"Arn": arn("jobs"), "RoleArn": ROLE} | changes


async def create(aws: Aws, name: str, **changes: object) -> dict[str, Any]:
    return await aws.scheduler("POST", f"/schedules/{name}", body(**changes))


async def names(aws: Aws, query: str = "") -> list[str]:
    found = await aws.scheduler("GET", f"/schedules{query}")
    return [schedule["Name"] for schedule in found["Schedules"]]


async def test_create_get_update_delete(aws: Aws) -> None:
    start = datetime(2030, 1, 1, tzinfo=UTC).timestamp()
    made = await create(
        aws,
        "a",
        Description="d",
        StartDate=start,
        EndDate=start + 60,
        ActionAfterCompletion="DELETE",
    )
    assert made["ScheduleArn"].endswith(":schedule/default/a")
    got = await aws.scheduler("GET", "/schedules/a")
    assert got["Description"] == "d" and got["StartDate"] == start and got["GroupName"] == "default"
    assert got["Target"]["Input"] == "hi" and got["CreationDate"] > 0
    assert await refusal(create(aws, "a")) == "ConflictException"
    changed = body(ScheduleExpression="rate(2 days)")
    await aws.scheduler("PUT", "/schedules/a", changed)
    got = await aws.scheduler("GET", "/schedules/a")
    assert got["ScheduleExpression"] == "rate(2 days)" and "Description" not in got
    await aws.scheduler("DELETE", "/schedules/a")
    for method, sent in (("GET", None), ("PUT", changed), ("DELETE", None)):
        gone = aws.scheduler(method, "/schedules/a", sent)
        assert await refusal(gone) == "ResourceNotFoundException"
    absent = create(aws, "b", GroupName="absent")
    assert await refusal(absent) == "ResourceNotFoundException"


async def test_a_client_token_is_used_once(aws: Aws) -> None:
    first = await create(aws, "a", ClientToken="t1")
    assert await create(aws, "a", ClientToken="t1") == first
    assert await refusal(create(aws, "b", ClientToken="t1")) == "ConflictException"
    assert await refusal(create(aws, "b", ClientToken="a b")) == "ValidationException"
    await aws.scheduler("DELETE", "/schedules/a?clientToken=t2")
    await aws.scheduler("DELETE", "/schedules/a?clientToken=t2")


@pytest.mark.parametrize(
    "changes",
    [
        {"ScheduleExpression": "often"},
        {"ScheduleExpressionTimezone": "Mars/Base"},
        {"Description": "d" * 513},
        {"Description": "\0"},
        {"State": "OFF"},
        {"ActionAfterCompletion": "KEEP"},
        {"KmsKeyArn": "arn:aws:kms:us-east-1:000000000000:key/a"},
        {"StartDate": "soon"},
        {"StartDate": 100, "EndDate": 50},
        {"FlexibleTimeWindow": {"Mode": "FLEXIBLE"}},
        {"FlexibleTimeWindow": {"Mode": "OFF", "MaximumWindowInMinutes": 1}},
        {"FlexibleTimeWindow": {"Mode": "FLEXIBLE", "MaximumWindowInMinutes": 1441}},
        {"Target": target(Arn="arn:aws:lambda:us-east-1:000000000000:function:f")},
        {"Target": target(RoleArn="me")},
        {"Target": target(Input="")},
        {"Target": target(Input="x" * 262145)},
        {"Target": target(EcsParameters={})},
        {"Target": target(SqsParameters={"MessageGroupId": ""})},
        {"Target": target(RetryPolicy={"MaximumEventAgeInSeconds": 59})},
        {"Target": target(RetryPolicy={"MaximumRetryAttempts": "1"})},
        {"Target": target(DeadLetterConfig={})},
        {"Target": target(DeadLetterConfig={"Arn": arn("dead.fifo")})},
        {"Target": target(Arn=UNIVERSAL)},
        {"Target": target(Arn=UNIVERSAL, Input="[]")},
        {"Target": target(Arn=UNIVERSAL, Input='{"QueueUrl": "x", "MessageBody": "b"}')},
        {
            "Target": target(
                Arn=UNIVERSAL,
                Input='{"QueueUrl": "http://h/000000000000/jobs", "MessageBody": "b"}',
                SqsParameters={},
            )
        },
    ],
)
async def test_bad_schedules_are_refused(aws: Aws, changes: dict[str, object]) -> None:
    assert await refusal(create(aws, "a", **changes)) == "ValidationException"


async def test_bad_requests(aws: Aws) -> None:
    assert await refusal(create(aws, "a b".replace(" ", "%20"))) == "ValidationException"
    missing = aws.scheduler("POST", "/schedules/a", {})
    assert await refusal(missing) == "MissingParameter"
    nowhere = aws.scheduler("PUT", "/schedules")
    assert await refusal(nowhere) == "ResourceNotFoundException"
    response = await aws.send("POST", "/schedules/a", b"[1]", {}, "scheduler")
    assert response.headers["x-amzn-errortype"] == "ValidationException"


async def test_schedules_are_listed_in_pages(aws: Aws) -> None:
    await aws.scheduler("POST", "/schedule-groups/g", {})
    for name in ("a1", "a2", "b1"):
        await create(aws, name)
    await create(aws, "a3", GroupName="g", State="ENABLED")
    assert await names(aws) == ["a1", "a2", "b1", "a3"]
    assert await names(aws, "?NamePrefix=a") == ["a1", "a2", "a3"]
    assert await names(aws, "?ScheduleGroup=g") == ["a3"]
    assert await names(aws, "?State=ENABLED") == ["a3"]
    first = await aws.scheduler("GET", "/schedules?MaxResults=3")
    assert len(first["Schedules"]) == 3
    assert await names(aws, f"?MaxResults=3&NextToken={first['NextToken']}") == ["a3"]
    for token in ("junk", "W10=", "WyJhIl0=", "eyJhIjogMX0="):
        bad = aws.scheduler("GET", f"/schedules?NextToken={token}")
        assert await refusal(bad) == "ValidationException", token
    absent = aws.scheduler("GET", "/schedules?ScheduleGroup=absent")
    assert await refusal(absent) == "ResourceNotFoundException"


async def test_groups_and_their_tags(aws: Aws) -> None:
    tags = [{"Key": "a", "Value": "1"}]
    made = await aws.scheduler("POST", "/schedule-groups/g", {"Tags": tags})
    assert made["ScheduleGroupArn"] == GROUP + "g"
    for name in ("g", "default"):
        again = aws.scheduler("POST", f"/schedule-groups/{name}", {})
        assert await refusal(again) == "ConflictException"
    got = await aws.scheduler("GET", "/schedule-groups/g")
    assert got["State"] == "ACTIVE" and got["Arn"] == GROUP + "g"
    path = "/tags/" + (GROUP + "g").replace(":", "%3A").replace("/", "%2F")
    await aws.scheduler("POST", path, {"Tags": [{"Key": "b", "Value": "2"}]})
    await aws.scheduler("DELETE", path + "?TagKeys=a&TagKeys=c")
    assert await aws.scheduler("GET", path) == {"Tags": [{"Key": "b", "Value": "2"}]}
    listed = await aws.scheduler("GET", "/schedule-groups?MaxResults=1")
    assert listed["ScheduleGroups"][0]["Name"] == "default"
    rest = await aws.scheduler("GET", f"/schedule-groups?NextToken={listed['NextToken']}")
    assert [group["Name"] for group in rest["ScheduleGroups"]] == ["g"]
    prefixed = await aws.scheduler("GET", "/schedule-groups?NamePrefix=g")
    assert len(prefixed["ScheduleGroups"]) == 1

    await create(aws, "a", GroupName="g")
    await aws.scheduler("DELETE", "/schedule-groups/g")
    gone = aws.scheduler("GET", "/schedules/a?groupName=g")
    assert await refusal(gone) == "ResourceNotFoundException"
    default = aws.scheduler("DELETE", "/schedule-groups/default")
    assert await refusal(default) == "ValidationException"
    assert await refusal(aws.scheduler("GET", path)) == "ResourceNotFoundException"


async def test_bad_tags(aws: Aws) -> None:
    for tags in ("x", [1], [{"Key": "aws:a", "Value": "1"}], [{"Key": "a", "Value": ""}]):
        made = aws.scheduler("POST", "/schedule-groups/g", {"Tags": tags})
        assert await refusal(made) == "ValidationException", tags
    many = [{"Key": str(n), "Value": "v"} for n in range(50)]
    await aws.scheduler("POST", "/schedule-groups/g", {"Tags": many})
    path = "/tags/" + (GROUP + "g").replace("/", "%2F")
    more = aws.scheduler("POST", path, {"Tags": [{"Key": "x", "Value": "1"}]})
    assert await refusal(more) == "ValidationException"
    other = aws.scheduler("GET", "/tags/arn%3Aaws%3Asqs%3Aus-east-1%3A000000000000%3Ajobs")
    assert await refusal(other) == "ValidationException"


async def test_a_limited_key_has_its_groups_and_queues_only(
    aws: Aws, limited: Aws, nothing: Aws
) -> None:
    await aws.scheduler("POST", "/schedule-groups/app-g", {})
    await aws.scheduler("POST", "/schedule-groups/other", {})
    await create(aws, "theirs", GroupName="other")
    mine = {"Arn": arn("app-jobs"), "RoleArn": ROLE}
    await limited.scheduler("POST", "/schedules/mine", body(GroupName="app-g", Target=mine))
    assert await names(limited) == ["mine"]
    assert await names(nothing) == []
    groups = await limited.scheduler("GET", "/schedule-groups")
    assert [group["Name"] for group in groups["ScheduleGroups"]] == ["app-g"]
    assert await nothing.scheduler("GET", "/schedule-groups") == {"ScheduleGroups": []}

    async def denied(method: str, path: str, sent: object = None) -> None:
        work = limited.scheduler(method, path, sent)
        assert await refusal(work) == "AccessDeniedException", path

    await denied("GET", "/schedules/theirs?groupName=other")
    await denied("GET", "/schedules?ScheduleGroup=other")
    await denied("DELETE", "/schedule-groups/other")
    await denied("GET", "/tags/" + (GROUP + "other").replace("/", "%2F"))
    group = {"GroupName": "app-g"}
    # The queue checks answer with the queue's own code.
    for chosen in (
        {"Arn": arn("other"), "RoleArn": ROLE},
        mine | {"DeadLetterConfig": {"Arn": arn("other")}},
        {
            "Arn": UNIVERSAL,
            "RoleArn": ROLE,
            "Input": json.dumps({"QueueUrl": "http://h/000000000000/other", "MessageBody": "b"}),
        },
    ):
        sent = body(Target=chosen, **group)
        for method, path in (("POST", "/schedules/x"), ("PUT", "/schedules/mine")):
            work = limited.scheduler(method, path, sent)
            assert await refusal(work) == "AccessDenied"
