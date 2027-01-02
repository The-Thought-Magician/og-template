"""Built images carry our label, so a clean-up by label finds them and removes them. The files
folder is a pytest temp folder, never a real one."""

from pathlib import Path

import pytest

from app.cloud.containers import ContainerRefused
from app.cloud.containers.client import OFF

from .containers_support import FakeDocker, driver

OURS = {"app.ourcloud.managed": "1"}


@pytest.fixture
def fake() -> FakeDocker:
    return FakeDocker()


@pytest.fixture
def files(tmp_path: Path) -> Path:
    root = tmp_path / "files"
    root.mkdir()
    ctx = root / "app"
    ctx.mkdir()
    (ctx / "Dockerfile").write_text("FROM alpine:3.20\n")
    (ctx / "app.py").write_text("print('hi')\n")
    return root


async def test_a_built_image_carries_our_label(fake: FakeDocker, files: Path) -> None:
    await driver(fake, container_files_dir=str(files)).image_build(Path("app"), "ourcloud-fn-a:1")
    assert fake.image_labels["ourcloud-fn-a:1"] == OURS


async def test_images_of_lists_only_our_images_with_the_prefix(fake: FakeDocker) -> None:
    fake.images.update({"ourcloud-fn-a:1", "ourcloud-fn-a:2", "ourcloud-fn-b:1", "other:1"})
    for ref in ("ourcloud-fn-a:1", "ourcloud-fn-a:2", "ourcloud-fn-b:1"):
        fake.image_labels[ref] = dict(OURS)
    assert await driver(fake).images_of("ourcloud-fn-a") == ["ourcloud-fn-a:1", "ourcloud-fn-a:2"]


async def test_a_name_of_another_function_on_the_same_image_is_not_listed(fake: FakeDocker) -> None:
    fake.images.add("ourcloud-fn-a:1")
    fake.image_labels["ourcloud-fn-a:1"] = dict(OURS)
    fake.same_image["ourcloud-fn-a:1"] = {"ourcloud-fn-b:1"}
    assert await driver(fake).images_of("ourcloud-fn-a") == ["ourcloud-fn-a:1"]


async def test_an_image_without_our_label_is_not_listed(fake: FakeDocker) -> None:
    fake.images.add("ourcloud-fn-a:1")
    assert await driver(fake).images_of("ourcloud-fn-a") == []


async def test_image_remove_removes_one_and_a_gone_one_is_fine(fake: FakeDocker) -> None:
    fake.images.add("ourcloud-fn-a:1")
    fake.image_labels["ourcloud-fn-a:1"] = dict(OURS)
    d = driver(fake)
    await d.image_remove("ourcloud-fn-a:1")
    assert "ourcloud-fn-a:1" not in fake.images
    await d.image_remove("ourcloud-fn-a:1")


async def test_listing_and_removing_are_off_without_sending(fake: FakeDocker) -> None:
    d = driver(fake, cloud_run_containers=False)
    for call in (d.images_of("x"), d.image_remove("x")):
        with pytest.raises(ContainerRefused, match=OFF.split(":")[0]):
            await call
    assert fake.calls == []
