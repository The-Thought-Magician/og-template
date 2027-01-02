"""Tables of the ACME client: the account key of each ACME directory. The key is made once per
directory and contact address, and kept sealed with CLOUD_SECRET through auth.box, as the root of
our own authority is kept. Nothing else of an ACME order is stored: the challenge answers live in
memory, and the certificates are stored by the part that asked for them."""

from datetime import datetime

from sqlalchemy import LargeBinary, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class NetworkAcmeAccount(Base):
    """The account key of one ACME directory and contact address. `email` is empty when no
    address is set, so that the key is the same for every call of that directory."""

    __tablename__ = "network_acme_accounts"

    directory: Mapped[str] = mapped_column(String, primary_key=True)
    email: Mapped[str] = mapped_column(String, primary_key=True, server_default=text("''"))
    # The account key in PEM, encrypted with auth.box(CLOUD_SECRET).
    key_sealed: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
