"""The name checks shared by Firestore and Bigtable, on their own: an update mask in each of its
forms, a document path that is too long or not a document path, and an instance or table name
that is not one. Some of these names come from a client's body as well as from the address, so
each refusal is checked here directly."""

import pytest

from app.cloud.call import Refused
from app.cloud.data import google_names as n

from .data_google_support import DB


def test_an_update_mask_is_read_in_each_form_it_comes_in() -> None:
    assert n.mask_paths(None) == []
    assert n.mask_paths("") == []
    assert n.mask_paths("a,,b") == ["a", "b"]
    assert n.mask_paths({"paths": ["c"]}) == ["c"]
    assert n.mask_paths({"fieldPaths": ["d"]}) == ["d"]
    assert n.mask_paths(["e", "f"]) == ["e", "f"]


def test_an_update_mask_of_any_other_shape_is_refused() -> None:
    with pytest.raises(Refused) as caught:
        n.mask_paths(7)
    assert caught.value.code == "INVALID_ARGUMENT"


def test_a_document_path_over_2000_bytes_is_refused() -> None:
    long_name = f"{DB}/documents/users/" + "x" * 2000
    with pytest.raises(Refused) as caught:
        n.document_parts(long_name)
    assert caught.value.code == "INVALID_ARGUMENT"


def test_a_document_path_must_go_through_documents() -> None:
    with pytest.raises(Refused) as caught:
        n.document_parts(f"{DB}/collections/users/u1")
    assert caught.value.code == "INVALID_ARGUMENT"


def test_a_document_path_must_have_no_empty_segment() -> None:
    with pytest.raises(Refused) as caught:
        n.document_parts(f"{DB}/documents/users//u1")
    assert caught.value.code == "INVALID_ARGUMENT"


def test_a_document_path_splits_into_its_database_and_segments() -> None:
    assert n.document_parts(f"{DB}/documents/users/u1") == (DB, ["users", "u1"])


def test_an_instance_name_is_projects_and_instances() -> None:
    assert n.instance_parts("projects/p/instances/i1") == ("p", "i1")
    with pytest.raises(Refused) as caught:
        n.instance_parts("projects/p/clusters/i1")
    assert caught.value.code == "INVALID_ARGUMENT"


def test_a_table_name_is_projects_instances_and_tables() -> None:
    assert n.table_parts("projects/p/instances/i1/tables/t1") == ("p", "i1", "t1")
    with pytest.raises(Refused) as caught:
        n.table_parts("projects/p/instances/i1")
    assert caught.value.code == "INVALID_ARGUMENT"
