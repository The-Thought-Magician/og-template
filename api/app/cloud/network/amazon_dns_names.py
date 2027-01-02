"""Names and zone lookups shared by the two Route 53 modules: the form of a domain name, the
id of a zone as a call gives it, and the lookup of a zone that a call names."""

import re
from urllib.parse import unquote

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.network.amazon_common import Ask, clean_text, may_use
from app.cloud.network.amazon_dns_xml import ID
from app.cloud.network.tables_amazon import NetworkZone

NAME = re.compile(r"(?:\*\.)?(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z][a-z0-9-]{0,61}")


def zone_id_of(raw: str) -> str:
    """A zone id as the path or a body gives it: `/hostedzone/Z...` or `Z...`."""
    found = unquote(raw).rsplit("/", 1)[-1]
    if not ID.fullmatch(found):
        raise Refused("InvalidInput", "The hosted zone id is not valid.", 400)
    return found


def fqdn(value: object, label: str = "Name") -> str:
    """A name in the form Route 53 keeps: lower case, with its dot, and valid labels."""
    name = clean_text(value, label, 254, low=1).strip().lower()
    if not name.endswith("."):
        name += "."
    if len(name) > 254 or NAME.fullmatch(name[:-1]) is None:
        raise Refused("InvalidDomainName", f"{label} is not a valid domain name.", 400)
    return name


async def zone(ask: Ask, zone_id: str, lock: bool = False) -> NetworkZone:
    query = select(NetworkZone).where(NetworkZone.id == zone_id)
    if lock:
        query = query.with_for_update()
    row = await ask.session.scalar(query)
    # A zone outside the key's prefix does not exist for that key, so the answer is the same.
    if row is None or not may_use(ask.caller, row.name):
        raise Refused("NoSuchHostedZone", "No hosted zone found with ID: " + zone_id, 404)
    return row
