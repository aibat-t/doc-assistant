"""Эмбеддинги multilingual-e5-large (локально, sentence-transformers).

Модели семейства e5 обучались с префиксами: вопрос кодируется как `query: …`, а фрагмент
документа — как `passage: …`. Без префиксов качество поиска заметно падает, а с одинаковым
префиксом с обеих сторон модель хуже отличает «вопрос» от «ответа». Поэтому префиксы
добавляет только этот класс, и больше никто.

Векторы нормализуются до длины 1: тогда косинусная близость равна скалярному произведению,
и оператор `<=>` в pgvector даёт корректное расстояние.

Методы синхронные и нагружают CPU (сотни миллисекунд на батч): из async-кода их вызывают
через `asyncio.to_thread`, чтобы не останавливать event loop.
"""

import threading
from typing import Any, Protocol

QUERY_PREFIX = "query: "
PASSAGE_PREFIX = "passage: "


class EncoderModel(Protocol):
    """Часть интерфейса SentenceTransformer, которая нам нужна (в тестах — подделка)."""

    def encode(
        self,
        sentences: list[str],
        *,
        batch_size: int,
        normalize_embeddings: bool,
        convert_to_numpy: bool,
        show_progress_bar: bool,
    ) -> Any: ...


class Embedder:
    def __init__(
        self,
        model_name: str = "intfloat/multilingual-e5-large",
        *,
        batch_size: int = 32,
        model: EncoderModel | None = None,
    ) -> None:
        self.model_name = model_name
        self.batch_size = batch_size
        self._model = model
        self._lock = threading.Lock()

    @property
    def model(self) -> EncoderModel:
        # Модель (~2 ГБ, загрузка 10–20 с) поднимаем при первом обращении, а не при импорте:
        # команда index без изменённых документов её вообще не загружает.
        with self._lock:
            if self._model is None:
                from sentence_transformers import SentenceTransformer

                self._model = SentenceTransformer(self.model_name, device="cpu")
            return self._model

    def _encode(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self.model.encode(
            texts,
            batch_size=self.batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return [list(map(float, v)) for v in vectors]

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        """Эмбеддинги чанков для индекса."""
        return self._encode([PASSAGE_PREFIX + t for t in texts])

    def embed_query(self, text: str) -> list[float]:
        """Эмбеддинг вопроса пользователя."""
        return self._encode([QUERY_PREFIX + text])[0]
