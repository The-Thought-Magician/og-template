import base64
import hashlib
import re
import traceback
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.platforms.oracle import read_key, sign

# https://docs.oracle.com/en-us/iaas/Content/API/Concepts/signingrequests.htm
# Fixed expected values: oci 2.195.1, run once on 2026-12-26. It is not a dependency.
# The key was made for these tests only and opens nothing.
KEY_FILE = Path(__file__).parent / "test_only_rsa_key.pem"
KEY_ID = "ocid1.tenancy.oc1..test/ocid1.user.oc1..test/aa:bb"
WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
URL = (
    "https://iaas.us-phoenix-1.oraclecloud.com/20160918/a%20b%2F%C3%BC"
    "?q=Pjwf%3A%20PHX-AD-1&e=&k=2&k=1"
)
BINARY = bytes(range(256))
BASIC = "date (request-target) host"
FULL = f"{BASIC} content-length content-type x-content-sha256"


@pytest.mark.parametrize(
    ("method", "body", "upload", "names", "signature"),
    [
        (
            "GET",
            b"",
            False,
            BASIC,
            "EfThUMo82KDHtOn2VRC8vNH0NBQlSa3ftiHEu28OG4Y2KG+NdGrcKkq0NQevIX/qdFBrnnugSE3spZf3AsLhqm"
            "K+zbG6y5jSPWQ0IX7YbzAzMzfpTJO7An8ylka2AgV5BbujQjxYZC/NnUKReunaxeHai5V9Xu/1GaMNxpURRzIm"
            "eIAPYeIbbbDFmWZy5jgVHBD9HePvbCQTypVjs94o6QeJb0Iy5bRhTkRQJmvPO99W6C2fscxtA2ZdPrqZtQF3t+"
            "v2v2DzHeqltWG56guBj/udPXVHW/2tolNYwsG7uQ4q/N/L//SbWuz7P2m/CKsOIHlKJqK2O77mJkVqH2uI0Q==",
        ),
        (
            "DELETE",
            b"",
            False,
            BASIC,
            "lODaCOrh5T3OO9pNGKZ4266zPo3++FpVtkzhXfKHyUKrcRU6bS0LIiapw3F+6iu8FQajMpDnm1moSXTX1U5C2C"
            "ie4FWLbA8arrIOcUbUD4RMHlTFhVtWjfxWGLKUV4cacL/F8NazBYTPviDYiwttNsQzOGckM9rHdDJ1/WX0Rf5O"
            "xc4H3w8XobrxWfc7klzJrqQ4eghC4Tn6bdOubCXx9+Ix6cbTEvf1cusI44vR+Lg0DZBujNTxHJZuLWMY7ULIoL"
            "Qxp9nA1aMFuQtp8wsy2VSF3HwOjrzY6h9gn7yewF8YjDkstxS79GuTeYPqogYVYHNW4wYd86FivrR5Mak2aw==",
        ),
        (
            "POST",
            b'{"a": 1}',
            False,
            FULL,
            "RJ3cXgp1k9VOdj2LWlcrV6FH32IB+qJxjWMUaAfCquvsFTLA/UYlnBjl4Suk8ogD8oYp9jg0YiFu7XW/8Gte6i"
            "OxRpi+XzyW5Qbe05kPrnfVrTGaoXx32NQKjwi2824yjK63SL6CMv7fWsPHNdRoWFj8vdTvbioLRPu9EhulzXTQ"
            "iTnFnPW+wVBagpkJg1jxdT3UnuFj9s27lUpyBzLMpXGa1PmDpmCq1d+Rb5MZ+FUtoFmQ5NSAbAWU1vBeorUSfb"
            "FRiq0sj1QEI4mmblwxZ9TebdvaEPPsthADoeLxuIn2YfvBocQLELXsrsp5U4ar/7onKeZE8ADSj6x2jUhnaA==",
        ),
        (
            "PUT",
            b"",
            False,
            FULL,
            "jK20L4QAiupagNiJm6pDwbKMkQgsqLbZHb2GeJNMpbapwEcgmZQ5VlT3JlzZWgx4kCt1eK2q1CC6UqgNDJX1H/"
            "uKogpmNrkz8YV8GKj0mytcvk8rNPnseTKgYP3/YFhz9lpYsnRnaD9DU+2QFR7vrgZCS5ishqBwoYlOaak4qLQ5"
            "OhdRse3E7D6GulRI+CVH7vp9Z/0W5R/juxMW0Tn23zcU9SFbmEtOI0mWpa7JpgVTPhKJ95y/lhNQKwaccBE2md"
            "KZQ9rtqcn7/zeMrgzoTHPKoyJ0oQ8tWMAlK0H7Ou5V5P/9lCC9X7k8VLeXUTQdmdzsYQ3Tf7QYyorB34hcmA==",
        ),
        (
            "PUT",
            BINARY,
            True,
            f"{BASIC} content-length content-type",
            "jle8xTeSBmo07vUSZ+Op7mGN/AYP4Se6UOxq7YqlXp9zEW1BTqMXb/mNSmdqZNnagWrwZsIR67kvG8wBN4ciLs"
            "GpLDbBG9GXGRo3yAOPhIkjXJJHfxmBezcpyECPSNcarUjU3lZb2Yoa3EFD1kitKGdd7+ts4KSWOZ5wouyck8/Y"
            "s5CAhMZVw12KCIZvZwNYF7XZGBMp2vpGwcz+NYjwk7CwdoqmuGG3cE2mTnaBCrq2CnrUq8+K6SBKnYhHX0iJtw"
            "ZGrt5gydeG0yDDr2pEkWrSumEy621PlfqjK9S9mj5o0M2sswhl55e2xEJmiQNYpIO/C5xqxIsFccYVz3tNrA==",
        ),
    ],
)
def test_signs_the_same_as_the_oci_library(
    method: str, body: bytes, upload: bool, names: str, signature: str
) -> None:
    headers = {"Content-Type": "application/octet-stream"}
    added = sign(
        method,
        httpx.URL(URL),
        headers,
        body,
        key_id=KEY_ID,
        private_key=read_key(str(KEY_FILE)),
        when=WHEN,
        object_upload=upload,
    )
    assert added["date"] == "Fri, 02 Jan 2026 03:04:05 GMT"
    assert added["Authorization"] == (
        f'Signature version="1",keyId="{KEY_ID}",algorithm="rsa-sha256",'
        f'headers="{names}",signature="{signature}"'
    )
    if method in ("GET", "DELETE"):
        assert set(added) == {"date", "Authorization"}
    else:
        assert added["content-length"] == str(len(body))
        assert ("x-content-sha256" in added) != upload


def test_a_post_without_a_type_is_sent_as_json_with_its_hash() -> None:
    added = sign(
        "POST",
        httpx.URL(URL),
        {},
        b"",
        key_id=KEY_ID,
        private_key=read_key(str(KEY_FILE)),
        when=WHEN,
    )
    assert added["content-type"] == "application/json"
    assert added["content-length"] == "0"
    assert added["x-content-sha256"] == base64.b64encode(hashlib.sha256(b"").digest()).decode()
    assert re.search(f'headers="{re.escape(FULL)}"', added["Authorization"])


def test_reads_a_key_that_has_a_passphrase(tmp_path: Path) -> None:
    key = read_key(str(KEY_FILE))
    locked = tmp_path / "key.pem"
    locked.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(b"secret-phrase"),
        )
    )
    assert read_key(str(locked), "secret-phrase").private_numbers() == key.private_numbers()
    for passphrase in (None, "secret-wrong"):
        with pytest.raises(ValueError) as caught:
            read_key(str(locked), passphrase)
        shown = "".join(traceback.format_exception(caught.value))
        assert "secret" not in shown
        assert "PRIVATE KEY" not in shown


def test_refuses_a_key_that_is_not_rsa(tmp_path: Path) -> None:
    path = tmp_path / "key.pem"
    path.write_bytes(
        ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    with pytest.raises(ValueError, match="private key cannot be read"):
        read_key(str(path))
