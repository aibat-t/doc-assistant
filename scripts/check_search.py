"""Ручная проверка поиска (критерии этапа 3): топ-5 векторного и BM25 поиска на контрольных
вопросах, время запросов и план выполнения векторного запроса.

    uv run python scripts/check_search.py
    uv run python scripts/check_search.py -q "срок исковой давности" -k 10
    uv run python scripts/check_search.py --out search.txt   # в файл (консоль Windows и кириллица)

Нужны `docker compose up -d --wait` и проиндексированный корпус (`docs-assistant index`).
"""

import argparse
import asyncio
import statistics
import sys
import time
from pathlib import Path
from typing import TextIO

from pgvector import Vector
from sqlalchemy import text

from docs_assistant.config import get_settings
from docs_assistant.infra.db import get_engine, get_sessionmaker
from docs_assistant.ingestion.embedder import Embedder
from docs_assistant.retrieval.bm25 import BM25Retriever
from docs_assistant.retrieval.types import Retriever, ScoredChunk
from docs_assistant.retrieval.vector import VectorRetriever

QUESTIONS = [
    "Сколько дней ежегодного оплачиваемого отпуска положено работнику?",
    "Какой максимальный испытательный срок при приёме на работу?",
    "статья 87 Трудового кодекса",
]


def describe(hit: ScoredChunk) -> str:
    meta = hit.metadata
    article = meta.get("article_number") or "—"
    first_line = hit.text.split("\n", 1)[0]
    return f"{hit.score:7.3f}  ст. {article:<6} {meta.get('lang')}  {first_line[:110]}"


async def timed(retriever: Retriever, query: str, k: int) -> tuple[list[ScoredChunk], float]:
    started = time.perf_counter()
    hits = await retriever.search(query, k)
    return hits, (time.perf_counter() - started) * 1000


async def explain_vector(embedder: Embedder, query: str, k: int, out: TextIO) -> None:
    """План того же запроса, что строит VectorRetriever. Эмбеддинг считается заранее,
    поэтому время в плане — только работа Postgres."""
    vector = Vector(embedder.embed_query(query)).to_text()
    # Форма как в VectorRetriever: top-k по одной таблице chunks, потом JOIN к documents
    sql = text(
        "EXPLAIN (ANALYZE, BUFFERS) "
        "SELECT top.id, 1 - top.distance AS score, d.title FROM ("
        "  SELECT c.id, c.document_id, c.embedding <=> CAST(:q AS vector) AS distance"
        "  FROM chunks c ORDER BY c.embedding <=> CAST(:q AS vector) LIMIT :k"
        ") top JOIN documents d ON d.id = top.document_id ORDER BY top.distance"
    )
    async with get_sessionmaker()() as session:
        # На маленькой таблице (сотни чанков) планировщик честно выбирает полный перебор:
        # он дешевле обхода графа. Второй план — с запретом Seq Scan, чтобы убедиться,
        # что HNSW-индекс для этого запроса вообще применим (на полном корпусе он выберется сам).
        for title, setting in [("как выбрал планировщик", None), ("enable_seqscan=off", "off")]:
            if setting:
                await session.execute(text("SET LOCAL enable_seqscan = off"))
            plan = (await session.execute(sql, {"q": vector, "k": k})).scalars().all()
            print(f"\n=== EXPLAIN ANALYZE векторного поиска: {title} ===", file=out)
            for line in plan:
                # Строка Sort Key / Order By содержит весь вектор — 20 КБ цифр
                print(line if len(line) < 300 else line[:120] + " …]'::vector)", file=out)


async def run(questions: list[str], k: int, out: TextIO) -> None:
    settings = get_settings()
    sessionmaker = get_sessionmaker()
    embedder = Embedder(settings.embedding_model, batch_size=settings.embedding_batch_size)
    retrievers: dict[str, Retriever] = {
        "vector": VectorRetriever(sessionmaker, embedder),
        "bm25": BM25Retriever(sessionmaker),
    }
    # Прогрев: загрузка модели и первое соединение с БД не должны попасть в замеры
    await retrievers["vector"].search("прогрев", 1)

    timings: dict[str, list[float]] = {name: [] for name in retrievers}
    for question in questions:
        print(f"\n### {question}", file=out)
        for name, retriever in retrievers.items():
            hits, ms = await timed(retriever, question, k)
            timings[name].append(ms)
            print(f"-- {name}: {len(hits)} результатов, {ms:.0f} мс", file=out)
            for hit in hits:
                print("   " + describe(hit), file=out)

    # Отдельно время векторного поиска без эмбеддинга вопроса (только БД), 20 повторов
    vector_ms: list[float] = []
    query_vector = embedder.embed_query(questions[0])
    async with sessionmaker() as session:
        for _ in range(20):
            started = time.perf_counter()
            await session.execute(
                text("SELECT id FROM chunks ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k"),
                {"q": Vector(query_vector).to_text(), "k": k},
            )
            vector_ms.append((time.perf_counter() - started) * 1000)

    print("\n=== Время ===", file=out)
    for name, values in timings.items():
        print(
            f"{name}: медиана {statistics.median(values):.0f} мс (весь search)",
            file=out,
        )
    print(
        f"vector, только БД: медиана {statistics.median(vector_ms):.1f} мс, "
        f"максимум {max(vector_ms):.1f} мс (20 запросов)",
        file=out,
    )
    await explain_vector(embedder, questions[0], k, out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-q", "--question", action="append", help="свой вопрос (можно несколько)")
    parser.add_argument("-k", type=int, default=5)
    parser.add_argument("--out", type=Path, help="записать отчёт в файл (UTF-8)")
    args = parser.parse_args()

    out = args.out.open("w", encoding="utf-8") if args.out else sys.stdout
    if out is sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]

    async def main_async() -> None:
        try:
            await run(args.question or QUESTIONS, args.k, out)
        finally:
            await get_engine().dispose()

    asyncio.run(main_async())


if __name__ == "__main__":
    main()
