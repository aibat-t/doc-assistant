"""POST /ask — ответ на вопрос по законам РК со ссылками на статьи."""

import logging
from functools import lru_cache
from typing import Annotated

import anthropic
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from docs_assistant.config import get_settings
from docs_assistant.generation.ask import AskService
from docs_assistant.generation.llm_client import LLMConfigError

log = logging.getLogger(__name__)
router = APIRouter(tags=["ask"])

# Лимит длины в модели запроса, а не в коде обработчика: FastAPI сам вернёт 422
# с понятным описанием, а лимит виден в OpenAPI-схеме (/docs)
_MAX_QUESTION = get_settings().ask_max_question_chars


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=_MAX_QUESTION, examples=["Статья 87"])


class CitationOut(BaseModel):
    n: int
    title: str
    article: str | None
    url: str
    snippet: str


class UsageOut(BaseModel):
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int
    cache_creation_input_tokens: int


class AskResponse(BaseModel):
    answer: str
    citations: list[CitationOut]
    model: str
    usage: UsageOut
    cost_usd: float
    latency_ms: int


@lru_cache
def get_ask_service() -> AskService:
    """Один сервис на процесс: модель эмбеддингов (~2 ГБ) и пул соединений создаются один раз.
    Тяжёлые импорты — здесь, чтобы /health не тянул torch."""
    from docs_assistant.generation.llm_client import AnthropicLLMClient
    from docs_assistant.infra.db import get_sessionmaker
    from docs_assistant.ingestion.embedder import Embedder
    from docs_assistant.retrieval.vector import VectorRetriever

    settings = get_settings()
    embedder = Embedder(settings.embedding_model, batch_size=settings.embedding_batch_size)
    return AskService(
        # Режим поиска на этапе 4 — только векторный; гибрид и reranker — этап 5
        VectorRetriever(get_sessionmaker(), embedder),
        AnthropicLLMClient(settings),
        top_k=settings.retrieval_top_k,
        prices=settings.llm_prices_usd_per_mtok,
    )


@router.post("/ask", response_model=AskResponse)
async def ask(
    request: AskRequest, service: Annotated[AskService, Depends(get_ask_service)]
) -> AskResponse:
    try:
        result = await service.ask(request.question)
    except (
        anthropic.APIConnectionError,
        anthropic.RateLimitError,
        anthropic.InternalServerError,
    ) as exc:
        # Временные ошибки LLM (SDK уже исчерпал ретраи): клиенту — 503, можно повторить позже
        log.error("LLM недоступна: %s", exc)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "LLM временно недоступна") from exc
    except anthropic.APIStatusError as exc:
        # 400/401/403/404 — ошибка конфигурации (ключ, модель), повтор не поможет
        log.error("ошибка LLM API %s: %s", exc.status_code, exc.message)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "ошибка обращения к LLM") from exc
    except LLMConfigError as exc:
        log.error("%s", exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "LLM не настроена") from exc
    return AskResponse(
        answer=result.answer,
        citations=[CitationOut(**vars(c)) for c in result.citations],
        model=result.model,
        usage=UsageOut(**vars(result.usage)),
        cost_usd=round(result.cost_usd, 6),
        latency_ms=result.latency_ms,
    )
