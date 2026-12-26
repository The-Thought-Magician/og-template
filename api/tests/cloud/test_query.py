"""The older protocol, form in and XML out."""

import hashlib

from .conftest import Aws, arn


async def test_a_whole_life_over_the_query_protocol(aws: Aws) -> None:
    status, root = await aws.query(
        {
            "Action": "CreateQueue",
            "Version": "2012-11-05",
            "QueueName": "q",
            "Attribute.1.Name": "VisibilityTimeout",
            "Attribute.1.Value": "30",
            "Tag.1.Key": "a",
            "Tag.1.Value": "1",
        }
    )
    assert status == 200 and root.tag == "CreateQueueResponse"
    url = root.findtext(".//QueueUrl") or ""
    assert root.findtext(".//RequestId")

    async def ask(action: str, **form: str) -> tuple[int, object]:
        return await aws.query({"Action": action, "QueueUrl": url} | form)

    status, root = await aws.query(
        {
            "Action": "SendMessage",
            "QueueUrl": url,
            "MessageBody": "q <&>\r\n",
            "MessageAttribute.1.Name": "Alpha",
            "MessageAttribute.1.Value.DataType": "Number",
            "MessageAttribute.1.Value.StringValue": "42",
        }
    )
    assert root.findtext(".//MD5OfMessageBody") == hashlib.md5(b"q <&>\r\n").hexdigest()
    status, root = await aws.query(
        {
            "Action": "ReceiveMessage",
            "QueueUrl": url,
            "MessageAttributeName.1": "All",
            "MessageSystemAttributeName.1": "All",
        }
    )
    assert root.findtext(".//Message/Body") == "q <&>\r\n"
    assert root.findtext(".//Message/MessageAttribute/Value/StringValue") == "42"
    assert root.findall(".//Message/Attribute/Name")
    handle = root.findtext(".//ReceiptHandle") or ""
    status, root = await aws.query(
        {
            "Action": "ChangeMessageVisibilityBatch",
            "QueueUrl": url,
            "ChangeMessageVisibilityBatchRequestEntry.1.Id": "a",
            "ChangeMessageVisibilityBatchRequestEntry.1.ReceiptHandle": handle,
            "ChangeMessageVisibilityBatchRequestEntry.1.VisibilityTimeout": "30",
        }
    )
    assert root.findtext(".//ChangeMessageVisibilityBatchResultEntry/Id") == "a"
    status, root = await aws.query(
        {
            "Action": "DeleteMessageBatch",
            "QueueUrl": url,
            "DeleteMessageBatchRequestEntry.1.Id": "a",
            "DeleteMessageBatchRequestEntry.1.ReceiptHandle": "junk",
        }
    )
    assert root.findtext(".//BatchResultErrorEntry/SenderFault") == "true"
    status, root = await aws.query(
        {
            "Action": "GetQueueAttributes",
            "QueueUrl": url,
            "AttributeName.1": "QueueArn",
        }
    )
    assert root.findtext(".//Attribute/Value") == arn("q")
    status, root = await aws.query({"Action": "ListQueueTags", "QueueUrl": url})
    assert root.findtext(".//Tag/Key") == "a"
    status, root = await aws.query({"Action": "UntagQueue", "QueueUrl": url, "TagKey.1": "a"})
    assert status == 200
    status, root = await aws.query({"Action": "ListQueues"}, method="GET")
    assert root.findtext(".//QueueUrl") == url
    # Without a QueueUrl, the address posted to names the queue.
    status, root = await aws.query({"Action": "PurgeQueue"}, path="/000000000000/q")
    assert status == 200 and root.tag == "PurgeQueueResponse"


async def test_lists_of_tasks_and_sources(aws: Aws) -> None:
    await aws.queue("dead")
    policy = f'{{"deadLetterTargetArn": "{arn("dead")}", "maxReceiveCount": 1}}'
    await aws.queue("jobs", RedrivePolicy=policy)
    status, root = await aws.query(
        {"Action": "ListDeadLetterSourceQueues", "QueueUrl": "http://test/000000000000/dead"}
    )
    assert status == 200 and (root.findtext(".//QueueUrl") or "").endswith("/jobs")
    await aws.sqs("StartMessageMoveTask", SourceArn=arn("dead"))
    status, root = await aws.query({"Action": "ListMessageMoveTasks", "SourceArn": arn("dead")})
    assert root.findtext(".//ListMessageMoveTasksResultEntry/SourceArn") == arn("dead")


async def test_errors_and_bad_forms(aws: Aws) -> None:
    status, root = await aws.query({"Action": "GetQueueUrl", "QueueName": "absent"})
    assert status == 400 and root.tag == "ErrorResponse"
    assert root.findtext(".//Error/Code") == "AWS.SimpleQueueService.NonExistentQueue"
    assert root.findtext(".//Error/Type") == "Sender"
    for form in (
        {"QueueName": "x"},
        {"Action": "SendMessage", "A": "1", "A.B": "2"},
        {"Action": "SendMessage", "AttributeName.x": "1"},
        {"Action": "SendMessage", "Tag.1.Key": "a"},
    ):
        status, root = await aws.query(form)
        assert status == 400, form
    status, root = await aws.query(
        {"Action": "SendMessageBatch", "QueueUrl": "u", "SendMessageBatchRequestEntry.1": "x"}
    )
    assert status == 400
