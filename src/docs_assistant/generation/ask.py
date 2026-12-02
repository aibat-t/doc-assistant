"""Пайплайн ответа на вопрос: поиск → промпт с фрагментами → LLM → цитаты.

Шаги RAG написаны явно, без фреймворков: каждый виден в логах и замерах.
"""

import logging
import time
from dataclasses import dataclass

from docs_assistant.generation.citations import Citation, extract_citations
from docs_assistant.generation.llm_client import LLMClient, LLMUsage, cost_usd
from docs_assistant.generation.prompts.answer import (
    NO_ANSWER_RU,
    SYSTEM_PROMPT,
    build_user_message,
)
from docs_assistant.retrieval.types import Retriever

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AskResult:
    answer: str
    citations: list[Citation]
    usage: LLMUsage
    model: str
    cost_usd: float
    latency_ms: int


class AskService:
    def __init__(
        self,
        retriever: Retriever,
        llm: LLMClient,
        *,
        top_k: int,
        prices: dict[str, tuple[float, float, float]],
    ) -> None:
        self.retriever = retriever
        self.llm = llm
        self.top_k = top_k
        self.prices = prices

    async def ask(self, question: str) -> AskResult:
        started = time.perf_counter()
        chunks = await self.retriever.search(question, self.top_k)
        retrieved = time.perf_counter()

        if not chunks:
            # Индекс пуст — LLM без фрагментов всё равно должна была бы отказать, не платим за это
            log.warning("поиск ничего не нашёл, LLM не вызываем")
            return AskResult(NO_ANSWER_RU, [], LLMUsage(0, 0), "", 0.0, _ms(started))

        response = await self.llm.complete(
            system=SYSTEM_PROMPT, user=build_user_message(question, chunks)
        )
        answer, citations = extract_citations(response.text, chunks)
        if response.stop_reason == "refusal" or not answer:
            answer = NO_ANSWER_RU

        result = AskResult(
            answer=answer,
            citations=citations,
            usage=response.usage,
            model=response.model,
            cost_usd=cost_usd(response.usage, response.model, self.prices),
            latency_ms=_ms(started),
        )
        # Одна строка на запрос: чем отвечали, сколько стоило и где ушло время
        log.info(
            "ask: фрагм. %d, цитат %d, %s, ток. %d/%d, $%.4f, поиск %d мс, всего %d мс",
            len(chunks),
            len(citations),
            result.model,
            result.usage.input_tokens,
            result.usage.output_tokens,
            result.cost_usd,
            round((retrieved - started) * 1000),
            result.latency_ms,
        )
        return result


def _ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
