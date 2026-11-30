"""Общие типы поиска."""

import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import Row, Select, select

from docs_assistant.models import Document, DocumentChunk


@dataclass(frozen=True)
class ScoredChunk:
    """Найденный чанк с оценкой. Чем больше score, тем ближе к запросу; шкалы у векторного
    поиска (косинус, 0…1) и BM25 (ts_rank_cd) разные — сравнивать их напрямую нельзя,
    поэтому на этапе 5 они объединяются по рангам (RRF), а не по значениям."""

    chunk_id: uuid.UUID
    document_id: uuid.UUID
    text: str
    metadata: dict[str, Any]
    score: float
    # Для цитаты в ответе (этап 4)
    document_title: str
    source_url: str


class Retriever(Protocol):
    async def search(self, query: str, k: int) -> list[ScoredChunk]: ...


def base_select(score: Any) -> Select[Any]:
    """SELECT чанков вместе с названием и URL документа и выражением оценки."""
    return select(
        DocumentChunk.id,
        DocumentChunk.document_id,
        DocumentChunk.text,
        DocumentChunk.metadata_,
        score.label("score"),
        Document.title,
        Document.source_url,
    ).join(Document, Document.id == DocumentChunk.document_id)


def to_scored(row: Row[Any]) -> ScoredChunk:
    return ScoredChunk(
        chunk_id=row.id,
        document_id=row.document_id,
        text=row.text,
        metadata=row.metadata_,
        score=float(row.score),
        document_title=row.title,
        source_url=row.source_url,
    )
