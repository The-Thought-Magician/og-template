"""The address and body reader of the Google SQL calls (google_path.py): a body field that the
resource does not have is refused by its name, and a body that is not an object is refused."""

import pytest

from app.cloud.call import Refused
from app.cloud.sql import google_path as paths


def test_a_field_the_resource_does_not_have_is_refused_by_its_name() -> None:
    paths.only_keys({"known": 1}, frozenset({"known"}), "field")
    with pytest.raises(Refused) as raised:
        paths.only_keys({"known": 1, "extra": 2}, frozenset({"known"}), "field")
    assert raised.value.code == "INVALID_ARGUMENT"
    assert raised.value.status == 400
    assert raised.value.message == "Unknown field 'extra'."
