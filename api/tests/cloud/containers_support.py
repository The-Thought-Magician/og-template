"""A fake Docker socket for the container tests: containers, networks, volumes and images, all in
memory."""

from __future__ import annotations

import io
import json
import re
import tarfile
from typing import Any

import httpx

from app.cloud.containers import ContainerDriver, ContainerSettings
from app.cloud.containers.client import DockerClient


def framed(text: bytes) -> bytes:
    """One stdout frame, as Docker sends it for logs and exec output."""
    return b"\x01\x00\x00\x00" + len(text).to_bytes(4, "big") + text


def settings(**kw: Any) -> ContainerSettings:
    """Settings that ignore any .env file, and are on unless a test says otherwise."""
    base: dict[str, Any] = {"cloud_run_containers": True}
    base.update(kw)
    return ContainerSettings(**{"_env_file": None, **base})


def off_settings(**kw: Any) -> ContainerSettings:
    """Settings from the given values and the defaults, with no .env file read.

    The keyword is passed in a dict, because the type checker does not know pydantic-settings'
    `_env_file` argument.
    """
    return ContainerSettings(**{"_env_file": None, **kw})


def driver(fake: FakeDocker, **kw: Any) -> ContainerDriver:
    return ContainerDriver(settings(**kw), DockerClient("/unused.sock", transport=fake.transport()))


class FakeDocker:
    def __init__(self) -> None:
        self.containers: dict[str, dict[str, Any]] = {}
        self.networks: dict[str, dict[str, str]] = {}
        self.volumes: dict[str, dict[str, str]] = {}
        self.images: set[str] = {"alpine:3.20"}
        self.execs: dict[str, str] = {}
        # Every request as (method, path), so a test can show that nothing was sent.
        self.calls: list[tuple[str, str]] = []
        # Key is a part of "METHOD /path"; the next matching request gets this answer once.
        self.fail: dict[str, tuple[int, str]] = {}
        self.sent: dict[str, bytes] = {}
        self.exec_output = framed(b"hello\n")
        self.exit_code: int | None = 0
        self.exec_timeout = False
        # Wait: the exit code, or a hang that the client's time limit ends.
        self.wait_code: int = 0
        self.wait_hang = False
        # Archive: what a copy out returns (None means the path is not there), and what a copy in
        # sent.
        self.archive_out: bytes | None = None
        self.load_error: str | None = None
        self.build_error: str | None = None
        self.image_labels: dict[str, dict[str, str]] = {}
        self.same_image: dict[str, set[str]] = {}
        self._n = 0

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def add_container(self, name: str, labels: dict[str, str], running: bool = False) -> str:
        """A container made outside this app, for the tests that check it is left alone."""
        cid = self._new_id()
        self.containers[cid] = {
            "name": name,
            "labels": labels,
            "running": running,
            "image": "alpine:3.20",
        }
        return cid

    def _new_id(self) -> str:
        self._n += 1
        return f"{self._n:064x}"

    def _msg(self, status: int, message: str) -> httpx.Response:
        return httpx.Response(status, json={"message": message})

    def _find(self, ref: str) -> tuple[str, dict[str, Any]] | None:
        if ref in self.containers:
            return ref, self.containers[ref]
        for cid, c in self.containers.items():
            if c["name"] == ref:
                return cid, c
        return None

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        route = f"{request.method} {path}"
        self.calls.append((request.method, path))
        for key, (status, message) in list(self.fail.items()):
            if key in route:
                del self.fail[key]
                return self._msg(status, message)
        if request.method == "POST" and path == "/containers/create":
            return self._create(request)
        if request.method == "GET" and path == "/containers/json":
            return self._list(request)
        if request.method == "GET" and path == "/images/json":
            return self._image_list(request)
        if request.method == "DELETE" and path.startswith("/images/"):
            return self._image_remove(path[len("/images/") :])
        if path in SPECIAL_PATHS:
            return self._special(request, path)
        m = re.fullmatch(r"/(containers|exec|networks|volumes|images)/([^/]+)(?:/(\w+))?", path)
        if m is None:
            return self._msg(404, "page not found")
        return self._item(request, m.group(1), m.group(2), m.group(3) or "")

    def _list(self, request: httpx.Request) -> httpx.Response:
        wanted = json.loads(request.url.params.get("filters", "{}")).get("label", [])
        out = []
        for cid, c in self.containers.items():
            if not all(_has_label(c["labels"], w) for w in wanted):
                continue
            state = "running" if c["running"] else "created"
            out.append(
                {"Id": cid, "Names": [f"/{c['name']}"], "State": state, "Labels": c["labels"]}
            )
        return httpx.Response(200, json=out)

    def _create(self, request: httpx.Request) -> httpx.Response:
        name = request.url.params.get("name", "")
        body = json.loads(request.content)
        self.sent["create"] = request.content
        if any(c["name"] == name for c in self.containers.values()):
            return self._msg(
                409, f'Conflict. The container name "/{name}" is already in use by container "x".'
            )
        if body["Image"] not in self.images:
            return self._msg(404, f"No such image: {body['Image']}")
        cid = self._new_id()
        labels = body.get("Labels") or {}
        self.containers[cid] = {
            "name": name,
            "labels": labels,
            "running": False,
            "image": body["Image"],
            "user": body.get("User", ""),
            "mounts": [m["Source"] for m in (body.get("HostConfig") or {}).get("Mounts") or []],
            "network": (body.get("HostConfig") or {}).get("NetworkMode", ""),
            # A container with a health check starts as "starting", as Docker does.
            "health": "starting" if body.get("Healthcheck") else None,
        }
        return httpx.Response(201, json={"Id": cid, "Warnings": []})

    def _item(self, request: httpx.Request, kind: str, ref: str, action: str) -> httpx.Response:
        if kind == "containers":
            return self._container(request, ref, action)
        if kind == "exec":
            return self._exec(request, ref, action)
        if kind == "networks":
            return self._network(request, ref)
        if kind == "volumes":
            return self._volume(request, ref)
        return self._msg(404, "page not found")

    def _container(self, request: httpx.Request, ref: str, action: str) -> httpx.Response:
        found = self._find(ref)
        if found is None:
            return self._msg(404, f"No such container: {ref}")
        cid, c = found
        if action in ("", "json"):
            if request.method == "DELETE":
                del self.containers[cid]
                return httpx.Response(204)
            return httpx.Response(200, json=self._inspect(cid, c))
        if action == "start":
            c["running"] = True
            return httpx.Response(204)
        if action == "stop":
            c["running"] = False
            return httpx.Response(204)
        if action == "logs":
            return httpx.Response(200, content=framed(b"log line\n"))
        if action == "wait":
            if self.wait_hang:
                raise httpx.ReadTimeout("too slow", request=request)
            c["running"] = False
            return httpx.Response(200, json={"StatusCode": self.wait_code, "Error": None})
        if action == "archive":
            return self._archive(request, c)
        if action == "exec":
            eid = self._new_id()
            self.sent["exec"] = request.content
            self.execs[eid] = cid
            return httpx.Response(201, json={"Id": eid})
        return self._msg(404, "page not found")

    def _inspect(self, cid: str, c: dict[str, Any]) -> dict[str, Any]:
        status = "running" if c["running"] else "created"
        state: dict[str, Any] = {"Status": status, "Running": c["running"]}
        if c.get("health"):
            state["Health"] = {"Status": c["health"]}
        return {
            "Id": cid,
            "Name": f"/{c['name']}",
            "State": state,
            "Config": {"Labels": c["labels"], "Image": c["image"], "User": c.get("user", "")},
        }

    def _archive(self, request: httpx.Request, c: dict[str, Any]) -> httpx.Response:
        """A copy in (PUT) is kept for the test to read; a copy out (GET) returns the tar the test
        set."""
        path = request.url.params.get("path", "")
        if request.method == "PUT":
            self.sent["archive_put"] = request.content
            self.sent["archive_put_path"] = path.encode()
            self.sent["archive_put_mounts"] = ",".join(c.get("mounts", [])).encode()
            return httpx.Response(200)
        self.sent["archive_get_path"] = path.encode()
        if self.archive_out is None:
            return self._msg(404, "Could not find the file")
        return httpx.Response(200, content=self.archive_out)

    def _exec(self, request: httpx.Request, eid: str, action: str) -> httpx.Response:
        if action == "start":
            if self.exec_timeout:
                raise httpx.ReadTimeout("too slow", request=request)
            return httpx.Response(200, content=self.exec_output)
        if action == "json":
            return httpx.Response(200, json={"ExitCode": self.exit_code})
        return self._msg(404, "page not found")

    def _network(self, request: httpx.Request, name: str) -> httpx.Response:
        if request.method == "DELETE":
            if name not in self.networks:
                return self._msg(404, "network not found")
            if any(c.get("network") == name for c in self.containers.values()):
                return self._msg(
                    403, f"error while removing network: network {name} has active endpoints"
                )
            del self.networks[name]
            return httpx.Response(204)
        if name not in self.networks:
            return self._msg(404, "network not found")
        return httpx.Response(200, json={"Name": name, "Labels": self.networks[name]})

    def _volume(self, request: httpx.Request, name: str) -> httpx.Response:
        if request.method == "DELETE":
            if name not in self.volumes:
                return self._msg(404, "no such volume")
            del self.volumes[name]
            return httpx.Response(204)
        if name not in self.volumes:
            return self._msg(404, "no such volume")
        return httpx.Response(200, json={"Name": name, "Labels": self.volumes[name]})

    def _special(self, request: httpx.Request, path: str) -> httpx.Response:
        if path == "/networks/create":
            body = json.loads(request.content)
            if body["Name"] in self.networks:
                return self._msg(409, f"network with name {body['Name']} already exists")
            self.networks[body["Name"]] = body.get("Labels") or {}
            return httpx.Response(201, json={"Id": body["Name"]})
        if path == "/volumes/create":
            body = json.loads(request.content)
            self.volumes[body["Name"]] = body.get("Labels") or {}
            return httpx.Response(201, json={"Name": body["Name"]})
        if path == "/volumes":
            return self._volume_list(request)
        if path == "/images/create":
            return self._pull(request)
        if path == "/images/load":
            self.sent["load"] = request.content
            return self._stream(self.load_error, "Loaded image: alpine:3.20\n")
        if path == "/build":
            self.sent["build"] = request.content
            tag = request.url.params.get("t", "")
            if self.build_error is None:
                self.images.add(tag)
                self.image_labels[tag] = json.loads(request.url.params.get("labels", "{}"))
            return self._stream(self.build_error, "Successfully built\n")
        return self._msg(404, "page not found")

    def _image_remove(self, ref: str) -> httpx.Response:
        if ref not in self.images:
            return self._msg(404, "No such image")
        self.images.discard(ref)
        self.image_labels.pop(ref, None)
        return httpx.Response(200, json=[{"Untagged": ref}])

    def _image_list(self, request: httpx.Request) -> httpx.Response:
        filters = json.loads(request.url.params.get("filters", "{}"))
        wanted = filters.get("label", [])
        prefixes = [ref.rstrip("*") for ref in filters.get("reference", [])]
        found = []
        for ref in sorted(self.images):
            labels = self.image_labels.get(ref, {})
            if not all(_has_label(labels, w) for w in wanted):
                continue
            if prefixes and not any(ref.startswith(p) for p in prefixes):
                continue
            # An image built from the same files for two functions is one image with both names.
            names = [ref, *sorted(self.same_image.get(ref, ()))]
            found.append({"Id": "sha256:" + ref, "RepoTags": names})
        return httpx.Response(200, json=found)

    def _volume_list(self, request: httpx.Request) -> httpx.Response:
        wanted = json.loads(request.url.params.get("filters", "{}")).get("label", [])
        vols = [
            {"Name": n, "Labels": lb}
            for n, lb in self.volumes.items()
            if all(_has_label(lb, w) for w in wanted)
        ]
        return httpx.Response(200, json={"Volumes": vols, "Warnings": None})

    def _pull(self, request: httpx.Request) -> httpx.Response:
        image = request.url.params.get("fromImage", "")
        if "missing" in image:
            return httpx.Response(200, text=json.dumps({"error": "pull access denied"}) + "\n")
        self.images.add(image)
        return httpx.Response(200, text=json.dumps({"status": "Pulled " + image}) + "\n")

    def _stream(self, error: str | None, ok: str) -> httpx.Response:
        if error is not None:
            line = {"error": error, "errorDetail": {"message": error}}
        else:
            line = {"stream": ok}
        return httpx.Response(200, text=json.dumps(line) + "\n")


SPECIAL_PATHS = frozenset(
    {"/networks/create", "/volumes/create", "/volumes", "/images/create", "/images/load", "/build"}
)


def _has_label(labels: dict[str, str], wanted: str) -> bool:
    key, _, value = wanted.partition("=")
    return labels.get(key) == value


def make_tar(entries: list[tuple[str, str, bytes]]) -> bytes:
    """A tar as a container sends it for a copy out. Each entry is (name, kind, data); kind is file,
    dir, symlink, hardlink or fifo."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, kind, data in entries:
            info = tarfile.TarInfo(name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif kind == "symlink":
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                tar.addfile(info)
            elif kind == "hardlink":
                info.type, info.linkname = tarfile.LNKTYPE, "x"
                tar.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()
