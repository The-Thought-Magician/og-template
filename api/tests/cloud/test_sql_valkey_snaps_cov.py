"""The Valkey snapshot helpers when the helper containers fail: a file that cannot be removed is
refused, and a copy that fails removes what it left and names its own failure, not the removal's."""

from typing import cast

import pytest

from app.cloud.call import Refused
from app.cloud.containers.driver import ContainerDriver
from app.cloud.sql import box, valkey_snaps

from .test_sql_valkey_snapshots_http import Answers


def over(driver: Answers) -> box.Box:
    return box.Box(cast(ContainerDriver, driver))


async def test_a_snapshot_file_that_cannot_be_removed_is_refused() -> None:
    with pytest.raises(Refused) as caught:
        await valkey_snaps.remove_file(over(Answers(exit_code=1)), "img", "bk", "snap-1.rdb")
    assert caught.value.code == "InvalidSnapshotState"


async def test_a_copy_that_fails_removes_its_file_and_names_its_own_failure() -> None:
    answers = Answers(exit_code=1)
    with pytest.raises(Refused) as caught:
        await valkey_snaps.copy_out(over(answers), "img", "data", "bk", "snap-1.rdb", 50, 0)
    assert caught.value.code == "InvalidCacheClusterState"
    assert "could not be saved" in str(caught.value)
    # The copy ran, then the removal of what it left; the removal's own refusal is not shown.
    assert len(answers.jobs) == 2
    assert answers.jobs[-1].command[0] == "rm"
