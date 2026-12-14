import asyncio
import json

import pytest

from backend.generation import grounded_answer
from backend.rag import INSUFFICIENT, UNCONFIRMED, citations, verify_block
from conftest import MockProvider, new, pdf, upload


def fragments():
    return [
        {
            "number": 1,
            "page_number": 4,
            "document_name": "Конспект",
            "excerpt": "Отражённый свет проходит через фильтр.",
        },
        {
            "number": 2,
            "page_number": 9,
            "document_name": "Конспект",
            "excerpt": "Объектив фокусирует изображение на матрице.",
        },
    ]


@pytest.mark.parametrize("marks", ["[1, 2]", "[1,2]", "[ 1 ; 2 ]", "[1][2]"])
def test_grouped_markers(marks):
    raw = "1. Фильтрация и фокусировка " + marks
    assert citations(raw, fragments()) == (raw, fragments())


@pytest.mark.parametrize(
    "raw",
    [
        "Пример `buffer[1]`",
        "~~~python\na[1]\n~~~",
        "Утверждение [1, 17]",
        "См. страницу 4",
        "Ответ [999999999999]",
    ],
)
def test_reject_unverified_sources(raw):
    assert citations(raw, fragments()) == (UNCONFIRMED, [])


def test_evidence_belongs_to_actual_chunk():
    hits = fragments()
    block = {
        "markdown": "Свет проходит через фильтр.",
        "evidence": [{"number": 2, "quote": "Отражённый свет"}],
    }
    assert verify_block(block, hits) == ("Свет проходит через фильтр. [1]", {1})
    for quote in ["Вымышленная выдержка", ""]:
        block["evidence"][0]["quote"] = quote
        with pytest.raises(ValueError):
            verify_block(block, hits)
    block["evidence"] = []
    with pytest.raises(ValueError):
        verify_block(block, hits)


def test_stream_repair_and_sanitized_history(client):
    prompts = []

    class Model(MockProvider):
        async def grounded(self, prompt):
            prompts.append(prompt)
            if len(prompts) == 1:
                yield "Сырая копия, с. 4"
            else:
                yield json.dumps(
                    {
                        "blocks": [
                            {
                                "markdown": "- **Свет** [1] <script>x()</script>",
                                "evidence": [{"number": 1, "quote": "Light passes"}],
                            }
                        ]
                    }
                )

    client.app.state.provider = Model
    chat = new(client)
    assert (
        upload(client, chat, pdf("Light passes through the filter")).status_code == 201
    )
    root = f"/api/chats/{chat}/messages"
    events = [
        json.loads(line)
        for line in client.post(
            root, json={"content": "Как проходит свет?"}
        ).text.splitlines()
    ]
    assert len(prompts) == 2 and prompts[0][1] == prompts[1][1]
    assert events[0] == {"phase": "repair"}
    assert "Сырая копия" not in str(events)
    msg = client.get(root).json()[-1]
    assert msg["html"] == events[-2]["html"]
    assert "<strong>Свет</strong>" in msg["html"] and "<ul>" in msg["html"]
    assert "<script>" not in msg["html"] and msg["sources"][0]["number"] == 1


@pytest.mark.parametrize(
    "first,expected,calls",
    [('{"blocks":[]}', INSUFFICIENT, 1), ("Неизвестный источник [95]", UNCONFIRMED, 2)],
)
def test_retry_bound_and_abstention(first, expected, calls):
    class Model(MockProvider):
        count = 0

        async def grounded(self, prompt):
            self.count += 1
            yield first

    model = Model()

    async def collect():
        return [
            event
            async for event in grounded_answer(model, "Вопрос", [], fragments(), 6000)
        ]

    events = asyncio.run(collect())
    assert events[-1] == ("final", expected, [])
    assert model.count == calls


def test_preview_uses_same_markdown_as_final(client):
    class Model(MockProvider):
        async def grounded(self, prompt):
            block = {
                "markdown": "- **Первое**",
                "evidence": [{"number": 1, "quote": "Text"}],
            }
            yield '{"blocks":[' + json.dumps(block)
            block["markdown"] = "- Второе"
            yield "," + json.dumps(block) + "]}"

    client.app.state.provider = Model
    chat = new(client)
    upload(client, chat, pdf("Text"))
    root = f"/api/chats/{chat}/messages"
    events = [
        json.loads(line)
        for line in client.post(root, json={"content": "Перечисли"}).text.splitlines()
    ]
    assert (
        events[0]["phase"] == "preview"
        and "<strong>Первое</strong>" in events[0]["html"]
    )
    assert events[-2]["html"] == client.get(root).json()[-1]["html"]


def test_neighbor_recovery_and_explicit_threshold(client):
    chat = new(client)
    search = client.app.state.search
    # Три фрагмента на двух страницах. Только первый попадает в чистый top-1.
    doc = {"chat_id": chat, "id": "d", "original_name": "Example"}
    first = " ".join("alpha" for _ in range(32)) + " continuation"
    search.index(doc, [first, "unrelated"])
    # У запроса с детерминированными тестовыми векторами могут быть ничьи.
    # Сделаем вектор определённого фрагмента точным совпадением запроса.
    for index, vector in enumerate(([1.0, 0.0, 0.0], [0.8, 0.6, 0.0], [0.0, 0.0, 1.0])):
        search.collection.update(ids=[f"d-{index}"], embeddings=[vector])
    hits = search.retrieve(chat, "alpha", 1, include_neighbors=True)
    assert [h["ordinal"] for h in hits] == [0, 1]
    assert all(h["page_number"] == 1 for h in hits)
    search.config.min_similarity = 0.9
    assert [
        h["ordinal"] for h in search.retrieve(chat, "alpha", 1, include_neighbors=True)
    ] == [0]


def test_pdf_typography_and_exact_word_boundaries():
    hits = [{"number": 1, "excerpt": "Box-\n фильтр обрабатывает соседей (лекция 4)."}]
    block = {
        "markdown": "Используется окно.",
        "evidence": [{"number": 1, "quote": "Box-фильтр обрабатывает соседей."}],
    }
    assert verify_block(block, hits)[1] == {1}
    block["evidence"][0]["quote"] = "фильтр обрабатывает сосед"
    with pytest.raises(ValueError):
        verify_block(block, hits)


def test_failed_repair_retains_previous_answer_on_regeneration(client):
    chat = new(client)
    upload(client, chat, pdf("Grounded fact"))
    root = f"/api/chats/{chat}"
    client.post(root + "/messages", json={"content": "Вопрос"})
    before = client.get(root + "/messages").json()
    assert before[-1]["sources"]

    class Broken(MockProvider):
        async def grounded(self, prompt):
            yield '{"blocks":[{"markdown":"Ответ [77]","evidence":[]}]}'

    client.app.state.provider = Broken
    response = client.post(root + "/regenerate")
    assert json.loads(response.text.splitlines()[-1])["status"] == "error"
    assert client.get(root + "/messages").json() == before
