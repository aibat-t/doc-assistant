"""Векторный (семантический) поиск: ближайшие по косинусу эмбеддинги чанков.

Находит статью по смыслу, даже если в вопросе нет её слов («сколько отдыхать летом» →
«ежегодный оплачиваемый трудовой отпуск»), но плохо ловит точные номера и термины —
это задача BM25.
"""

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docs_assistant.ingestion.embedder import Embedder
from docs_assistant.models import Document, DocumentChunk
from docs_assistant.retrieval.types import ScoredChunk, to_scored


class VectorRetriever:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession], embedder: Embedder) -> None:
        self.sessionmaker = sessionmaker
        self.embedder = embedder

    async def search(self, query: str, k: int) -> list[ScoredChunk]:
        vector = await asyncio.to_thread(self.embedder.embed_query, query)
        distance = DocumentChunk.embedding.cosine_distance(vector)
        # HNSW-индекс работает только для формы «SELECT … FROM chunks ORDER BY embedding <=> :q
        # LIMIT k» по одной таблице. Если сразу сделать JOIN с documents, Postgres отсортирует
        # результат соединения полным перебором. Поэтому сначала top-k в подзапросе,
        # потом JOIN к k строкам.
        top = (
            select(
                DocumentChunk.id,
                DocumentChunk.document_id,
                DocumentChunk.text,
                DocumentChunk.metadata_,
                distance.label("distance"),
            )
            .order_by(distance)
            .limit(k)
            .subquery()
        )
        stmt = (
            select(
                top.c.id,
                top.c.document_id,
                top.c.text,
                top.c.metadata_,
                # 1 − косинусное расстояние = косинусная близость: больше — ближе
                (1 - top.c.distance).label("score"),
                Document.title,
                Document.source_url,
            )
            .join(Document, Document.id == top.c.document_id)
            .order_by(top.c.distance)
        )
        async with self.sessionmaker() as session:
            rows = (await session.execute(stmt)).all()
        return [to_scored(r) for r in rows]
