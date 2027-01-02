"""The addresses of the Oracle calls of this part: the Email Data Plane's submitEmail and the
Generative AI chat. Each address is an exact path, so nothing is decoded or guessed.

The other calls of these two services are refused here: a raw MIME email and the older text
calls are named with a sentence, and every other address is not known.
"""

from app.cloud.call import Refused

MAIL = "/20220926"
AI = "/20231130"
SUBMIT = f"{MAIL}/actions/submitEmail"
CHAT = f"{AI}/actions/chat"
SERVED = {SUBMIT: "mail", CHAT: "ai"}
NOT_BUILT = {
    f"{MAIL}/actions/submitRawEmail": (
        "Raw MIME email is not built on this server: send submitEmail with a text body."
    ),
    f"{AI}/actions/generateText": "generateText is not built on this server: use chat.",
    f"{AI}/actions/summarizeText": "summarizeText is not built on this server: use chat.",
    f"{AI}/actions/embedText": "Embeddings are not built on this server: only chat is.",
    f"{AI}/actions/rerankText": "Reranking is not built on this server: only chat is.",
    f"{AI}/actions/applyGuardrails": "Guardrails are not built on this server: only chat is.",
}
PREFIXES = (f"{MAIL}/", f"{AI}/")


def matches(raw_path: str) -> bool:
    """Whether the address belongs to this part. The server asks this before the other clouds."""
    return raw_path.startswith(PREFIXES)


def read(raw_path: str) -> str:
    """The service of a served address: "mail" or "ai". Refused for one that is not built or not
    known, in Oracle's error shape."""
    if raw_path in SERVED:
        return SERVED[raw_path]
    if raw_path in NOT_BUILT:
        raise Refused("NotImplemented", NOT_BUILT[raw_path], 501)
    raise Refused("NotAuthorizedOrNotFound", "This Oracle call is not known.", 404)
