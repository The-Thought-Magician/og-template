"""What this server refuses in the Amazon mail and AI calls, each with one plain sentence.

Nothing refused is accepted and ignored: a field or an action that cannot work here is refused
with the cloud's own error name.
"""

from app.cloud.call import Refused

# Email. The app's mail sender takes one recipient and one plain text body.
COPIES = "Copies (Cc and Bcc) are not sent here: the app's mail sender takes one recipient."
MANY = "Only one To address is sent here: send to each recipient in its own call."
HTML = "HTML bodies are not sent here: the app's mail sender sends plain text only."
RAW = "Raw MIME messages are not sent here: send a subject and a text body."
TEMPLATE = "Templates are not kept here: send the subject and text in one message."
REPLY_TO = "Reply-To addresses are not sent here."
RETURN_PATH = "Return paths (bounce addresses) are not set here."
FEEDBACK = "Feedback forwarding addresses are not served here."
ARN = "Identity ARNs are not served here: the sender is checked against the key's --mail prefix."
CONFIG = (
    "Configuration sets, tags, tenants and endpoints are not served here: this server has none."
)
LISTS = "Contact lists and list management are not served here."
CHARSET = "Only UTF-8 text is sent here."
SES_V2_ROUTE = (
    "Only SendEmail and GetAccount of SES v2 are served here; other calls need Amazon SES."
)
SES_V1_ACTION = (
    "This SES call is not served here: this server sends mail and reports the quota only."
)
BULK = (
    "Bulk sends use stored templates, which this server does not "
    "keep: send each email with SendEmail."
)

# Bedrock. The app's AI takes text only, with no sampling settings and no tools.
TEXT_ONLY = "Only text is sent here: images, documents, audio, video and tool blocks are not."
SAMPLING = (
    "Temperature, top P, top K and stop sequences are not set "
    "here: the app's AI does not take them."
)
TOOLS = "Tools are not sent here: the app's AI takes text only."
COUNT = "Token counting is not served here: read the usage a reply reports instead."
GUARDRAIL = "Guardrails are not run here: this server has none."
ASYNC = "Asynchronous invocations are not served here: they need storage this server has not."
BIDI = (
    "Bidirectional streams are not served here: use "
    "ConverseStream or InvokeModelWithResponseStream."
)
MAX_OUTPUT = "maxTokens is over the most this server answers with, {}."
BEDROCK_ROUTE = (
    "This Bedrock call is not served here: this server answers Converse and InvokeModel."
)

# Body fields of SES v2 SendEmail that this server does not serve, with the sentence for each.
SES_V2_FIELDS: dict[str, str] = {
    "ReplyToAddresses": REPLY_TO,
    "FeedbackForwardingEmailAddress": FEEDBACK,
    "FeedbackForwardingEmailAddressIdentityArn": FEEDBACK,
    "FromEmailAddressIdentityArn": ARN,
    "ConfigurationSetName": CONFIG,
    "EmailTags": CONFIG,
    "TenantName": CONFIG,
    "EndpointId": CONFIG,
    "ConfigurationOverrides": CONFIG,
    "ListManagementOptions": LISTS,
}

# Parameters of SES v1 SendEmail that this server does not serve.
SES_V1_FIELDS: dict[str, str] = {
    "ReplyToAddresses": REPLY_TO,
    "ReturnPath": RETURN_PATH,
    "ReturnPathArn": ARN,
    "SourceArn": ARN,
    "Tags": CONFIG,
    "ConfigurationSetName": CONFIG,
}

# SES v1 actions that are real but not served here, each with its sentence.
SES_V1_ACTIONS: dict[str, str] = {
    "SendRawEmail": RAW,
    "SendTemplatedEmail": TEMPLATE,
    "SendBulkTemplatedEmail": TEMPLATE,
    "SendBounce": CONFIG,
    "SendCustomVerificationEmail": CONFIG,
    "TestRenderTemplate": TEMPLATE,
}


def ses_v2_route() -> Refused:
    return Refused("BadRequestException", SES_V2_ROUTE, 400)


def ses_v1_unknown() -> Refused:
    return Refused("InvalidAction", SES_V1_ACTION, 400)


def ses_v1_action(action: str) -> Refused | None:
    """The refusal for an SES v1 action this server does not serve, else None."""
    sentence = SES_V1_ACTIONS.get(action)
    return None if sentence is None else Refused("InvalidAction", sentence, 400)


def bedrock_route(path: str) -> Refused:
    """The refusal for a Bedrock call this server does not serve, named by its path."""
    if "/count-tokens" in path:
        return Refused("ValidationException", COUNT, 400)
    if path.startswith("/guardrail") or path.startswith("/guardrail-checks"):
        return Refused("ValidationException", GUARDRAIL, 400)
    if path.startswith("/async-invoke"):
        return Refused("ValidationException", ASYNC, 400)
    if "/invoke-with-bidirectional-stream" in path:
        return Refused("ValidationException", BIDI, 400)
    return Refused("ValidationException", BEDROCK_ROUTE, 400)
