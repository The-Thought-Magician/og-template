"""The ACME side of our certificate calls: the account key of a directory, kept sealed in its own
table, and one order for the names. `authority.issue_keyed` calls `issue_keyed` here when an ACME
address is set, so the four clouds' certificate calls all take this path without a change of their
own. The order runs inside the call's transaction, so a refused order leaves no certificate row.
"""

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.network import acme, google_certs_trust
from app.cloud.network.settings_acme import AcmeSettings
from app.cloud.network.tables_acme import NetworkAcmeAccount

# One request of an order can wait for the server; the order's own polling is bounded in acme.py.
REQUEST_TIMEOUT_SECONDS = 30.0


def _key_id(settings: AcmeSettings) -> tuple[str, str]:
    return (settings.network_acme_directory or "", settings.network_acme_email or "")


async def account_key(session: AsyncSession, box: Fernet, settings: AcmeSettings) -> str:
    """The account key PEM of this directory and contact address. The first call makes it and
    stores it sealed; a parallel call may insert it first, and then the insert does nothing and
    the row is read again, so one directory has one key."""
    key_id = _key_id(settings)
    row = await session.get(NetworkAcmeAccount, key_id)
    if row is None:
        await session.execute(
            pg_insert(NetworkAcmeAccount)
            .values(
                directory=key_id[0],
                email=key_id[1],
                key_sealed=box.encrypt(acme.new_account_key().encode("ascii")),
            )
            .on_conflict_do_nothing(index_elements=["directory", "email"])
        )
        row = (
            await session.execute(
                select(NetworkAcmeAccount)
                .where(
                    NetworkAcmeAccount.directory == key_id[0], NetworkAcmeAccount.email == key_id[1]
                )
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
    return box.decrypt(row.key_sealed).decode("ascii")


async def issue_keyed(
    session: AsyncSession, box: Fernet, settings: AcmeSettings, names: list[str]
) -> tuple[str, str, str]:
    """The certificate for the names from the ACME server, as (certificate, key, chain) in PEM.
    Raises acme.AcmeError with a plain sentence when the server refuses; the server turns it into
    the cloud's own refusal."""
    key_pem = await account_key(session, box, settings)
    verify = await google_certs_trust.trust_context(session, settings.network_acme_trust_config)
    async with httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, verify=verify
    ) as http:
        issued = await acme.issue(http, settings, key_pem, names)
    return issued.cert_pem, issued.key_pem, issued.chain_pem
