import json

from fastapi import FastAPI
from sqlalchemy import update

from app.models import CloudDeletedQueue, CloudQueue

from .conftest import Aws, arn, refusal


def redrive(name: str, count: int = 3) -> str:
    return json.dumps({"deadLetterTargetArn": arn(name), "maxReceiveCount": count})


async def attributes(aws: Aws, url: str, *names: str) -> dict[str, str]:
    asked = list(names) or ["All"]
    found = await aws.sqs("GetQueueAttributes", QueueUrl=url, AttributeNames=asked)
    return found.get("Attributes", {})


async def test_create_is_repeatable_and_refuses_other_attributes(aws: Aws) -> None:
    url = await aws.queue("jobs", VisibilityTimeout="7")
    assert url == "http://test/000000000000/jobs"
    assert await aws.queue("jobs", VisibilityTimeout="7") == url
    assert await aws.queue("jobs") == url
    assert await aws.queue("jobs", DelaySeconds="0") == url
    assert await refusal(aws.queue("jobs", VisibilityTimeout="8")) == "QueueNameExists"
    fifo = await aws.queue("a.fifo", ContentBasedDeduplication="false")
    assert await aws.queue("a.fifo", ContentBasedDeduplication="false") == fifo


async def test_names_and_the_fifo_attribute_are_checked(aws: Aws) -> None:
    for name in ("", "a b", "x" * 81, "a.other"):
        assert await refusal(aws.queue(name)) == "InvalidParameterValue"
    plain = aws.sqs("CreateQueue", QueueName="a.fifo")
    assert await refusal(plain) == "InvalidParameterValue"
    marked = aws.queue("a", FifoQueue="true")
    assert await refusal(marked) == "InvalidParameterValue"
    assert await aws.queue("b", FifoQueue="false")
    assert await refusal(aws.sqs("CreateQueue")) == "MissingParameter"
    assert await refusal(aws.sqs("CreateQueue", QueueName=1)) == "InvalidParameterValue"
    bad_map = aws.sqs("CreateQueue", QueueName="c", Attributes=[])
    assert await refusal(bad_map) == "InvalidParameterValue"
    bad_value = aws.sqs("CreateQueue", QueueName="c", Attributes={"DelaySeconds": 1})
    assert await refusal(bad_value) == "InvalidParameterValue"


async def test_attribute_values_are_checked(aws: Aws) -> None:
    url = await aws.queue("jobs")
    await aws.queue("dead")
    await aws.queue("dead.fifo")

    async def refused(name: str, value: str) -> str:
        change = aws.sqs("SetQueueAttributes", QueueUrl=url, Attributes={name: value})
        return await refusal(change)

    for name, value in (
        ("VisibilityTimeout", "43201"),
        ("DelaySeconds", "x"),
        ("ContentBasedDeduplication", "true"),
        ("RedrivePolicy", "no"),
        ("RedrivePolicy", "[]"),
        ("RedrivePolicy", json.dumps({"deadLetterTargetArn": arn("dead")})),
        ("RedrivePolicy", json.dumps({"maxReceiveCount": 1})),
        ("RedrivePolicy", redrive("jobs")),
        ("RedrivePolicy", redrive("dead", 0)),
        ("RedrivePolicy", redrive("absent")),
        ("RedrivePolicy", redrive("dead.fifo")),
        ("RedriveAllowPolicy", "{}"),
        ("RedriveAllowPolicy", '{"redrivePermission": "byQueue"}'),
    ):
        assert await refused(name, value) == "InvalidAttributeValue", (name, value)
    for name, value in (
        ("Policy", "{}"),
        ("KmsMasterKeyId", "k"),
        ("SqsManagedSseEnabled", "true"),
    ):
        assert await refused(name, value) == "InvalidAttributeName"
    assert await refused("Nonsense", "1") == "InvalidAttributeName"
    unknown = aws.sqs("GetQueueAttributes", QueueUrl=url, AttributeNames=["Nonsense"])
    assert await refusal(unknown) == "InvalidAttributeName"
    not_a_list = aws.sqs("GetQueueAttributes", QueueUrl=url, AttributeNames="All")
    assert await refusal(not_a_list) == "InvalidParameterValue"
    not_texts = aws.sqs("GetQueueAttributes", QueueUrl=url, AttributeNames=[1])
    assert await refusal(not_texts) == "InvalidParameterValue"
    # Empty values clear what there is no support for, and SSE can be said to be off.
    await aws.sqs(
        "SetQueueAttributes",
        QueueUrl=url,
        Attributes={"Policy": "", "SqsManagedSseEnabled": "false", "RedrivePolicy": ""},
    )


async def test_attributes_are_read_and_changed(aws: Aws) -> None:
    url = await aws.queue("jobs")
    await aws.queue("dead")
    found = await attributes(aws, url)
    assert found["QueueArn"] == arn("jobs")
    assert found["VisibilityTimeout"] == "30" and found["MessageRetentionPeriod"] == "345600"
    assert "FifoQueue" not in found
    assert await aws.sqs("GetQueueAttributes", QueueUrl=url) == {}
    await aws.sqs("SetQueueAttributes", QueueUrl=url, Attributes={"RedrivePolicy": redrive("dead")})
    await aws.sqs("SendMessage", QueueUrl=url, MessageBody="now")
    await aws.sqs("SendMessage", QueueUrl=url, MessageBody="later", DelaySeconds=60)
    await aws.receive(url, MaxNumberOfMessages=1)
    await aws.sqs("SendMessage", QueueUrl=url, MessageBody="now")
    names = (
        "ApproximateNumberOfMessages",
        "ApproximateNumberOfMessagesNotVisible",
        "ApproximateNumberOfMessagesDelayed",
    )
    assert list((await attributes(aws, url, *names)).values()) == ["1", "1", "1"]
    assert json.loads((await attributes(aws, url, "RedrivePolicy"))["RedrivePolicy"]) == json.loads(
        redrive("dead")
    )
    fifo = await aws.queue("a.fifo")
    found = await attributes(aws, fifo)
    assert found["FifoQueue"] == "true" and found["DeduplicationScope"] == "queue"
    limit = {"FifoThroughputLimit": "perMessageGroupId"}
    change = aws.sqs("SetQueueAttributes", QueueUrl=fifo, Attributes=limit)
    assert await refusal(change) == "InvalidAttributeValue"
    limit["DeduplicationScope"] = "messageGroup"
    await aws.sqs("SetQueueAttributes", QueueUrl=fifo, Attributes=limit)


async def test_a_dead_letter_queue_may_refuse_sources(aws: Aws) -> None:
    url = await aws.queue("jobs")
    dead = await aws.queue("dead")

    async def allow(policy: dict[str, object]) -> None:
        value = {"RedriveAllowPolicy": json.dumps(policy)}
        await aws.sqs("SetQueueAttributes", QueueUrl=dead, Attributes=value)

    def use() -> object:
        value = {"RedrivePolicy": redrive("dead")}
        return aws.sqs("SetQueueAttributes", QueueUrl=url, Attributes=value)

    await allow({"redrivePermission": "denyAll"})
    assert await refusal(use()) == "InvalidAttributeValue"  # pyright: ignore[reportArgumentType]
    await allow({"redrivePermission": "byQueue", "sourceQueueArns": [arn("other")]})
    assert await refusal(use()) == "InvalidAttributeValue"  # pyright: ignore[reportArgumentType]
    await allow({"redrivePermission": "byQueue", "sourceQueueArns": [arn("jobs")]})
    await use()  # pyright: ignore[reportGeneralTypeIssues]
    await allow({"redrivePermission": "allowAll"})
    await aws.sqs("SetQueueAttributes", QueueUrl=dead, Attributes={"RedriveAllowPolicy": ""})


async def test_urls_must_name_a_queue_of_this_account(aws: Aws) -> None:
    url = await aws.queue("jobs")
    for bad in ("jobs", "http://test/111111111111/jobs", url + "-absent"):
        assert await refusal(aws.receive(bad)) == "QueueDoesNotExist"
    assert (await aws.sqs("GetQueueUrl", QueueName="jobs"))["QueueUrl"] == url
    owner = aws.sqs("GetQueueUrl", QueueName="jobs", QueueOwnerAWSAccountId="1")
    assert await refusal(owner) == "QueueDoesNotExist"
    assert await refusal(aws.sqs("GetQueueUrl", QueueName="absent")) == "QueueDoesNotExist"


async def test_queues_are_listed_in_pages(aws: Aws) -> None:
    urls = [await aws.queue(name) for name in ("a1", "a2", "a3", "b")]
    assert (await aws.sqs("ListQueues"))["QueueUrls"] == urls
    first = await aws.sqs("ListQueues", QueueNamePrefix="a", MaxResults=2)
    assert first == {"QueueUrls": urls[:2], "NextToken": "a2"}
    rest = await aws.sqs("ListQueues", QueueNamePrefix="a", MaxResults=2, NextToken="a2")
    assert rest == {"QueueUrls": urls[2:3]}
    assert await aws.sqs("ListQueues", QueueNamePrefix="zz") == {}
    too_many = aws.sqs("ListQueues", MaxResults=1001)
    assert await refusal(too_many) == "InvalidParameterValue"


async def test_dead_letter_sources_are_listed_in_pages(aws: Aws) -> None:
    dead = await aws.queue("dead")
    sources = [await aws.queue(name, RedrivePolicy=redrive("dead")) for name in ("s1", "s2")]
    await aws.queue("unrelated", RedrivePolicy=redrive("s1"))
    first = await aws.sqs("ListDeadLetterSourceQueues", QueueUrl=dead, MaxResults=1)
    assert first == {"queueUrls": sources[:1], "NextToken": "s1"}
    rest = await aws.sqs("ListDeadLetterSourceQueues", QueueUrl=dead, MaxResults=1, NextToken="s1")
    assert rest == {"queueUrls": sources[1:]}


async def test_a_deleted_name_waits_a_minute(cloud: FastAPI, aws: Aws) -> None:
    url = await aws.queue("jobs")
    await aws.sqs("SendMessage", QueueUrl=url, MessageBody="x")
    await aws.sqs("DeleteQueue", QueueUrl=url)
    assert await refusal(aws.receive(url)) == "QueueDoesNotExist"
    assert await refusal(aws.queue("jobs")) == "QueueDeletedRecently"
    async with cloud.state.sessions.begin() as session:
        await session.execute(update(CloudDeletedQueue).values(deleted_at="2020-01-01Z"))
    await aws.queue("jobs")
    assert await aws.receive(url) == []
    await aws.sqs("DeleteQueue", QueueUrl=url)


async def test_purge_once_a_minute(cloud: FastAPI, aws: Aws) -> None:
    url = await aws.queue("jobs")
    await aws.sqs("SendMessage", QueueUrl=url, MessageBody="x")
    await aws.sqs("PurgeQueue", QueueUrl=url)
    assert await aws.receive(url) == []
    assert await refusal(aws.sqs("PurgeQueue", QueueUrl=url)) == "PurgeQueueInProgress"
    async with cloud.state.sessions.begin() as session:
        await session.execute(update(CloudQueue).values(purged_at="2020-01-01Z"))
    await aws.sqs("PurgeQueue", QueueUrl=url)


async def test_tags(aws: Aws) -> None:
    made = await aws.sqs("CreateQueue", QueueName="jobs", tags={"a": "1"})
    url = made["QueueUrl"]
    await aws.sqs("TagQueue", QueueUrl=url, Tags={"b": "2"})
    assert (await aws.sqs("ListQueueTags", QueueUrl=url))["Tags"] == {"a": "1", "b": "2"}
    await aws.sqs("UntagQueue", QueueUrl=url, TagKeys=["a", "b"])
    assert await aws.sqs("ListQueueTags", QueueUrl=url) == {}
    for tags in ({"": "x"}, {"aws:x": "1"}, {"k": "v" * 257}, {"k": "\0"}):
        assert await refusal(aws.sqs("TagQueue", QueueUrl=url, Tags=tags)) == (
            "InvalidParameterValue"
        )
    many = {str(n): "" for n in range(51)}
    assert await refusal(aws.sqs("TagQueue", QueueUrl=url, Tags=many)) == "InvalidParameterValue"


async def test_permissions_are_not_part_of_this_server(aws: Aws) -> None:
    url = await aws.queue("jobs")
    for action in ("AddPermission", "RemovePermission"):
        assert await refusal(aws.sqs(action, QueueUrl=url, Label="x")) == "UnsupportedOperation"
    assert await refusal(aws.sqs("NoSuchThing")) == "InvalidAction"
