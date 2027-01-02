"""What this server refuses in SNS, and why, in one plain sentence each. Nothing refused is
accepted and ignored."""

from app.cloud.call import Refused

SMS = "SMS is not served here: this server has no SMS carrier or provider."
MOBILE = "Mobile push is not served here: this server has no APNs, FCM or ADM account."
POLICY = "Access policies are not served here: limit a key with its --queues prefix instead."
DATA = "Data protection policies are closed to new customers, so they are not served here."
KEY = "Customer keys (KmsMasterKeyId) are not served here: messages use the server's keys."
FUNCTIONS = "Lambda and Firehose are not served here: this server runs no functions."
ARCHIVE = "Message archives and replay are not served here."
LOGS = "Delivery status feedback writes CloudWatch Logs, which this server does not have."
XRAY = "X-Ray tracing is not served here: use PassThrough."
THROTTLE = "Throttling (maxReceivesPerSecond) is not served here."
IP = "IP address matching is not served here."

# Operations the server does not serve, by the sentence that says why.
OPERATIONS: dict[str, str] = {
    **dict.fromkeys(
        (
            "CheckIfPhoneNumberIsOptedOut",
            "CreateSMSSandboxPhoneNumber",
            "DeleteSMSSandboxPhoneNumber",
            "GetSMSAttributes",
            "GetSMSSandboxAccountStatus",
            "ListOriginationNumbers",
            "ListPhoneNumbersOptedOut",
            "ListSMSSandboxPhoneNumbers",
            "OptInPhoneNumber",
            "SetSMSAttributes",
            "VerifySMSSandboxPhoneNumber",
        ),
        SMS,
    ),
    **dict.fromkeys(
        (
            "CreatePlatformApplication",
            "CreatePlatformEndpoint",
            "DeleteEndpoint",
            "DeletePlatformApplication",
            "GetEndpointAttributes",
            "GetPlatformApplicationAttributes",
            "ListEndpointsByPlatformApplication",
            "ListPlatformApplications",
            "SetEndpointAttributes",
            "SetPlatformApplicationAttributes",
        ),
        MOBILE,
    ),
    **dict.fromkeys(("GetDataProtectionPolicy", "PutDataProtectionPolicy"), DATA),
    **dict.fromkeys(("AddPermission", "RemovePermission"), POLICY),
}

# Protocols of Subscribe that are not served.
PROTOCOLS: dict[str, str] = {
    "sms": SMS,
    "application": MOBILE,
    "lambda": FUNCTIONS,
    "firehose": FUNCTIONS,
}

_FEEDBACK = {
    f"{sender}{result}Feedback{part}": LOGS
    for sender in ("HTTP", "Firehose", "Lambda", "Application", "SQS")
    for result in ("Success", "Failure")
    for part in ("RoleArn", "SampleRate")
}

# Topic attributes that are refused.
TOPIC: dict[str, str] = {
    "Policy": POLICY,
    "KmsMasterKeyId": KEY,
    "DataProtectionPolicy": DATA,
    "ArchivePolicy": ARCHIVE,
    **_FEEDBACK,
}

# Subscription attributes that are refused.
SUBSCRIPTION: dict[str, str] = {
    "SubscriptionRoleArn": FUNCTIONS,
    "ReplayPolicy": ARCHIVE,
}


def refusal(action: str) -> Refused | None:
    """The refusal of an operation that is not served, or None for one that is."""
    sentence = OPERATIONS.get(action)
    return None if sentence is None else Refused("InvalidAction", sentence, 400)
