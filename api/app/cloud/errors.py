"""The AWS errors the server answers with."""

# The codes of the older query protocol, from the SQS API model. The JSON protocol sends them in
# x-amzn-query-error, and SDKs show them.
QUERY_CODES = {
    "BatchEntryIdsNotDistinct": "AWS.SimpleQueueService.BatchEntryIdsNotDistinct",
    "BatchRequestTooLong": "AWS.SimpleQueueService.BatchRequestTooLong",
    "EmptyBatchRequest": "AWS.SimpleQueueService.EmptyBatchRequest",
    "InvalidBatchEntryId": "AWS.SimpleQueueService.InvalidBatchEntryId",
    "MessageNotInflight": "AWS.SimpleQueueService.MessageNotInflight",
    "PurgeQueueInProgress": "AWS.SimpleQueueService.PurgeQueueInProgress",
    "QueueDeletedRecently": "AWS.SimpleQueueService.QueueDeletedRecently",
    "QueueDoesNotExist": "AWS.SimpleQueueService.NonExistentQueue",
    "QueueNameExists": "QueueAlreadyExists",
    "TooManyEntriesInBatchRequest": "AWS.SimpleQueueService.TooManyEntriesInBatchRequest",
    "UnsupportedOperation": "AWS.SimpleQueueService.UnsupportedOperation",
}

STATUSES = {
    "AccessDenied": 403,
    "AccessDeniedException": 403,
    "ConflictException": 409,
    "InternalFailure": 500,
    "InvalidClientTokenId": 403,
    "InvalidSignatureException": 403,
    "MethodNotAllowed": 405,
    "MissingAuthenticationToken": 403,
    "OverLimit": 403,
    "PurgeQueueInProgress": 403,
    "ReceiptHandleIsInvalid": 404,
    "RequestEntityTooLarge": 413,
    "ResourceNotFoundException": 404,
    "SignatureDoesNotMatch": 403,
    "UnrecognizedClientException": 403,
}


class CloudError(Exception):
    """`code` is the name in the API reference. `message` is shown to the caller."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message)
        self.code = code
        self.message = message

    @property
    def status(self) -> int:
        return STATUSES.get(self.code, 400)

    @property
    def query_code(self) -> str:
        return QUERY_CODES.get(self.code, self.code)


def invalid(message: str) -> CloudError:
    return CloudError("InvalidParameterValue", message)


def validation(message: str) -> CloudError:
    return CloudError("ValidationException", message)
