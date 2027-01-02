"""Unit tests of Oracle NoSQL's routing, its refusal of the Borneo protocol, and its column types.
They need no database; the table calls run in tests/live/cloud_data_oracle.py.
"""

import pytest

from app.cloud.data import oracle
from app.cloud.data.oracle_parse import type_of
from app.cloud.data.oracle_sql import SqlError, TypeSpec, type_text


def test_oracle_claims_only_its_own_paths() -> None:
    assert oracle.matches("/20190828/tables", "", {})
    assert oracle.matches("/V2/nosql/data", "", {})
    assert not oracle.matches("/20210201/queues", "", {})
    assert not oracle.matches("/v1/projects/p/topics", "", {})


def test_the_borneo_path_is_claimed_by_its_own_protocol() -> None:
    assert oracle.BORNEO_PATH == "/V2/nosql/data"
    assert not oracle.matches("/V2/nosql/other", "", {})


def test_a_scalar_type_reads_back_to_its_own_text() -> None:
    assert type_of("STRING") == TypeSpec("STRING")
    assert type_text(TypeSpec("STRING")) == "STRING"


def test_a_type_with_text_after_it_is_refused_in_a_sentence() -> None:
    with pytest.raises(SqlError, match="more text"):
        type_of("STRING extra")
