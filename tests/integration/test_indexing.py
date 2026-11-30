"""Индексация и поиск на настоящем Postgres + pgvector. Нужен `docker compose up -d --wait`.

Эмбеддинги — подделка (мешок слов), модель на 2 ГБ не нужна.
"""

# HTML-фикстуры повторяют вёрстку adilet
# ruff: noqa: E501

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from docs_assistant.ingestion.embedder import Embedder
from docs_assistant.ingestion.indexer import Indexer, index_corpus, index_document
from docs_assistant.ingestion.sources import Source
from docs_assistant.models import Document, DocumentChunk, DocumentStatus
from docs_assistant.retrieval.bm25 import BM25Retriever
from docs_assistant.retrieval.vector import VectorRetriever
from tests.fakes import FakeEncoder, words

pytestmark = pytest.mark.integration

LABOR = Source(
    url="https://adilet.zan.kz/rus/docs/K1500000414",
    lang="ru",
    title="Трудовой кодекс Республики Казахстан",
)
TAX = Source(
    url="https://adilet.zan.kz/rus/docs/K2500000214",
    lang="ru",
    title="Налоговый кодекс Республики Казахстан",
)

LABOR_HTML = """<html><body><article>
<h3>Глава 2. ТРУДОВОЙ ДОГОВОР</h3>
<p><b>Статья 36. Испытательный срок</b></p>
<p>1. При заключении трудового договора может быть установлен испытательный срок продолжительностью не более трех месяцев.</p>
<p><b>Статья 87. Расторжение трудового договора по соглашению сторон</b></p>
<p>Трудовой договор может быть расторгнут по соглашению сторон.</p>
<h3>Глава 9. ВРЕМЯ ОТДЫХА</h3>
<p><b>Статья 88. Ежегодный оплачиваемый трудовой отпуск</b></p>
<p>Работникам предоставляется ежегодный оплачиваемый трудовой отпуск продолжительностью двадцать четыре календарных дня.</p>
</article></body></html>"""

TAX_HTML = """<html><body><article>
<h3>Глава 1. ОБЩИЕ ПОЛОЖЕНИЯ</h3>
<p><b>Статья 1. Налоговое законодательство</b></p>
<p>Налоговое законодательство основывается на Конституции.</p>
</article></body></html>"""


@pytest.fixture
async def sessionmaker(migrated_db_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Фабрика сессий на временной БД. Индексатор сам открывает и коммитит транзакции,
    поэтому откат одной транзакции, как в фикстуре `session`, не подходит — чистим таблицы."""
    engine = create_async_engine(migrated_db_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE documents CASCADE"))
    await engine.dispose()


@pytest.fixture
def raw_dir(tmp_path: Path) -> Path:
    (tmp_path / LABOR.raw_filename()).write_text(LABOR_HTML, encoding="utf-8")
    (tmp_path / TAX.raw_filename()).write_text(TAX_HTML, encoding="utf-8")
    return tmp_path


@pytest.fixture
def encoder() -> FakeEncoder:
    return FakeEncoder()


@pytest.fixture
def indexer(encoder: FakeEncoder) -> Indexer:
    return Indexer(embedder=Embedder(model=encoder), count=words, max_tokens=200, overlap_tokens=10)


async def chunk_rows(sm: async_sessionmaker[AsyncSession]) -> list[tuple[str, int, int]]:
    async with sm() as s:
        rows = await s.execute(
            select(Document.external_id, DocumentChunk.document_version, DocumentChunk.chunk_index)
            .join(Document)
            .order_by(Document.external_id, DocumentChunk.chunk_index)
        )
        return [tuple(r) for r in rows]


async def test_index_corpus_indexes_queued_documents(sessionmaker, indexer, raw_dir):
    report = await index_corpus(sessionmaker, indexer, [LABOR, TAX], raw_dir)

    assert report.registered["created"] == 2
    assert len(report.indexed) == 2 and not report.failed
    async with sessionmaker() as s:
        statuses = set((await s.scalars(select(Document.status))).all())
        chunk = await s.scalar(
            select(DocumentChunk).where(DocumentChunk.text.contains("Статья 87"))
        )
    assert statuses == {DocumentStatus.indexed}
    assert chunk is not None
    # Крошки в тексте, метаданные в jsonb, tsvector посчитан базой
    assert chunk.text.startswith(
        "Трудовой кодекс Республики Казахстан > Глава 2. ТРУДОВОЙ ДОГОВОР > Статья 87."
    )
    assert chunk.metadata_["article_number"] == "87"
    assert chunk.metadata_["lang"] == "ru"
    assert len(chunk.embedding) == 1024


async def test_repeated_index_without_changes_does_nothing(sessionmaker, indexer, encoder, raw_dir):
    await index_corpus(sessionmaker, indexer, [LABOR, TAX], raw_dir)
    before = await chunk_rows(sessionmaker)
    encoder.calls.clear()

    report = await index_corpus(sessionmaker, indexer, [LABOR, TAX], raw_dir)

    assert report.registered["unchanged"] == 2
    assert report.indexed == [] and report.skipped == 2
    assert encoder.calls == []  # модель эмбеддингов даже не вызывалась
    assert await chunk_rows(sessionmaker) == before


async def test_changed_file_reindexes_only_it_without_old_chunks(
    sessionmaker, indexer, encoder, raw_dir
):
    await index_corpus(sessionmaker, indexer, [LABOR, TAX], raw_dir)
    encoder.calls.clear()

    changed = LABOR_HTML.replace(
        "</article>",
        "<p><b>Статья 89. Новая статья</b></p><p>Текст новой статьи.</p></article>",
    )
    (raw_dir / LABOR.raw_filename()).write_text(changed, encoding="utf-8")
    report = await index_corpus(sessionmaker, indexer, [LABOR, TAX], raw_dir)

    assert report.registered == {"updated": 1, "unchanged": 1}
    assert [r.version for r in report.indexed] == [2]
    assert all(t.startswith("passage: Трудовой кодекс") for t in encoder.encoded_texts)
    rows = await chunk_rows(sessionmaker)
    labor_versions = {v for ext, v, _ in rows if ext == "K1500000414"}
    assert labor_versions == {2}  # чанков версии 1 не осталось
    assert {v for ext, v, _ in rows if ext == "K2500000214"} == {1}
    assert len([r for r in rows if r[0] == "K1500000414"]) == 4


async def test_index_document_is_idempotent(sessionmaker, indexer, raw_dir):
    await index_corpus(sessionmaker, indexer, [LABOR], raw_dir)
    before = await chunk_rows(sessionmaker)
    async with sessionmaker() as s:
        doc_id = await s.scalar(select(Document.id))

    await index_document(sessionmaker, indexer, doc_id)

    assert await chunk_rows(sessionmaker) == before


async def test_force_reindexes_everything(sessionmaker, indexer, raw_dir):
    await index_corpus(sessionmaker, indexer, [LABOR, TAX], raw_dir)
    report = await index_corpus(sessionmaker, indexer, [LABOR, TAX], raw_dir, force=True)
    assert len(report.indexed) == 2


class FlakyEncoder(FakeEncoder):
    """Падает на эмбеддингах налогового кодекса, пока `broken` = True."""

    broken = True

    def encode(self, sentences: list[str], **kwargs: object) -> list[list[float]]:
        if self.broken and any("Налоговый" in t for t in sentences):
            raise RuntimeError("нехватка памяти")
        return super().encode(sentences, **kwargs)


async def test_failed_document_gets_status_and_is_retried(sessionmaker, raw_dir):
    encoder = FlakyEncoder()
    indexer = Indexer(embedder=Embedder(model=encoder), count=words, max_tokens=200)

    report = await index_corpus(sessionmaker, indexer, [LABOR, TAX], raw_dir)

    assert [url for url, _ in report.failed] == [TAX.url]
    assert len(report.indexed) == 1  # ошибка в одном документе не остановила остальные
    async with sessionmaker() as s:
        tax = await s.scalar(select(Document).where(Document.source_url == TAX.url))
        tax_chunks = await s.scalar(
            select(func.count())
            .select_from(DocumentChunk)
            .where(DocumentChunk.document_id == tax.id)
        )
    assert tax.status is DocumentStatus.failed
    assert tax.error == "RuntimeError: нехватка памяти"
    assert tax_chunks == 0

    # Файл не менялся (хеш тот же), но упавший документ следующий index пробует снова
    encoder.broken = False
    report = await index_corpus(sessionmaker, indexer, [LABOR, TAX], raw_dir)
    assert report.registered == {"unchanged": 2}
    assert [r.document_id for r in report.indexed] == [tax.id]


async def test_vector_and_bm25_search(sessionmaker, indexer, raw_dir):
    await index_corpus(sessionmaker, indexer, [LABOR, TAX], raw_dir)

    vector = await VectorRetriever(sessionmaker, indexer.embedder).search("испытательный срок", k=3)
    assert "Статья 36" in vector[0].text
    assert vector[0].score > vector[-1].score
    assert vector[0].document_title == "Трудовой кодекс Республики Казахстан"
    assert vector[0].source_url == LABOR.url

    bm25 = BM25Retriever(sessionmaker)
    hits = await bm25.search("статья 87", k=3)
    # «статья» есть во всех чанках, а «87» — только в одном: он и первый
    assert hits[0].metadata["article_number"] == "87"
    hits = await bm25.search("ежегодный оплачиваемый отпуск", k=3)
    assert hits[0].metadata["article_number"] == "88"
    # Конфигурация 'simple' не стеммит: «отпуска» ≠ «отпуск». Это сознательная цена
    # (решение № 19) — такие вопросы закрывает векторный поиск, а на этапе 5 гибрид.
    assert await bm25.search("ежегодного отпуска", k=3) == []
    assert await bm25.search("слово-которого-нет", k=3) == []
