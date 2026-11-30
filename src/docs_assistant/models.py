"""ORM-модели SQLAlchemy 2.0.

Схема БД меняется только миграциями Alembic (`alembic/versions`), а не через `create_all`.
Модели нужны для запросов из кода и для `alembic revision --autogenerate`.
"""

import enum
import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CHAR,
    CheckConstraint,
    Computed,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Размерность multilingual-e5-large. Совпадает с Settings.embedding_dim и миграцией 0002:
# смена модели эмбеддингов = новая миграция и полная переиндексация.
EMBEDDING_DIM = 1024

# Явные имена ограничений и индексов: иначе Postgres придумает свои,
# и последующие миграции (drop/alter constraint) будет сложно написать.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class DocumentStatus(enum.StrEnum):
    queued = "queued"  # зарегистрирован или изменился, ждёт индексации
    indexing = "indexing"  # воркер обрабатывает (этап 4)
    indexed = "indexed"  # чанки и эмбеддинги в БД
    failed = "failed"  # индексация упала, текст ошибки в `error`


class Document(Base):
    __tablename__ = "documents"
    __table_args__ = (CheckConstraint("version >= 1", name="version_positive"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # Канонический URL — естественный ключ документа: по нему регистратор ищет существующую запись
    source_url: Mapped[str] = mapped_column(Text, unique=True)
    external_id: Mapped[str] = mapped_column(Text)  # код на adilet, например K1500000414
    title: Mapped[str] = mapped_column(Text)
    lang: Mapped[str] = mapped_column(Text)  # ru | kk
    doc_type: Mapped[str] = mapped_column(Text)  # code | law | decree
    # SHA-256 нормализованного текста, 64 hex-символа
    content_hash: Mapped[str] = mapped_column(CHAR(64))
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[DocumentStatus] = mapped_column(
        Enum(DocumentStatus, name="document_status"), default=DocumentStatus.queued, index=True
    )
    error: Mapped[str | None] = mapped_column(Text)
    raw_path: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def __repr__(self) -> str:
        return f"Document({self.external_id!r}, lang={self.lang!r}, v{self.version}, {self.status})"


class DocumentChunk(Base):
    """Чанк документа: текст с крошками, эмбеддинг и tsvector для полнотекстового поиска.

    Хранятся чанки только текущей версии документа: старые удаляются в той же транзакции,
    в которой вставляются новые.
    """

    __tablename__ = "chunks"
    __table_args__ = (
        UniqueConstraint(
            "document_id", "document_version", "chunk_index", name="uq_chunks_position"
        ),
        # HNSW — приближённый поиск ближайших соседей: граф вместо полного перебора 10 тыс.
        # векторов. vector_cosine_ops — потому что поиск идёт оператором <=> (косинус).
        Index(
            "ix_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    document_version: Mapped[int] = mapped_column(Integer)
    chunk_index: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    # section_path, article_number, lang — см. chunking.Chunk.metadata()
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIM))
    # Конфигурация 'simple' — без стемминга и стоп-слов: русский стеммер искажает казахские
    # слова, а казахской конфигурации в Postgres нет. Цена: «отпуск» и «отпуска» — разные слова.
    tsv: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('simple', text)", persisted=True)
    )

    def __repr__(self) -> str:
        return (
            f"DocumentChunk(doc={self.document_id}, v{self.document_version}, #{self.chunk_index})"
        )
