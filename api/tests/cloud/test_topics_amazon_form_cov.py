"""Amazon SNS forms: the requests the form reader refuses, checked through the server's routes,
and the XML answer for the shapes that the operations do not all return. Each test names what
must hold. No call reaches a real cloud.
"""

from app.cloud.topics import amazon_form

from .test_topics_amazon import Sns, sns  # noqa: F401
from .test_topics_amazon_topics_cov import raw_call

MAX_FIELDS = amazon_form.MAX_FIELDS


async def test_a_form_with_more_fields_than_the_limit_is_refused(sns: Sns) -> None:  # noqa: F811
    fields = "&".join(f"extra{number}=1" for number in range(MAX_FIELDS))
    status, root = await raw_call(sns, f"Action=ListTopics&{fields}")
    assert status == 400
    assert root.findtext("Error/Code") == "InvalidParameter"
    assert "too many parameters" in (root.findtext("Error/Message") or "")


async def test_a_map_entry_that_is_not_an_object_is_refused(sns: Sns) -> None:  # noqa: F811
    status, root = await raw_call(sns, "Action=CreateTopic&Name=orders&Attributes.entry.1=x")
    assert status == 400
    assert "needs a key and a value" in (root.findtext("Error/Message") or "")


async def test_a_map_entry_written_as_name_and_value_is_refused_for_a_topic(
    sns: Sns,  # noqa: F811
) -> None:
    body = "Action=CreateTopic&Name=orders&Attributes.entry.1.Name=a&Attributes.entry.1.Value=b"
    status, _ = await raw_call(sns, body)
    assert status == 400


async def test_a_map_that_gives_a_key_twice_is_refused(sns: Sns) -> None:  # noqa: F811
    body = (
        "Action=CreateTopic&Name=orders"
        "&Attributes.entry.1.key=DisplayName&Attributes.entry.1.value=a"
        "&Attributes.entry.2.key=DisplayName&Attributes.entry.2.value=b"
    )
    status, root = await raw_call(sns, body)
    assert status == 400
    assert "has a key twice" in (root.findtext("Error/Message") or "")


def test_a_value_that_is_none_is_left_out_of_an_answer() -> None:
    xml = amazon_form.answer("GetThing", {"Gone": None, "Kept": "x"}, "req-1")
    assert "Gone" not in xml
    assert "<Kept>x</Kept>" in xml
    assert "<RequestId>req-1</RequestId>" in xml


def test_a_nested_map_in_an_answer_is_written_as_its_entries() -> None:
    xml = amazon_form.answer("GetThing", {"Nested": {"inner": "v"}}, "req-2")
    assert "<Nested><inner>v</inner></Nested>" in xml


def test_a_list_of_texts_in_an_answer_is_written_as_members() -> None:
    xml = amazon_form.answer("ListThings", {"Items": ["a", "b"]}, "req-3")
    assert "<Items><member>a</member><member>b</member></Items>" in xml
