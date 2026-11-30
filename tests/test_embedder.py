from docs_assistant.ingestion.embedder import Embedder
from tests.fakes import FakeEncoder


def test_query_and_passage_get_different_e5_prefixes():
    encoder = FakeEncoder()
    embedder = Embedder(model=encoder)

    embedder.embed_query("испытательный срок")
    embedder.embed_passages(["Статья 36. Испытательный срок", "Статья 87"])

    assert encoder.encoded_texts == [
        "query: испытательный срок",
        "passage: Статья 36. Испытательный срок",
        "passage: Статья 87",
    ]


def test_vectors_are_normalized_floats():
    embedder = Embedder(model=FakeEncoder(dim=8))
    [vector] = embedder.embed_passages(["трудовой договор"])
    assert len(vector) == 8
    assert all(isinstance(x, float) for x in vector)
    assert abs(sum(x * x for x in vector) - 1.0) < 1e-6


def test_empty_batch_does_not_touch_model():
    encoder = FakeEncoder()
    assert Embedder(model=encoder).embed_passages([]) == []
    assert encoder.calls == []


def test_model_is_loaded_lazily():
    # Без model= и без обращения к эмбеддингам sentence-transformers не импортируется
    embedder = Embedder("несуществующая/модель")
    assert embedder._model is None
