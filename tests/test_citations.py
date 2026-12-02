import logging
import uuid

import pytest

from docs_assistant.generation.citations import SNIPPET_CHARS, extract_citations
from docs_assistant.retrieval.types import ScoredChunk

URL = "https://adilet.zan.kz/rus/docs/K1500000414"
TITLE = "Трудовой кодекс Республики Казахстан"


def chunk(article: str, heading: str, body: str) -> ScoredChunk:
    return ScoredChunk(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        text=f"{TITLE} > Глава 7. ВРЕМЯ ОТДЫХА > {heading}\n{body}",
        metadata={"article_number": article, "section_path": ["Глава 7. ВРЕМЯ ОТДЫХА", heading]},
        score=0.9,
        document_title=TITLE,
        source_url=URL,
    )


SOURCES = [
    chunk("88", "Статья 88. Продолжительность отпуска", "Отпуск — 24 календарных дня."),
    chunk("36", "Статья 36. Испытательный срок", "Не более трех месяцев."),
    chunk("87", "Статья 87. Виды отпусков", "Работникам предоставляются отпуска."),
]


def test_valid_references_become_citations_in_order_of_first_use():
    answer, citations = extract_citations("Отпуск — 24 дня [1]. Срок — 3 месяца [2].", SOURCES)

    assert answer == "Отпуск — 24 дня [1]. Срок — 3 месяца [2]."
    assert [c.n for c in citations] == [1, 2]
    first = citations[0]
    assert first.title == TITLE
    assert first.article == "Статья 88. Продолжительность отпуска"
    assert first.url == URL
    # В сниппете — текст нормы без строки крошек
    assert first.snippet == "Отпуск — 24 календарных дня."


def test_order_follows_first_mention_not_number():
    _, citations = extract_citations("Сначала [3], потом [1], снова [3].", SOURCES)
    assert [c.n for c in citations] == [3, 1]


def test_repeated_references_give_one_citation():
    answer, citations = extract_citations("А [1]. Б [1][1]. В [1, 1].", SOURCES)
    assert [c.n for c in citations] == [1]
    assert answer == "А [1]. Б [1][1]. В [1]."


def test_invalid_references_are_removed_and_logged(caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.WARNING):
        answer, citations = extract_citations("Отпуск — 24 дня [7]. Срок [0], см. [2].", SOURCES)

    assert answer == "Отпуск — 24 дня. Срок, см. [2]."
    assert [c.n for c in citations] == [2]
    assert "[7, 0]" in caplog.text


def test_mixed_valid_and_invalid_in_one_bracket():
    answer, citations = extract_citations("Норма [1, 9, 3].", SOURCES)
    assert answer == "Норма [1][3]."
    assert [c.n for c in citations] == [1, 3]


def test_no_references_no_citations():
    answer, citations = extract_citations("В предоставленных документах ответа нет.", SOURCES)
    assert answer == "В предоставленных документах ответа нет."
    assert citations == []


def test_long_snippet_is_cut_on_word_boundary():
    long_chunk = chunk("1", "Статья 1. Понятия", "слово " * 200)
    _, [citation] = extract_citations("[1]", [long_chunk])
    assert len(citation.snippet) <= SNIPPET_CHARS + 1
    assert citation.snippet.endswith("слово…")


def test_chunk_without_article_has_no_article_label():
    preamble = ScoredChunk(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        text=f"{TITLE}\nНастоящий Кодекс регулирует трудовые отношения.",
        metadata={"article_number": None, "section_path": []},
        score=0.5,
        document_title=TITLE,
        source_url=URL,
    )
    _, [citation] = extract_citations("Преамбула [1].", [preamble])
    assert citation.article is None
