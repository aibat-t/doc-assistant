import pytest

from docs_assistant.retrieval.bm25 import article_refs, or_query


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("сколько дней ежегодного отпуска", "сколько or дней or ежегодного or отпуска"),
        ("Статья 87?", "статья or 87"),
        # Операторы websearch (кавычки, минус, OR) превращаются в обычные слова
        (
            '"трудовой договор" -расторжение OR отпуск',
            "трудовой or договор or расторжение or отпуск",
        ),
        ("отпуск, отпуск и ОТПУСК", "отпуск or и"),
        ("87-бап", "87 or бап"),
        ("?!", ""),
    ],
)
def test_or_query(query: str, expected: str):
    assert or_query(query) == expected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("статья 87 Трудового кодекса", ["87"]),
        ("что говорит Статья 87-1?", ["87-1"]),
        ("ст. 36 и статьи 87", ["36", "87"]),
        ("ст.88", ["88"]),
        ("87-бап не туралы", ["87"]),
        ("87 бап", ["87"]),
        ("отпуск 24 дня", []),  # число без «статья» — не ссылка
        ("постановление 87", []),
    ],
)
def test_article_refs(query: str, expected: list[str]):
    assert article_refs(query) == expected
