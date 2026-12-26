"""Oracle Cloud Infrastructure request signatures, version 1.

https://docs.oracle.com/en-us/iaas/Content/API/Concepts/signingrequests.htm
"""

import base64
import hashlib
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path

import httpx
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key


def read_key(path: str, passphrase: str | None = None) -> rsa.RSAPrivateKey:
    try:
        password = passphrase.encode() if passphrase else None
        key = load_pem_private_key(Path(path).read_bytes(), password)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise TypeError
        return key
    except (OSError, ValueError, TypeError, UnsupportedAlgorithm):
        raise ValueError("The OCI private key cannot be read with this passphrase.") from None


def sign(
    method: str,
    url: httpx.URL,
    headers: Mapping[str, str],
    body: bytes,
    *,
    key_id: str,
    private_key: rsa.RSAPrivateKey,
    when: datetime,
    object_upload: bool = False,
) -> dict[str, str]:
    """Return the headers that sign the request. Add them to the request's own headers.

    `key_id` is "<tenancy OCID>/<user OCID>/<key fingerprint>".
    `object_upload` is for Object Storage PutObject and UploadPart, which need no body hash.
    """
    added = {"date": format_datetime(when.astimezone(UTC), usegmt=True)}
    sent = {name.lower(): value for name, value in headers.items()}
    if method in ("PUT", "POST"):
        added["content-length"] = str(len(body))
        if not object_upload:
            added["x-content-sha256"] = base64.b64encode(hashlib.sha256(body).digest()).decode()
            added["content-type"] = sent.get("content-type", "application/json")
    sent |= added
    sent["host"] = url.netloc.decode()
    sent["(request-target)"] = f"{method.lower()} {url.raw_path.decode()}"
    order = ("date", "(request-target)", "host", "content-length", "content-type")
    names = [name for name in (*order, "x-content-sha256") if name in sent]
    # A GET or DELETE has no body headers to sign, even if the caller passed one.
    if method not in ("PUT", "POST"):
        names = names[:3]
    signing_string = "\n".join(f"{name}: {sent[name]}" for name in names)
    signature = private_key.sign(signing_string.encode(), padding.PKCS1v15(), hashes.SHA256())
    added["Authorization"] = (
        f'Signature version="1",keyId="{key_id}",algorithm="rsa-sha256",'
        f'headers="{" ".join(names)}",signature="{base64.b64encode(signature).decode()}"'
    )
    return added
