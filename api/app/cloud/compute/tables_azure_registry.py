"""Table of Azure Container Registry registries: one row per registry, with its properties as the
cloud accepted them.

The two passwords of a registry's admin user are kept sealed with the server secret, so a database
read does not show
them. Repositories are not kept here: they are rows of the shared registry store, named
`<registry>/<repository>`.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Identity, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudAcrRegistry(Base):
    __tablename__ = "cloud_acr_registries"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    subscription_id: Mapped[str]
    resource_group: Mapped[str]
    resource_group_key: Mapped[str]
    # A registry name is unique on the whole machine, so the lower-case key is unique too.
    name: Mapped[str]
    name_key: Mapped[str] = mapped_column(unique=True)
    location: Mapped[str]
    sku: Mapped[str]
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # The properties the cloud accepted, as stored. Read-only properties are added when the registry
    # is read.
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # The two admin passwords, sealed with the server secret: a JSON object of name to value, then
    # encrypted.
    sealed_passwords: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
