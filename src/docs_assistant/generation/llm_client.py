"""Тонкая обёртка над Anthropic Messages API.

Остальной код зависит от протокола `LLMClient`, а не от SDK: на уровне 2.3 вместо
`AnthropicLLMClient` подставится LLMGateway (кэш, резервная модель), а в тестах — подделка.

Ретраи (429, 5xx, сеть) и таймаут делает сам SDK — параметры из настроек.
"""

import logging
from dataclasses import dataclass
from typing import Protocol

import anthropic

from docs_assistant.config import Settings

log = logging.getLogger(__name__)

# Серверный резерв на случай отказа модели по соображениям безопасности
# (stop_reason="refusal"): API сам повторит запрос на подходящей модели в том же вызове.
# Это не fallback уровня 2.3 (резервная модель при ошибках и лимитах) — только отказы.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass(frozen=True)
class LLMUsage:
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str  # какая модель фактически ответила (с серверным резервом может отличаться)
    stop_reason: str | None  # end_turn | max_tokens | refusal | …
    usage: LLMUsage


class LLMConfigError(RuntimeError):
    """LLM не настроена (нет ключа API) — повтор запроса не поможет."""


class LLMClient(Protocol):
    async def complete(self, *, system: str, user: str) -> LLMResponse: ...


def cost_usd(usage: LLMUsage, model: str, prices: dict[str, tuple[float, float, float]]) -> float:
    """Стоимость вызова по таблице цен из настроек. Неизвестная модель — 0 и предупреждение."""
    if model not in prices:
        log.warning("нет цены для модели %s в LLM_PRICES_USD_PER_MTOK", model)
        return 0.0
    price_in, price_out, price_cache_read = prices[model]
    return (
        usage.input_tokens * price_in
        + usage.cache_creation_input_tokens * price_in * 1.25
        + usage.cache_read_input_tokens * price_cache_read
        + usage.output_tokens * price_out
    ) / 1_000_000


class AnthropicLLMClient:
    def __init__(self, settings: Settings, client: anthropic.AsyncAnthropic | None = None) -> None:
        self.model = settings.llm_primary_model
        self.effort = settings.llm_effort
        self.max_tokens = settings.llm_max_tokens
        key = settings.anthropic_api_key.get_secret_value()
        # Пустой ключ в .env → None: тогда SDK сам ищет ANTHROPIC_API_KEY в окружении
        self.client = client or anthropic.AsyncAnthropic(
            api_key=key or None,
            timeout=settings.llm_timeout_s,
            max_retries=settings.llm_max_retries,
        )

    async def complete(self, *, system: str, user: str) -> LLMResponse:
        try:
            response = await self.client.beta.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=system,
                messages=[{"role": "user", "content": user}],
                # Параметр thinking не передаём: на Sonnet 5.5 адаптивное мышление включено
                # по умолчанию, а его глубину задаёт effort
                output_config={"effort": self.effort},
                betas=[_FALLBACK_BETA],
                fallbacks="default",
            )
        except TypeError as exc:
            # Без ключа SDK падает не при создании клиента, а при первом запросе, и не своим
            # типом ошибки, а TypeError «Could not resolve authentication method»
            if "authentication" not in str(exc):
                raise
            raise LLMConfigError(
                "не задан ключ Anthropic API: впишите ANTHROPIC_API_KEY в .env"
            ) from exc
        # content — список блоков (thinking, text, fallback…): берём только текст
        text = "".join(block.text for block in response.content if block.type == "text")
        if response.stop_reason == "refusal":
            log.warning("модель отказалась отвечать: %s", response.stop_details)
        elif response.stop_reason == "max_tokens":
            log.warning("ответ обрезан по max_tokens=%d", self.max_tokens)
        u = response.usage
        return LLMResponse(
            text=text,
            model=response.model,
            stop_reason=response.stop_reason,
            usage=LLMUsage(
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read_input_tokens=u.cache_read_input_tokens or 0,
                cache_creation_input_tokens=u.cache_creation_input_tokens or 0,
            ),
        )
