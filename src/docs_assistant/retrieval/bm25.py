"""Полнотекстовый поиск Postgres (ts_rank_cd) — «BM25-часть» гибридного поиска.

Строго говоря, ts_rank_cd — не BM25 (нет поправки на длину документа и IDF), но роль та же:
точное совпадение слов. Он находит «статья 87» и редкие термины, которые эмбеддинг размывает.

Слова запроса соединяются через ИЛИ: вопрос на естественном языке («сколько дней
ежегодного отпуска») почти никогда не встречается в статье целиком, и с И результатов
не было бы. Чанки, где совпало больше слов и они стоят ближе друг к другу, получают
больший ранг.

Явная ссылка на статью («статья 87», «ст. 87», «87-бап») — не поиск по смыслу, а адрес.
По словам её не найти: «статья» есть в каждом чанке, а «87» тонет среди длинных статей,
где много раз встречаются «трудового» и «кодекса». Поэтому чанки статьи с таким номером
(по метаданным, а не по тексту) идут первыми, остальные — по рангу.
"""

import re

from sqlalchemy import case, func
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docs_assistant.models import DocumentChunk
from docs_assistant.retrieval.types import ScoredChunk, base_select, to_scored

_WORD = re.compile(r"\w+")
# «статья 87», «статьи 87-1», «ст. 87», «ст.87» (ru) и «87-бап», «87 бап» (kk)
_ARTICLE_REF = re.compile(
    r"(?:\bстать[яиеюёй]\w*|\bст\.)\s*(\d+(?:-\d+)*)|\b(\d+(?:-\d+)*)\s*-?\s*бап",
    re.IGNORECASE,
)


def article_refs(query: str) -> list[str]:
    """Номера статей, на которые явно ссылается запрос."""
    return list(dict.fromkeys(a or b for a, b in _ARTICLE_REF.findall(query)))


def or_query(query: str) -> str:
    """Запрос для websearch_to_tsquery со словами через OR.

    Берём только слова: кавычки, минус и OR в пользовательском тексте websearch_to_tsquery
    понимает как операторы, а нам нужен простой поиск по словам.
    """
    words = [w.lower() for w in _WORD.findall(query)]
    # Убираем повторы, сохраняя порядок; «or» как слово запроса превратилось бы в оператор
    unique = [w for w in dict.fromkeys(words) if w != "or"]
    return " or ".join(unique)


class BM25Retriever:
    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self.sessionmaker = sessionmaker

    async def search(self, query: str, k: int) -> list[ScoredChunk]:
        q = or_query(query)
        if not q:
            return []
        # 'simple' — та же конфигурация, что в колонке tsv: иначе слова запроса и документа
        # нормализовались бы по-разному и не совпадали
        tsquery = func.websearch_to_tsquery("simple", q)
        rank = func.ts_rank_cd(DocumentChunk.tsv, tsquery)
        refs = article_refs(query)
        if refs:
            # +1 к рангу для статьи из ссылки: ts_rank_cd здесь < 1 почти всегда, но порядок
            # задаёт order_by, а score нужен только для отладки (RRF на этапе 5 смотрит на ранги)
            boost = case((DocumentChunk.metadata_["article_number"].astext.in_(refs), 1), else_=0)
            score = rank + boost
            order = [boost.desc(), rank.desc()]
        else:
            score, order = rank, [rank.desc()]
        stmt = (
            base_select(score)
            .where(DocumentChunk.tsv.bool_op("@@")(tsquery))
            .order_by(*order)
            .limit(k)
        )
        async with self.sessionmaker() as session:
            rows = (await session.execute(stmt)).all()
        return [to_scored(r) for r in rows]
