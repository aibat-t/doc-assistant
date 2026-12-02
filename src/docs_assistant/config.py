"""Настройки приложения. Все значения читаются из переменных окружения или файла .env."""

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Инфраструктура
    database_url: str = "postgresql+asyncpg://rag:rag@localhost:5432/rag"
    rabbitmq_url: str = "amqp://rag:rag@localhost:5672/"
    redis_url: str = "redis://localhost:6379/0"
    index_queue: str = "documents.index"

    # Корпус документов
    sources_path: Path = Path("data/sources.yaml")
    raw_dir: Path = Path("data/raw")
    # Новый adilet.zan.kz — SPA, текст закона в HTML не приходит (его подгружает JS через API
    # с ключом). Старый портал отдаёт готовый HTML, поэтому качаем оттуда. Каноническим URL
    # документа остаётся https://adilet.zan.kz/... — его и показываем в цитатах.
    fetch_base_url: str = "https://old.adilet.zan.kz"
    # Контакт в User-Agent, чтобы администраторы сайта могли связаться (e-mail или URL репозитория)
    fetch_contact: str = ""
    fetch_delay_s: float = 1.0
    # Кодексы весят 1–3 МБ, и старый портал отдаёт их медленно
    fetch_timeout_s: float = 180.0
    fetch_retries: int = 3

    # LLM: основная и резервная модель
    anthropic_api_key: SecretStr = SecretStr("")
    llm_primary_model: str = "claude-sonnet-5-5"
    llm_fallback_model: str = "claude-haiku-5-5"
    # Ответ по 5 фрагментам у Sonnet обычно 5–15 с; 60 с — с запасом на думающую модель
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 3
    # Глубина рассуждения модели. Ответ по готовым фрагментам — не сложная задача:
    # low быстрее и дешевле. Поднимать, только если evals (этап 5) покажут выигрыш.
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    # Потолок длины ответа. Платим за фактически сгенерированные токены, а не за лимит,
    # поэтому лимит не занижаем: обрезанный посреди фразы ответ хуже лишних центов.
    llm_max_tokens: int = 16000
    # Цены USD за 1 млн токенов: (вход, выход, чтение из кэша). Сверять с
    # https://platform.claude.com/docs/en/about-claude/pricing. Запись в кэш = 1,25 × вход.
    llm_prices_usd_per_mtok: dict[str, tuple[float, float, float]] = {
        "claude-sonnet-5-5": (2.00, 10.00, 0.10),
        "claude-haiku-5-5": (0.10, 0.50, 0.01),
        "claude-opus-5-5": (4.00, 20.00, 0.20),
    }
    # Вопрос длиннее — 422: это защита от «вставь сюда весь договор» и от раздувания промпта
    ask_max_question_chars: int = 1000

    # Эмбеддинги (локально, sentence-transformers)
    embedding_model: str = "intfloat/multilingual-e5-large"
    embedding_dim: int = 1024
    embedding_batch_size: int = 32
    # Кэш моделей Hugging Face (~2 ГБ e5-large + токенизатор). Не задан — ~/.cache/huggingface
    hf_home: Path | None = None

    # Чанкинг и поиск
    # Токены e5 на весь чанк вместе с крошками. Окно модели — 512, запас — на «passage: »
    # и служебные токены <s></s>. Перекрытие ~12 % — соседние куски длинной статьи.
    chunk_size_tokens: int = 500
    chunk_overlap_tokens: int = 60
    retrieval_candidates: int = 30
    retrieval_top_k: int = 5
    reranker_model: str = "BAAI/bge-reranker-v2-m3"

    # Кэш
    answer_cache_ttl_s: int = 24 * 3600


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    # pydantic-settings читает .env, но не выгружает его в окружение процесса, а библиотеки
    # Hugging Face смотрят именно в os.environ. Явно заданная переменная окружения важнее.
    if settings.hf_home is not None:
        os.environ.setdefault("HF_HOME", str(settings.hf_home))
    return settings
