"""Подделки для тестов: эмбеддинги без модели на 2 ГБ."""

import hashlib
import math
import re


class FakeEncoder:
    """Детерминированный «эмбеддинг»: мешок слов, захешированный в 1024 измерения.

    Тексты с общими словами получаются близкими по косинусу — этого хватает, чтобы
    проверить векторный поиск на настоящем pgvector без настоящей модели.
    Все вызовы запоминаются в `calls`: по ним видно, что и сколько раз кодировали.
    """

    def __init__(self, dim: int = 1024) -> None:
        self.dim = dim
        self.calls: list[list[str]] = []

    def encode(self, sentences: list[str], **kwargs: object) -> list[list[float]]:
        self.calls.append(list(sentences))
        out = []
        for text in sentences:
            vector = [0.0] * self.dim
            # Префикс e5 не должен влиять на «смысл»
            body = re.sub(r"^(query|passage): ", "", text)
            for word in re.findall(r"\w+", body.lower()):
                vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % self.dim] += 1.0
            norm = math.sqrt(sum(x * x for x in vector)) or 1.0
            out.append([x / norm for x in vector])
        return out

    @property
    def encoded_texts(self) -> list[str]:
        return [t for call in self.calls for t in call]


def words(text: str) -> int:
    """Счётчик «токенов» для чанкинга без токенизатора e5."""
    return len(text.split())
