"""Tables of the image registries: repositories, blobs, the links of a blob to a repository,
manifests, tags,
upload sessions and access tokens.

A Google Artifact Registry repository holds many images, so a row here can be the name of a whole
repository.
`image` is the part of the name after that row's name, and it is empty for an Amazon repository,
whose name is the whole
name. A blob is stored once by its digest; a link says which repository may read it.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Identity,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class RegistryRepository(Base):
    """A repository. `config` holds the cloud's own fields: format, mutability, tags, description
    and the like."""

    __tablename__ = "registry_repositories"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    cloud: Mapped[str] = mapped_column(Text)
    key_id: Mapped[str] = mapped_column(Text)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RegistryBlob(Base):
    """A layer or a config, once for all repositories, by its sha256 digest."""

    __tablename__ = "registry_blobs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    digest: Mapped[str] = mapped_column(unique=True)
    size: Mapped[int] = mapped_column(BigInteger)
    data: Mapped[bytes] = mapped_column(LargeBinary)


class RegistryBlobLink(Base):
    """Says that a repository may read a blob. A blob with no link left is removed."""

    __tablename__ = "registry_blob_links"
    __table_args__ = (UniqueConstraint("repository_id", "digest"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    repository_id: Mapped[int] = mapped_column(
        ForeignKey("registry_repositories.id", ondelete="CASCADE")
    )
    digest: Mapped[str]


class RegistryManifest(Base):
    """A manifest (an image, an index or a cloud's image record), as the text that was sent."""

    __tablename__ = "registry_manifests"
    __table_args__ = (UniqueConstraint("repository_id", "image", "digest"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    repository_id: Mapped[int] = mapped_column(
        ForeignKey("registry_repositories.id", ondelete="CASCADE")
    )
    image: Mapped[str] = mapped_column(server_default=text("''"))
    digest: Mapped[str]
    media_type: Mapped[str] = mapped_column(server_default=text("''"))
    body: Mapped[bytes] = mapped_column(LargeBinary)
    size: Mapped[int] = mapped_column(BigInteger)
    pushed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RegistryTag(Base):
    """A tag that points at a manifest of the same image."""

    __tablename__ = "registry_tags"
    __table_args__ = (UniqueConstraint("repository_id", "image", "tag"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    repository_id: Mapped[int] = mapped_column(
        ForeignKey("registry_repositories.id", ondelete="CASCADE")
    )
    image: Mapped[str] = mapped_column(server_default=text("''"))
    tag: Mapped[str]
    digest: Mapped[str]


class RegistryUpload(Base):
    """An open blob upload. Its chunks are rows of `registry_upload_chunks`; `size` is the bytes so
    far.

    A chunk is appended as its own row, so a long upload never rewrites the bytes it already has.
    The upload is removed when the blob is ended, or when it has been idle for too long.
    """

    __tablename__ = "registry_uploads"

    id: Mapped[str] = mapped_column(primary_key=True)
    repository_id: Mapped[int] = mapped_column(
        ForeignKey("registry_repositories.id", ondelete="CASCADE")
    )
    image: Mapped[str] = mapped_column(server_default=text("''"))
    size: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RegistryUploadChunk(Base):
    """One chunk of an open upload, starting at byte `first_byte`. Chunks are joined in `id`
    order."""

    __tablename__ = "registry_upload_chunks"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    upload_id: Mapped[str] = mapped_column(
        ForeignKey("registry_uploads.id", ondelete="CASCADE"), index=True
    )
    first_byte: Mapped[int] = mapped_column(BigInteger)
    data: Mapped[bytes] = mapped_column(LargeBinary)


class RegistryToken(Base):
    """A token a client logs in with. Only its sha256 is kept; the token itself is shown once, when
    it is made."""

    __tablename__ = "registry_tokens"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    token_hash: Mapped[str] = mapped_column(unique=True)
    key_id: Mapped[str] = mapped_column(Text)
    cloud: Mapped[str] = mapped_column(Text)
    prefix: Mapped[str] = mapped_column(Text)
    actions: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
