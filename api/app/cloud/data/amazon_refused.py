"""What this server refuses, with the reason in a plain sentence.

A call that needs another cloud service, or more than one machine, is refused with DynamoDB's own
error shape (ValidationException, status 400) and one sentence that says what is missing. It is
never accepted and ignored. Each reason has a short name, used by refuse() in the operations.
"""

from typing import NoReturn

from app.cloud.call import Refused

REASONS: dict[str, str] = {
    "s3": "Bulk loads need Amazon S3 buckets, which this server does not have.",
    "kinesis": "A Kinesis streaming destination needs Kinesis Data Streams, which this server "
    "does not have.",
    "replicas": "Global tables and replicas need several AWS Regions, which this server does not "
    "have.",
    "vectors": "Vector indexes and vector search are not built on this server.",
    "warm": "Warm throughput on an index is not built on this server; warm throughput on a "
    "table is kept as a setting, but no capacity is reserved for it.",
    "kms_keys": "Keys in AWS KMS need the Key Management Service, which this server does not "
    "have; use AES256.",
    "metrics": "Contributor Insights needs CloudWatch metrics, which this server does not have.",
    "aws_backup": "Backups in AWS Backup need the AWS Backup service, which this server does not "
    "have.",
    "partiql": "This PartiQL statement is not built on this server; use a query, scan, put, "
    "update or delete.",
    "transfer": "Moving a table to another account needs a second AWS account, which this "
    "server does not have.",
}

# Operations refused whatever they hold, with the reason above.
REFUSED_OPERATIONS: dict[str, str] = {
    "StartBulkPutItems": "s3",
    "EnableKinesisStreamingDestination": "kinesis",
    "DisableKinesisStreamingDestination": "kinesis",
    "UpdateKinesisStreamingDestination": "kinesis",
    "CreateGlobalTable": "replicas",
    "UpdateGlobalTable": "replicas",
    "UpdateGlobalTableSettings": "replicas",
    "UpdateTableReplicaAutoScaling": "replicas",
    "SearchVectors": "vectors",
    "UpdateContributorInsights": "metrics",
}


def refuse(reason: str) -> NoReturn:
    """Raises the refusal for a reason above, in DynamoDB's error shape."""
    raise Refused("ValidationException", REASONS[reason], 400)


def refused_operation(name: str) -> Refused | None:
    reason = REFUSED_OPERATIONS.get(name)
    if reason is None:
        return None
    return Refused("ValidationException", REASONS[reason], 400)
