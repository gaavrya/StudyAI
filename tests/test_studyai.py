import json

import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.rag import SYSTEM, build_prompt, citations, render, search_query
from backend.search import extract_pages, split_page
from conftest import MockProvider, Tokenizer, new, pdf, upload


def test_pdf_and_windows(tmp_path):
    path = tmp_path / "source.pdf"
    path.write_bytes(pdf("first page", "another page"))
    assert extract_pages(path) == ["first page", "another page"]
    assert list(split_page("a b c d e f", Tokenizer(), 4, 2)) == ["a b c d", "c d e f"]


@pytest.mark.parametrize(
    "content,status",
    [
        (b"", 415),
        (b"%PDF-broken", 422),
        (pdf(""), 422),
        (pdf("secret", password="abc"), 422),
    ],
)
def test_invalid_upload(client, content, status):
    chat = new(client)
    assert upload(client, chat, content).status_code == status
    assert client.get(f"/api/chats/{chat}/documents").json() == []
    assert not list(client.app.state.config.upload_path.iterdir())


def test_prompt_and_sources():
    hits = [dict(document_name="Doc", page_number=2, excerpt="text\n" * 5000)]
    prompt, accepted = build_prompt("Вопрос", [], hits, 6000)
    assert sum(len(m["content"]) for m in prompt) <= 6000
    assert prompt[0]["content"] == SYSTEM
    assert json.loads(prompt[1]["content"])["sources"][0]["page"] == 2
    assert citations("Да [1][35]", accepted)[1] == []
    assert citations("Да", accepted)[1] == []
    assert "предыдущий" in search_query(
        "А почему?", [dict(role="user", content="предыдущий")]
    )
    assert "<script" not in render("<script>bad()</script>")
    assert "<table>" in render("|a|b|\n|---|---|\n|1|2|")


def test_complete_session(client, cfg):
    a, b = new(client), new(client)
    root = f"/api/chats/{a}"
    document = pdf("Alpha", "Beta")
    result = upload(client, a, document, "../../Notes.pdf")
    assert result.status_code == 201, result.text
    d = result.json()
    assert (
        d["original_name"] == "Notes.pdf"
        and d["page_count"] == 2
        and d["chunk_count"] == 2
    )
    assert upload(client, a, document).status_code == 409
    assert upload(client, b, document).status_code == 201
    assert client.get(root + "/documents").json() == [d]
    assert client.get("/api/documents/" + d["id"] + "/file").content == document
    hits = client.app.state.search.retrieve(a, "Alpha", 5)
    assert {h["document_id"] for h in hits} == {d["id"]}
    assert {h["page_number"] for h in hits} == {1, 2}
    result = client.post(root + "/messages", json={"content": "О чём документ?"})
    assert result.status_code == 200, result.text
    assert json.loads(result.text.splitlines()[-1])["status"] == "complete"
    assert client.get(root).json()["title"] == "О чём документ?"
    assert client.post(root + "/regenerate").status_code == 200
    messages = client.get(root + "/messages").json()
    assert len(messages) == 2 and messages[-1]["sources"][0]["document_id"] == d["id"]
    assert "[999]" not in messages[-1]["content"]
    assert client.delete("/api/documents/" + d["id"]).status_code == 204
    assert not client.app.state.search.collection.get(where={"document_id": d["id"]})[
        "ids"
    ]
    assert (
        client.get(root + "/messages").json()[-1]["sources"][0]["document_id"] is None
    )
    assert client.patch(root, json={"title": "Лекция"}).json()["title"] == "Лекция"
    with TestClient(create_app(cfg)) as restarted:
        assert restarted.get(root).json()["title"] == "Лекция"
        assert len(restarted.get(root + "/messages").json()) == 2
    assert client.delete(root).status_code == 204
    assert client.get(root).status_code == 404
    assert client.get(f"/api/chats/{b}/documents").json()


def test_model_failure(client):
    class Offline(MockProvider):
        async def generate(self, prompt):
            yield "Начало"
            raise RuntimeError("offline")

    client.app.state.provider = Offline
    chat = new(client)
    assert upload(client, chat, pdf("Text")).status_code == 201
    root = f"/api/chats/{chat}/messages"
    assert (
        json.loads(client.post(root, json={"content": "Что?"}).text.splitlines()[-1])[
            "status"
        ]
        == "error"
    )
    assert client.get(root).json()[-1]["status"] == "error"
    assert not client.app.state.lock.locked()


def test_settings_and_limits(client):
    new_settings = {"provider": "cloud", "top_k": 3, "temperature": 0.6}
    result = client.patch("/api/settings", json=new_settings).json()
    assert result["top_k"] == 3 and "cloud_api_key" not in result
    assert (
        client.patch("/api/settings", json=dict(new_settings, top_k=0)).status_code
        == 422
    )
    chat = new(client)
    client.app.state.config.max_file_mb = 1
    assert upload(client, chat, b"%PDF-" + b"x" * 1100000).status_code == 413
    assert (
        client.post("/api/chats", headers={"Origin": "https://example.org"}).status_code
        == 403
    )
    assert json.loads(
        client.post(
            f"/api/chats/{chat}/messages", json={"content": "Что?"}
        ).text.splitlines()[0]
    )["delta"].startswith("Прикрепите")


def test_preserve_code_citations():
    answer, sources = citations("Пример `a[0]` [1].\n```py\na[9]\n```", [{"number": 1}])
    assert "a[0]" in answer and "a[9]" in answer and len(sources) == 1


def test_recover_interrupted_deletion(client, cfg):
    chat = new(client)
    assert upload(client, chat, pdf("Data")).status_code == 201
    client.app.state.db.execute("INSERT INTO pending_chat_deletions VALUES(?)", (chat,))
    with TestClient(create_app(cfg)) as restarted:
        assert restarted.get(f"/api/chats/{chat}").status_code == 404
        assert not list(cfg.upload_path.iterdir())
        assert restarted.app.state.search.collection.count() == 0


def test_cloud_stream(cfg):
    import asyncio
    import httpx
    from backend.llm import Provider
    from backend.schemas import Preferences

    provider = Provider(cfg, Preferences(provider="cloud", temperature=0.2, top_k=3))

    def respond(request):
        assert request.url.path == "/v1/chat/completions"
        assert json.loads(request.content)["stream"] is True
        return httpx.Response(
            200,
            text='data: {"choices":[{"delta":{"content":"Текст"}}]}\n\ndata: [DONE]\n',
        )

    provider.client = lambda timeout: httpx.AsyncClient(
        transport=httpx.MockTransport(respond)
    )

    async def collect():
        return "".join([text async for text in provider.generate([])])

    assert asyncio.run(collect()) == "Текст"


def test_no_cloud_key(cfg):
    import asyncio
    from backend.llm import Provider
    from backend.schemas import Preferences

    provider = Provider(cfg, Preferences(provider="cloud", temperature=0.2, top_k=3))
    with pytest.raises(ValueError, match="CLOUD_API_KEY"):
        asyncio.run(provider.check())
