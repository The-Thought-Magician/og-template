"""The network part: API gateways, load balancers, DNS zones and certificates of the four clouds.

The request decides the cloud, as for the topics: each part (amazon.py, google.py, azure.py,
oracle.py) has `matches(raw_path, query, headers)`, `answer`, `render`, `INTERNAL` and `STORE`.
The server asks `claims` before the secrets and queue calls, and calls `serve` for a claimed call.

Everything here is off until the owner switches it on, and the proxy and the DNS server listen on
127.0.0.1 only. The proxy has one routing table, and `proxy.apply` replaces all of it, so the
routing of the four clouds is merged here, once, from the committed rows. A call publishes the
routing after its transaction commits, and `tick` publishes it again each round, so a change that
was rolled back is never served. The DNS server answers from the zones of the same sources.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from types import ModuleType

import uvicorn
from sqlalchemy.exc import DataError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request as HttpRequest
from starlette.responses import Response

from app.cloud.call import Call, Refused, Request, body_of, headers_of
from app.cloud.network import (
    acme,
    amazon,
    amazon_dns,
    amazon_routes,
    azure,
    azure_dns,
    azure_routes,
    dns_server,
    google,
    google_config,
    oracle,
    oracle_dns,
    oracle_proxy,
    proxy,
)
from app.cloud.network.settings_acme import acme_settings
from app.cloud.network.settings_amazon import network_settings
from app.cloud.network.settings_google import google_network_settings
from app.cloud.network.settings_oracle import oracle_network_settings
from app.config import Settings

log = logging.getLogger("app.cloud")
Sessions = async_sessionmaker[AsyncSession]
CLOUDS: tuple[ModuleType, ...] = (amazon, google, azure, oracle)
LOCAL_HOST = "127.0.0.1"


def _cloud(raw_path: str, query: str, headers: Mapping[str, str]) -> ModuleType | None:
    return next((cloud for cloud in CLOUDS if cloud.matches(raw_path, query, headers)), None)


def claims(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a call of the network part."""
    return _cloud(raw_path, query, headers) is not None


def _switched_zones(
    source: Callable[[AsyncSession], Awaitable[list[dns_server.Zone]]],
    enabled: Callable[[], bool],
) -> Callable[[AsyncSession], Awaitable[list[dns_server.Zone]]]:
    """A zone source that answers nothing while its DNS switch is off."""

    async def run(session: AsyncSession) -> list[dns_server.Zone]:
        return await source(session) if enabled() else []

    return run


def _amazon_dns_on() -> bool:
    return network_settings().network_dns_enabled


def _google_dns_on() -> bool:
    return google_network_settings().google_network_dns_enabled


def _oracle_dns_on() -> bool:
    return oracle_network_settings().oracle_network_dns_enabled


def _acme_challenge(kind: str) -> bool:
    """Whether ACME orders prove names by this challenge, which the proxy or the DNS server
    answers."""
    settings = acme_settings()
    return bool(settings.network_acme_directory) and settings.network_acme_challenge == kind


def dns_enabled() -> bool:
    return _amazon_dns_on() or _google_dns_on() or _oracle_dns_on() or _acme_challenge("dns-01")


def proxy_enabled() -> bool:
    """Whether a gateway or load balancer switch is on, or an ACME order needs the proxy's
    answer."""
    amazon_switch = network_settings()
    google_switch = google_network_settings()
    oracle_switch = oracle_network_settings()
    return _acme_challenge("http-01") or any(
        (
            amazon_switch.network_gateways_enabled,
            amazon_switch.network_balancers_enabled,
            google_switch.google_network_gateways_enabled,
            google_switch.google_network_balancers_enabled,
            oracle_switch.oracle_network_gateways_enabled,
            oracle_switch.oracle_network_balancers_enabled,
        )
    )


def proxy_app(settings: Settings) -> Callable[..., Awaitable[None]]:
    """The ASGI app of the proxy. The server runs it with uvicorn on LOCAL_HOST and the proxy
    port, in its own process's event loop, because the routing is kept in memory."""
    return proxy.asgi(local=settings.cloud_push_local)


def _only(part: proxy.Config, gateways: bool, listeners: bool) -> proxy.Config:
    """A part's routing, kept only for the switches that are on."""
    return proxy.Config(
        gateways=part.gateways if gateways else {},
        listeners=part.listeners if listeners else {},
    )


async def routing(session: AsyncSession, settings: Settings) -> proxy.Config:
    """The routing of the four clouds, each part kept only while its switches are on, merged."""
    # Amazon's builder reads its own switches; the other parts are kept only while theirs are on.
    amazon_part = await amazon_routes.build(session)
    amazon_switch = network_settings()
    azure_part = proxy.Config(
        gateways=await azure_routes.gateways(session),
        listeners=await azure_routes.listeners(session),
    )
    google_part = await google_config.config(session, settings)
    google_switch = google_network_settings()
    oracle_part = await oracle_proxy.config(session)
    oracle_switch = oracle_network_settings()
    return proxy.merge(
        amazon_part,
        _only(
            azure_part,
            amazon_switch.network_gateways_enabled,
            amazon_switch.network_balancers_enabled,
        ),
        _only(
            google_part,
            google_switch.google_network_gateways_enabled,
            google_switch.google_network_balancers_enabled,
        ),
        _only(
            oracle_part,
            oracle_switch.oracle_network_gateways_enabled,
            oracle_switch.oracle_network_balancers_enabled,
        ),
    )


class _Proxy(uvicorn.Server):
    """The proxy in the server's own loop. It does not take the signals: the server stops it."""

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


async def start_proxy(settings: Settings) -> Callable[[], Awaitable[None]] | None:
    """Starts the proxy on LOCAL_HOST when a switch or an ACME order needs it. Returns the function
    that stops it, or None when it is not needed. Its routing is in this process's memory."""
    if not proxy_enabled():
        return None
    config = uvicorn.Config(
        proxy_app(settings),
        host=LOCAL_HOST,
        port=network_settings().network_proxy_port,
        log_level="warning",
        access_log=False,
        lifespan="off",
    )
    server = _Proxy(config)
    task = asyncio.create_task(server.serve())

    async def stop() -> None:
        server.should_exit = True
        await task

    return stop


class Network:
    """What the server keeps while it runs: our DNS server, when a DNS switch is on."""

    def __init__(self) -> None:
        self.dns: dns_server.Server | None = None

    async def start(self) -> None:
        if dns_enabled():
            self.dns = dns_server.Server(LOCAL_HOST, network_settings().network_dns_port)
            await self.dns.start()

    async def stop(self) -> None:
        if self.dns is not None:
            await self.dns.stop()
            self.dns = None


async def _publish(sessions: Sessions, settings: Settings, network: Network | None) -> None:
    """Gives the proxy the routing, and the DNS server its zones, from rows that are committed.
    A clash between parts keeps the routing that was there."""
    try:
        async with sessions.begin() as session:
            config = await routing(session, settings)
            zones = await dns_server.zones(session) if network and network.dns else None
    except proxy.Clash:
        log.error("network routing not changed: two parts route one name")
        return
    except Exception as error:
        log.error("network routing not changed: %s", type(error).__name__)
        return
    proxy.apply(config)
    if zones is not None and network is not None and network.dns is not None:
        network.dns.refresh(zones)


async def tick(sessions: Sessions, settings: Settings, network: Network) -> None:
    """One background round, which the server's loop calls every few seconds."""
    await _publish(sessions, settings, network)


async def serve(
    http: HttpRequest,
    request_id: str,
    sessions: Sessions,
    settings: Settings,
    network: Network | None = None,
) -> Response:
    """Answers one network call in the shape of the cloud it belongs to."""
    raw_path = http.scope["raw_path"].decode("latin-1")
    query = http.scope["query_string"].decode("latin-1")
    cloud = _cloud(raw_path, query, http.headers)
    if cloud is None:
        raise ValueError("serve is only for network calls; check claims first.")
    try:
        request = Request(
            method=http.method,
            raw_path=raw_path,
            query=query,
            headers=headers_of(http),
            body=await body_of(http),
            request_id=request_id,
        )
        async with sessions.begin() as session:
            response = await cloud.answer(Call(request, session, settings, datetime.now(UTC)))
    except Refused as refused:
        return cloud.render(refused, request_id)
    except DataError:
        # Postgres takes no NUL character in a name or a value.
        return cloud.render(cloud.STORE, request_id)
    except IntegrityError:
        # Two writers made or changed one resource at once: the one that lost is told to try again.
        return cloud.render(cloud.CONFLICT, request_id)
    except acme.AcmeError as error:
        # The ACME server's plain sentence, in the cloud's own bad-request code. The call's
        # transaction has rolled back, so no certificate row is kept.
        return cloud.render(Refused(cloud.STORE.code, str(error), cloud.STORE.status), request_id)
    except Exception as error:
        # Only the type: a database error can quote a value.
        log.error("network call failed: %s", type(error).__name__)
        return cloud.render(cloud.INTERNAL, request_id)
    await _publish(sessions, settings, network)
    return response


def _register_dns_sources() -> None:
    """Adds every cloud's zones to the DNS server. Each source answers only while its switch is on;
    the Google source is the one the server starts with, so it is wrapped in place."""
    dns_server.SOURCES[0] = _switched_zones(dns_server._google_zones, _google_dns_on)
    dns_server.SOURCES.extend(
        [
            _switched_zones(amazon_dns.route53_zones, _amazon_dns_on),
            _switched_zones(azure_dns.zones_source, _amazon_dns_on),
            _switched_zones(oracle_dns.zones, _oracle_dns_on),
        ]
    )


_register_dns_sources()

__all__ = [
    "CLOUDS",
    "Network",
    "claims",
    "dns_enabled",
    "proxy_app",
    "proxy_enabled",
    "routing",
    "serve",
    "start_proxy",
    "tick",
]
