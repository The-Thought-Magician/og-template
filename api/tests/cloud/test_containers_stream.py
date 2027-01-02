"""Stream parsing, Docker's errors as sentences, and the settings of the container driver."""

import httpx
import pytest
from pydantic import ValidationError

from app.cloud.containers import ContainerError, ContainerRefused
from app.cloud.containers.client import OFF, DockerClient, failure, require_on
from app.cloud.containers.stream import check_stream, demux, json_lines, stream_error

from .containers_support import framed, off_settings, settings


def test_demux_joins_frames() -> None:
    assert demux(framed(b"abc") + framed(b"de"), 100) == b"abcde"


def test_demux_drops_a_cut_frame_at_the_end() -> None:
    raw = framed(b"abc") + framed(b"defgh")[:-2]
    assert demux(raw, 100) == b"abc"


def test_demux_stops_at_the_limit() -> None:
    assert demux(framed(b"abcdef") + framed(b"ghi"), 4) == b"abcd"


def test_demux_of_nothing_is_nothing() -> None:
    assert demux(b"", 10) == b""
    assert demux(b"\x01\x00", 10) == b""


def test_json_lines_skips_blank_and_non_objects() -> None:
    items = json_lines('{"status": "a"}\n\n[1, 2]\n{"status": "b"}\n')
    assert items == [{"status": "a"}, {"status": "b"}]


def test_a_line_that_is_not_json_stops_the_call() -> None:
    with pytest.raises(ContainerError, match="could not read"):
        json_lines("not json\n")


def test_stream_error_reads_both_shapes() -> None:
    assert stream_error([{"error": "bad"}]) == "bad"
    assert stream_error([{"errorDetail": {"message": "worse"}}]) == "worse"
    assert stream_error([{"errorDetail": "not a dict"}]) is None
    assert stream_error([{"status": "fine"}]) is None


def test_stream_error_is_cut_to_200() -> None:
    assert stream_error([{"error": "x" * 500}]) == "x" * 200


def test_check_stream_raises_with_the_action() -> None:
    check_stream([{"status": "ok"}], "pull the image")
    with pytest.raises(ContainerError, match="Could not pull the image: denied"):
        check_stream([{"error": "denied"}], "pull the image")


def _resp(status: int, **kw: object) -> httpx.Response:
    return httpx.Response(status, **kw)  # type: ignore[arg-type]


def test_a_404_uses_the_callers_sentence() -> None:
    err = failure(_resp(404, json={"message": "gone"}), "look", missing="Nothing here.")
    assert err.message == "Nothing here."


def test_docker_words_become_plain_sentences() -> None:
    cases = {
        "driver failed: port is already allocated": "That port is already in use on this machine.",
        "bind: address already in use": "That port is already in use on this machine.",
        'Conflict. The container name "/x" is already in use by container "y"': (
            "A container with that name already exists."
        ),
        "storage-opt is supported only for xfs": (
            "The disk limit needs an xfs disk with project quotas, "
            "which this machine does not have."
        ),
        "No such image: x": "That image is not on this machine yet: pull it first.",
    }
    for message, plain in cases.items():
        assert failure(_resp(500, json={"message": message}), "act").message == plain


def test_other_docker_messages_are_shown_after_the_action() -> None:
    err = failure(_resp(400, json={"message": "bad value"}), "make the network")
    assert err.message == "Could not make the network: bad value"


def test_a_message_without_text_uses_the_status() -> None:
    assert (
        failure(_resp(500, json={"message": 5}), "act").message
        == "Could not act: the container service answered 500."
    )
    assert (
        failure(_resp(500, text="plain"), "act").message
        == "Could not act: the container service answered 500."
    )
    assert (
        failure(_resp(500, json=["not", "a", "dict"]), "act").message
        == "Could not act: the container service answered 500."
    )


def test_a_message_keeps_only_printable_characters() -> None:
    err = failure(_resp(400, json={"message": "ok\x07 fine"}), "act")
    assert err.message == "Could not act: ok fine"


def test_off_refuses_before_anything_is_sent() -> None:
    with pytest.raises(ContainerRefused) as caught:
        require_on(off_settings())
    assert caught.value.message == OFF


def test_on_lets_the_call_through() -> None:
    require_on(settings())


async def test_a_dead_socket_is_a_plain_sentence() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no socket", request=request)

    client = DockerClient("/unused.sock", transport=httpx.MockTransport(down))
    with pytest.raises(ContainerError, match="did not answer"):
        await client.send("look", "GET", "/info")


async def test_a_timeout_is_its_own_sentence() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client = DockerClient("/unused.sock", transport=httpx.MockTransport(slow))
    with pytest.raises(ContainerError, match="took too long"):
        await client.send("look", "GET", "/info")


async def test_an_unexpected_status_is_refused_through_send() -> None:
    client = DockerClient(
        "/unused.sock",
        transport=httpx.MockTransport(lambda r: httpx.Response(418, json={"message": "tea"})),
    )
    with pytest.raises(ContainerError, match="Could not brew: tea"):
        await client.send("brew", "GET", "/info", expect=(200,))
    await client.aclose()


def test_defaults_are_off_and_safe() -> None:
    s = off_settings()
    assert s.cloud_run_containers is False
    assert s.container_socket == "/var/run/docker.sock"
    assert s.container_files_dir == ""


def test_a_relative_socket_path_is_refused() -> None:
    with pytest.raises(ValidationError, match="absolute"):
        off_settings(container_socket="docker.sock")


def test_a_relative_files_dir_is_refused() -> None:
    with pytest.raises(ValidationError, match="absolute"):
        off_settings(container_files_dir="files")


def test_ports_must_run_low_to_high() -> None:
    with pytest.raises(ValidationError, match="CONTAINER_PORT_MIN"):
        off_settings(container_port_min=25000, container_port_max=21000)


def test_one_container_must_fit_the_totals() -> None:
    with pytest.raises(ValidationError, match="MEMORY"):
        off_settings(container_max_memory_mb=5000, container_total_memory_mb=4000)
    with pytest.raises(ValidationError, match="CPUS"):
        off_settings(container_max_cpus=8, container_total_cpus=4)
    with pytest.raises(ValidationError, match="DISK"):
        off_settings(container_max_disk_mb=30000, container_total_disk_mb=20000)


def test_a_bad_name_prefix_is_refused() -> None:
    with pytest.raises(ValidationError):
        off_settings(container_name_prefix="Bad_Prefix")
