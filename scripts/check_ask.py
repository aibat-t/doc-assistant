"""Ручная проверка /ask (критерии этапа 4): 10 вопросов по Трудовому кодексу и вопрос вне
корпуса. Для каждого — ответ, цитаты и попала ли нужная статья в цитаты.

    uv run python scripts/check_ask.py --out ask.txt

Нужны docker compose, проиндексированный Трудовой кодекс и ANTHROPIC_API_KEY в .env.
Стоимость прогона — несколько центов (11 вызовов Sonnet, ~3 тыс. токенов на вызов).
Ожидаемые статьи — подсказка для проверки глазами, а не эталон: эталоны появятся на этапе 5.
"""

import argparse
import asyncio
import sys
from pathlib import Path

from docs_assistant.api.ask import get_ask_service
from docs_assistant.generation.prompts.answer import NO_ANSWER_KK, NO_ANSWER_RU
from docs_assistant.infra.db import get_engine

# (вопрос, номера статей, на которые ответ должен сослаться; пустой список — ждём отказ)
QUESTIONS: list[tuple[str, list[str]]] = [
    ("Сколько дней ежегодного оплачиваемого отпуска положено работнику?", ["88"]),
    ("Какой максимальный испытательный срок при приёме на работу?", ["36"]),
    ("Какие виды отпусков предусмотрены Трудовым кодексом?", ["87"]),
    ("Какова нормальная продолжительность рабочего времени в неделю?", ["68"]),
    ("Сколько часов сверхурочной работы допускается в год?", ["78"]),
    ("Как оплачивается сверхурочная работа?", ["108"]),
    ("Какие дисциплинарные взыскания может применить работодатель?", ["64"]),
    ("За сколько дней работник должен предупредить работодателя об увольнении?", ["56"]),
    ("Можно ли уволить работника во время его отпуска?", ["54"]),
    ("Еңбек шартын тараптардың келісімі бойынша қалай бұзуға болады?", ["50"]),
    ("Какая погода в Астане?", []),
]


async def run(out) -> None:
    service = get_ask_service()
    hits = refusals_ok = total_cost = 0.0
    for question, expected in QUESTIONS:
        result = await service.ask(question)
        cited = {
            c.article.split(".")[0].removeprefix("Статья ").removesuffix("-бап")
            for c in result.citations
            if c.article
        }
        if expected:
            ok = bool(cited & set(expected))
            hits += ok
        else:
            ok = result.answer in (NO_ANSWER_RU, NO_ANSWER_KK) and not result.citations
            refusals_ok += ok
        total_cost += result.cost_usd
        print(f"\n### {'OK' if ok else '??'}  {question}", file=out)
        print(f"ожидалась статья: {', '.join(expected) or 'отказ'}", file=out)
        print(result.answer, file=out)
        for c in result.citations:
            print(f"  [{c.n}] {c.title} — {c.article}", file=out)
        print(
            f"  {result.model}, {result.usage.input_tokens}/{result.usage.output_tokens} ток., "
            f"${result.cost_usd:.4f}, {result.latency_ms} мс",
            file=out,
        )
    answerable = sum(1 for _, e in QUESTIONS if e)
    print(
        f"\n=== Нужная статья в цитатах: {hits:.0f} из {answerable}; "
        f"корректных отказов: {refusals_ok:.0f} из {len(QUESTIONS) - answerable}; "
        f"всего ${total_cost:.4f}",
        file=out,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="записать отчёт в файл (UTF-8)")
    args = parser.parse_args()
    out = args.out.open("w", encoding="utf-8") if args.out else sys.stdout
    if out is sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]

    async def main_async() -> None:
        try:
            await run(out)
        finally:
            await get_engine().dispose()

    asyncio.run(main_async())


if __name__ == "__main__":
    main()
