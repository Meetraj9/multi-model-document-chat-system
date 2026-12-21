import hashlib
from collections.abc import Sequence
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from docchat_core.database import Base
from docchat_core.documents import string_enum


class ChunkKind(StrEnum):
    TEXT = "text"
    TABLE = "table"
    FIGURE = "figure"


class Chunk(Base):
    __tablename__ = "chunks"
    # Neighbouring passages are the ones at the next positions.
    __table_args__ = (UniqueConstraint("document_id", "position"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    document_id: Mapped[UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    position: Mapped[int]
    page: Mapped[int]
    kind: Mapped[ChunkKind] = mapped_column(string_enum(ChunkKind))
    heading_path: Mapped[list[str]] = mapped_column(JSONB)
    text: Mapped[str] = mapped_column(Text)
    regions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    table_id: Mapped[UUID | None]
    # Equal keys mean equal embeddings, so a stored one can be copied.
    content_key: Mapped[str] = mapped_column(String(64))


def embedded_text(heading_path: Sequence[str], text: str) -> str:
    return "\n".join([" > ".join(heading_path), text]) if heading_path else text


def content_key(embedded: str) -> str:
    return hashlib.sha256(embedded.encode()).hexdigest()
