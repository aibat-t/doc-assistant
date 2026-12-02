"""Командная строка проекта: docs-assistant api | fetch | register | index | ask."""

import argparse
import asyncio
import logging
import sys
from collections import Counter
from pathlib import Path

from docs_assistant.config import get_settings
from docs_assistant.ingestion.sources import Source, load_sources


def _select(sources: list[Source], only: list[str] | None) -> list[Source]:
    if not only:
        return sources
    wanted = set(only)
    return [s for s in sources if s.external_id in wanted]


async def _fetch(sources_path: Path, only: list[str] | None, force: bool) -> int:
    from docs_assistant.ingestion.fetch_adilet import FetchStatus, fetch_all

    settings = get_settings()
    if not settings.fetch_contact:
        logging.warning("FETCH_CONTACT не задан в .env: в User-Agent не будет контакта")
    sources = _select(load_sources(sources_path), only)
    results = await fetch_all(sources, settings, force=force)
    counts = Counter(r.status for r in results)
    print(", ".join(f"{status}: {n}" for status, n in sorted(counts.items())))
    for r in results:
        if r.status in (FetchStatus.failed, FetchStatus.repealed):
            print(f"  {r.status}: {r.source.url} — {r.error}")
    return 1 if counts[FetchStatus.failed] else 0


async def _register(sources_path: Path, only: list[str] | None) -> int:
    from docs_assistant.infra.db import get_engine, get_sessionmaker
    from docs_assistant.ingestion.indexer import register_sources

    settings = get_settings()
    try:
        counts = await register_sources(
            get_sessionmaker(), _select(load_sources(sources_path), only), settings.raw_dir
        )
    finally:
        await get_engine().dispose()
    print(", ".join(f"{action}: {n}" for action, n in sorted(counts.items())) or "нет документов")
    return 1 if counts["failed"] else 0


async def _index(sources_path: Path, only: list[str] | None, force: bool) -> int:
    from docs_assistant.infra.db import get_engine, get_sessionmaker
    from docs_assistant.ingestion.chunking import e5_token_counter
    from docs_assistant.ingestion.embedder import Embedder
    from docs_assistant.ingestion.indexer import Indexer, index_corpus

    settings = get_settings()
    indexer = Indexer(
        # Модель загрузится только при первом эмбеддинге: без изменений index её не трогает
        embedder=Embedder(settings.embedding_model, batch_size=settings.embedding_batch_size),
        count=e5_token_counter(settings.embedding_model),
        max_tokens=settings.chunk_size_tokens,
        overlap_tokens=settings.chunk_overlap_tokens,
    )
    try:
        report = await index_corpus(
            get_sessionmaker(),
            indexer,
            _select(load_sources(sources_path), only),
            settings.raw_dir,
            force=force,
        )
    finally:
        await get_engine().dispose()
    registered = ", ".join(f"{a}: {n}" for a, n in sorted(report.registered.items()))
    chunks = sum(r.chunks for r in report.indexed)
    print(
        f"register — {registered or 'нет документов'}\n"
        f"index — проиндексировано {len(report.indexed)} ({chunks} чанков), "
        f"пропущено без изменений {report.skipped}, ошибок {len(report.failed)}, "
        f"за {report.seconds:.0f} с"
    )
    for url, error in report.failed:
        print(f"  failed: {url} — {error}")
    return 1 if report.failed or report.registered["failed"] else 0


async def _ask(question: str) -> int:
    from docs_assistant.api.ask import get_ask_service
    from docs_assistant.infra.db import get_engine

    settings = get_settings()
    if len(question) > settings.ask_max_question_chars:
        print(f"вопрос длиннее {settings.ask_max_question_chars} символов", file=sys.stderr)
        return 2
    import anthropic

    from docs_assistant.generation.llm_client import LLMConfigError

    try:
        result = await get_ask_service().ask(question)
    except LLMConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    except anthropic.APIError as exc:
        print(f"ошибка LLM API: {exc}", file=sys.stderr)
        return 1
    finally:
        await get_engine().dispose()
    print(result.answer)
    if result.citations:
        print("\nИсточники:")
        for c in result.citations:
            print(f"  [{c.n}] {c.title} — {c.article or 'без статьи'}\n      {c.url}")
    u = result.usage
    print(
        f"\n{result.model} · вход {u.input_tokens} / выход {u.output_tokens} токенов · "
        f"${result.cost_usd:.4f} · {result.latency_ms} мс"
    )
    return 0


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # httpx на уровне INFO логирует каждый запрос — дублирует наш прогресс
    logging.getLogger("httpx").setLevel(logging.WARNING)

    parser = argparse.ArgumentParser(prog="docs-assistant")
    sub = parser.add_subparsers(dest="command", required=True)

    api = sub.add_parser("api", help="запустить HTTP API")
    api.add_argument("--host", default="0.0.0.0")
    api.add_argument("--port", type=int, default=8000)
    api.add_argument("--reload", action="store_true")

    default_sources = get_settings().sources_path
    for name, help_text in [
        ("fetch", "скачать документы из sources.yaml в data/raw"),
        ("register", "зарегистрировать скачанные документы в БД"),
        ("index", "зарегистрировать и проиндексировать новые и изменённые документы"),
    ]:
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--sources", type=Path, default=default_sources)
        cmd.add_argument("--only", nargs="+", metavar="EXTERNAL_ID", help="только эти коды")
        if name == "fetch":
            cmd.add_argument("--force", action="store_true", help="перекачать существующие файлы")
        if name == "index":
            cmd.add_argument("--force", action="store_true", help="переиндексировать всё")

    ask_cmd = sub.add_parser("ask", help="задать вопрос (поиск + LLM), ответ со ссылками")
    ask_cmd.add_argument("question")

    args = parser.parse_args()
    if args.command == "api":
        import uvicorn

        uvicorn.run(
            "docs_assistant.api.main:app", host=args.host, port=args.port, reload=args.reload
        )
    elif args.command == "fetch":
        sys.exit(asyncio.run(_fetch(args.sources, args.only, args.force)))
    elif args.command == "register":
        sys.exit(asyncio.run(_register(args.sources, args.only)))
    elif args.command == "ask":
        # Консоль Windows по умолчанию не в UTF-8: казахские буквы превратились бы в «?»
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        sys.exit(asyncio.run(_ask(args.question)))
    elif args.command == "index":
        sys.exit(asyncio.run(_index(args.sources, args.only, args.force)))


if __name__ == "__main__":
    main()
