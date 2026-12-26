from datetime import UTC, datetime

import httpx
import pytest

from app.platforms.aws import presign_s3, sign
from app.platforms.email import Email
from app.platforms.email.ses import connect

# Signing: https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_sigv-create-signed-request.html
# Addresses: https://docs.aws.amazon.com/AmazonS3/latest/developerguide/sigv4-query-string-auth.html
# Fixed expected values: botocore 1.45.8, run once on 2026-12-26. It is not a dependency.
KEY = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
TOKEN = "test-session-token"
BINARY = bytes(range(256))
HOST = "https://x.us-east-1.amazonaws.com"
ESCAPED = HOST + "/a%20b/c?z=1&a=%2F&q"
ODD = HOST + "/a//%C3%BC%20x+(1)?k=2&k=1&k=1&e="
OBJECT = "https://examplebucket.s3.amazonaws.com/dir/a%20b%2B%C3%BC.bin"
PART = OBJECT + "?partNumber=2&uploadId=a%2Fb%3D"
PADDED = {"Content-Type": "  text/plain;   charset=utf-8 "}


def test_signs_the_published_iam_list_users_example() -> None:
    headers = sign(
        "GET",
        httpx.URL("https://iam.amazonaws.com/?Action=ListUsers&Version=2010-05-08"),
        {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
        b"",
        access_key="AKIDEXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        service="iam",
        when=datetime(2015, 8, 30, 12, 36, 0, tzinfo=UTC),
    )
    assert headers == {
        "x-amz-date": "20150830T123600Z",
        "Authorization": (
            "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20150830/us-east-1/iam/aws4_request, "
            "SignedHeaders=content-type;host;x-amz-date, "
            "Signature=5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7"
        ),
    }


@pytest.mark.parametrize(
    ("method", "url", "headers", "body", "service", "token", "signature"),
    [
        (
            "GET",
            ESCAPED,
            {},
            b"",
            "execute-api",
            None,
            "34ec4577dcdda7745d98c62374a4a1500462254d1c8815f1de77bacb7b1754dc",
        ),
        (
            "GET",
            ESCAPED,
            {},
            b"",
            "s3",
            None,
            "89082abfdc7a5795c7405e88b5922dc6e08a4a096cb4f3b7157f2cdf4fcee463",
        ),
        (
            "PUT",
            ODD,
            PADDED,
            BINARY,
            "sqs",
            TOKEN,
            "2b6dbd0519ce0cc0af03ce86b56bb25023c1418f8f5793b288de76a03d749951",
        ),
        (
            "PUT",
            PART,
            {},
            BINARY,
            "s3",
            TOKEN,
            "14c45a593cc90cb22cfbdf96cf41594fc20dcee475db20fd0c1e5e44afc2fb49",
        ),
    ],
)
def test_signs_the_same_as_botocore(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes,
    service: str,
    token: str | None,
    signature: str,
) -> None:
    signed = sign(
        method,
        httpx.URL(url),
        headers,
        body,
        access_key="AKIDEXAMPLE",
        secret_key=KEY,
        region="us-east-1",
        service=service,
        when=WHEN,
        session_token=token,
    )
    assert signed["Authorization"].endswith(f"Signature={signature}")
    assert signed.get("x-amz-security-token") == token
    assert ("x-amz-content-sha256" in signed) == (service == "s3")


def test_presigns_the_published_s3_download_example() -> None:
    address = presign_s3(
        "GET",
        httpx.URL("https://examplebucket.s3.amazonaws.com/test.txt"),
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-east-1",
        when=datetime(2013, 5, 24, tzinfo=UTC),
        expires=86400,
    )
    assert address == (
        "https://examplebucket.s3.amazonaws.com/test.txt?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        "&X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20130524%2Fus-east-1%2Fs3%2Faws4_request"
        "&X-Amz-Date=20130524T000000Z&X-Amz-Expires=86400&X-Amz-SignedHeaders=host"
        "&X-Amz-Signature=aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"
    )


def test_presigns_an_upload_with_a_session_token() -> None:
    address = presign_s3(
        "PUT",
        httpx.URL(OBJECT),
        access_key="AKIDEXAMPLE",
        secret_key=KEY,
        region="us-east-1",
        when=WHEN,
        expires=900,
        session_token=TOKEN,
    )
    assert address.startswith(OBJECT + "?")
    assert dict(httpx.URL(address).params) == {
        "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
        "X-Amz-Credential": "AKIDEXAMPLE/20260102/us-east-1/s3/aws4_request",
        "X-Amz-Date": "20260102T030405Z",
        "X-Amz-Expires": "900",
        "X-Amz-SignedHeaders": "host",
        "X-Amz-Security-Token": TOKEN,
        "X-Amz-Signature": "d0884eeb4014d1059e1f5857df75c4886929d63bcd137c1bdf10e1220bc3b9e8",
    }


@pytest.mark.parametrize("expires", [0, 604801])
def test_refuses_an_address_lifetime_s3_does_not_allow(expires: int) -> None:
    with pytest.raises(ValueError) as caught:
        presign_s3(
            "GET",
            httpx.URL(OBJECT),
            access_key="AKIDEXAMPLE",
            secret_key=KEY,
            region="us-east-1",
            when=WHEN,
            expires=expires,
        )
    assert str(caught.value) == "An S3 address can last from 1 second to 7 days."


async def test_ses_sends_the_session_token_and_logs_no_secret(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret-test-key")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_SESSION_TOKEN", TOKEN)
    caplog.set_level("DEBUG")
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        ses = connect(http)
        await ses.send(Email("a@example.com", "b@example.com", "Subject", "Text"))

    assert sent[0].headers["x-amz-security-token"] == TOKEN
    assert "x-amz-security-token" in sent[0].headers["authorization"]
    for secret in ("secret-test-key", TOKEN):
        assert secret not in caplog.text + repr(ses)


def test_an_address_can_fix_the_size_and_type_of_an_upload() -> None:
    address = presign_s3(
        "PUT",
        httpx.URL(OBJECT),
        headers={"Content-Type": "text/plain", "Content-Length": "11"},
        access_key="AKIDEXAMPLE",
        secret_key=KEY,
        region="us-east-1",
        when=WHEN,
        expires=600,
    )
    query = httpx.URL(address).params
    assert query["X-Amz-SignedHeaders"] == "content-length;content-type;host"
    assert query["X-Amz-Signature"] == (
        "934a4b007ebc2f13f75f27888725b4146c64c33fb646c49be6e7f04ca8dbc6a1"
    )
