"""Ссылки [n] в ответе модели → список цитат.

Модель может сослаться на фрагмент, которого не было (галлюцинация номера), или
записать ссылку по-разному: [1], [1][3], [1, 3]. Здесь мы оставляем в тексте только
существующие номера, а из них собираем цитаты в порядке первого упоминания.
Несуществующие ссылки удаляются из текста и логируются — это сигнал о качестве ответа.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from docs_assistant.generation.prompts.answer import article_label
from docs_assistant.retrieval.types import ScoredChunk

log = logging.getLogger(__name__)

# [1], [12], [1, 3], [1,3] — номера через запятую внутри одних скобок
_REF = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
# Пробел, оставшийся перед знаком препинания после удаления ссылки: «срок [9].» → «срок .»
_SPACE_BEFORE_PUNCT = re.compile(r"[ \t]+([.,;:!?)])")
_DOUBLE_SPACE = re.compile(r"[ \t]{2,}")

SNIPPET_CHARS = 300


@dataclass(frozen=True)
class Citation:
    n: int
    title: str
    article: str | None
    url: str
    snippet: str


def _snippet(chunk: ScoredChunk) -> str:
    # Первая строка чанка — крошки («Трудовой кодекс … > Статья 88. …»): они уже есть
    # в title и article, в сниппете показываем сам текст нормы
    body = chunk.text.split("\n", 1)[-1].strip()
    if len(body) <= SNIPPET_CHARS:
        return body
    return body[:SNIPPET_CHARS].rsplit(" ", 1)[0] + "…"


def extract_citations(answer: str, sources: Sequence[ScoredChunk]) -> tuple[str, list[Citation]]:
    """Вернуть (очищенный ответ, цитаты). Номер n соответствует sources[n - 1]."""
    used: list[int] = []
    invalid: list[int] = []

    def keep_valid(match: re.Match[str]) -> str:
        numbers = [int(x) for x in match.group(1).split(",")]
        valid = [n for n in numbers if 1 <= n <= len(sources)]
        invalid.extend(n for n in numbers if n not in valid)
        for n in valid:
            if n not in used:
                used.append(n)
        # Повторы внутри одних скобок («[1, 1]») схлопываем
        unique = list(dict.fromkeys(valid))
        return "".join(f"[{n}]" for n in unique)

    cleaned = _REF.sub(keep_valid, answer)
    if invalid:
        log.warning(
            "ответ ссылается на несуществующие фрагменты %s (всего %d)", invalid, len(sources)
        )
        cleaned = _DOUBLE_SPACE.sub(" ", _SPACE_BEFORE_PUNCT.sub(r"\1", cleaned))

    citations = [
        Citation(
            n=n,
            title=sources[n - 1].document_title,
            article=article_label(sources[n - 1]),
            url=sources[n - 1].source_url,
            snippet=_snippet(sources[n - 1]),
        )
        for n in used
    ]
    return cleaned.strip(), citations
