"""Индексация: документ из БД → парсинг → чанки → эмбеддинги → таблица chunks.

`index_document` — единица работы, идемпотентная: повторный вызов для того же документа
даёт тот же набор чанков, а не дубли. Её же на уровне 2.1 будет вызывать воркер RabbitMQ.

`index_corpus` — команда `docs-assistant index`: сначала регистратор пересчитывает хеши
(этап 1), затем индексируются только документы, которые он поставил в очередь.
"""

import asyncio
import logging
import time
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docs_assistant.ingestion.chunking import (
    Chunk,
    DocumentInfo,
    TokenCounter,
    chunk_document,
)
from docs_assistant.ingestion.embedder import Embedder
from docs_assistant.ingestion.parsers.html_adilet import parse_document
from docs_assistant.ingestion.registry import register_file
from docs_assistant.ingestion.sources import Source
from docs_assistant.models import Document, DocumentChunk, DocumentStatus

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Indexer:
    """Всё, что нужно для индексации одного документа, кроме БД."""

    embedder: Embedder
    count: TokenCounter  # токенизатор e5 для длины чанков (в тестах — счётчик слов)
    max_tokens: int = 500
    overlap_tokens: int = 60

    def build_chunks(self, raw_path: Path, doc: DocumentInfo) -> list[Chunk]:
        return chunk_document(
            parse_document(raw_path.read_bytes()),
            doc,
            max_tokens=self.max_tokens,
            overlap_tokens=self.overlap_tokens,
            count=self.count,
        )


@dataclass(frozen=True)
class IndexResult:
    document_id: uuid.UUID
    version: int
    chunks: int
    seconds: float


class StaleVersionError(RuntimeError):
    """Пока шла индексация, регистратор успел насчитать новую версию документа."""


async def index_document(
    sessionmaker: async_sessionmaker[AsyncSession], indexer: Indexer, document_id: uuid.UUID
) -> IndexResult:
    """Проиндексировать текущую версию документа. При ошибке — status=failed и текст ошибки."""
    started = time.perf_counter()
    async with sessionmaker() as session:
        doc = await session.get(Document, document_id)
        if doc is None:
            raise LookupError(f"документ {document_id} не найден")
        info = DocumentInfo(doc.id, doc.version, doc.title, doc.lang, doc.doc_type)
        raw_path = Path(doc.raw_path)

    try:
        # Парсинг и эмбеддинги — минуты работы CPU. Держать всё это время открытую транзакцию
        # незачем, поэтому считаем вне БД, а пишем потом одной короткой транзакцией.
        chunks = await asyncio.to_thread(indexer.build_chunks, raw_path, info)
        if not chunks:
            raise ValueError(f"парсер не нашёл ни одной статьи в {raw_path}")
        vectors = await asyncio.to_thread(indexer.embedder.embed_passages, [c.text for c in chunks])

        async with sessionmaker() as session, session.begin():
            # Блокируем строку документа: параллельный register или второй index ждут нас
            locked = await session.scalar(
                select(Document).where(Document.id == document_id).with_for_update()
            )
            if locked is None or locked.version != info.version:
                raise StaleVersionError(
                    f"версия изменилась во время индексации ({info.version} → "
                    f"{locked.version if locked else 'удалён'}), нужен повторный index"
                )
            # Удаление старых и вставка новых чанков — в одной транзакции: поиск видит либо
            # старую версию целиком, либо новую, но никогда их смесь или пустоту.
            await session.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc.id))
            await session.execute(
                insert(DocumentChunk),
                [
                    {
                        "id": uuid.uuid4(),
                        "document_id": c.document_id,
                        "document_version": c.document_version,
                        "chunk_index": c.chunk_index,
                        "text": c.text,
                        "metadata_": c.metadata(),
                        "embedding": v,
                    }
                    for c, v in zip(chunks, vectors, strict=True)
                ],
            )
            locked.status = DocumentStatus.indexed
            locked.error = None
    except StaleVersionError:
        # Документ уже снова в очереди с новой версией — failed ему ставить не нужно
        raise
    except Exception as exc:
        async with sessionmaker() as session, session.begin():
            failed = await session.get(Document, document_id)
            if failed is not None and failed.version == info.version:
                failed.status = DocumentStatus.failed
                failed.error = f"{type(exc).__name__}: {exc}"[:2000]
        raise

    return IndexResult(doc.id, info.version, len(chunks), time.perf_counter() - started)


async def register_sources(
    sessionmaker: async_sessionmaker[AsyncSession], sources: Iterable[Source], raw_dir: Path
) -> Counter[str]:
    """Регистратор этапа 1 для набора источников: created / updated / unchanged / missing."""
    counts: Counter[str] = Counter()
    for source in sources:
        path = raw_dir / source.raw_filename()
        if not path.exists():
            counts["missing"] += 1
            log.warning("нет файла %s, сначала docs-assistant fetch", path)
            continue
        # Отдельная транзакция на документ: ошибка в одном не откатывает остальные
        async with sessionmaker() as session, session.begin():
            try:
                result = await register_file(session, source, path)
            except ValueError as exc:
                counts["failed"] += 1
                log.error("%s: %s", path, exc)
                continue
        counts[result.action] += 1
        log.info("%s %s v%d", result.action, source.url, result.version)
    return counts


@dataclass
class CorpusReport:
    registered: Counter[str]
    indexed: list[IndexResult] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)  # (url, ошибка)
    skipped: int = 0
    seconds: float = 0.0


async def index_corpus(
    sessionmaker: async_sessionmaker[AsyncSession],
    indexer: Indexer,
    sources: list[Source],
    raw_dir: Path,
    *,
    force: bool = False,
) -> CorpusReport:
    """Команда index: регистратор, затем индексация документов из очереди.

    В очередь попадают новые и изменённые документы (status=queued) и упавшие в прошлый раз
    (status=failed) — их стоит попробовать снова. С force — все документы из `sources`.
    """
    started = time.perf_counter()
    report = CorpusReport(registered=await register_sources(sessionmaker, sources, raw_dir))

    urls = [s.url for s in sources]
    async with sessionmaker() as session:
        docs = (
            await session.execute(
                select(Document.id, Document.source_url, Document.status)
                .where(Document.source_url.in_(urls))
                .order_by(Document.external_id, Document.lang)
            )
        ).all()

    todo_statuses = {DocumentStatus.queued, DocumentStatus.failed}
    for doc_id, url, status in docs:
        if not force and status not in todo_statuses:
            report.skipped += 1
            continue
        try:
            result = await index_document(sessionmaker, indexer, doc_id)
        except Exception as exc:
            log.exception("индексация %s упала", url)
            report.failed.append((url, f"{type(exc).__name__}: {exc}"))
            continue
        report.indexed.append(result)
        log.info(
            "indexed %s v%d: %d чанков за %.0f с",
            url,
            result.version,
            result.chunks,
            result.seconds,
        )

    report.seconds = time.perf_counter() - started
    return report
