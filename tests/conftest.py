import json
import re

import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.config import Config
from backend.main import create_app


class Tokenizer:
    def __call__(self, text, **kw):
        offsets = [m.span() for m in re.finditer(r"\S+", text)]
        return {"input_ids": list(range(len(offsets))), "offset_mapping": offsets}


class TestEncoder:
    max_seq_length = 512
    tokenizer = Tokenizer()


class MockProvider:
    model = "тестовая модель"

    def __init__(self, *args):
        pass

    async def generate(self, prompt):
        yield "Ответ "
        yield "по документу [1]."

    async def grounded(self, prompt):
        text = "".join([part async for part in self.generate(prompt)])
        source = json.loads(prompt[1]["content"])["sources"][0]
        yield json.dumps(
            {
                "blocks": [
                    {
                        "markdown": text,
                        "evidence": [
                            {"number": source["number"], "quote": source["text"]}
                        ],
                    }
                ]
            }
        )

    async def check(self):
        return True


@pytest.fixture
def cfg(tmp_path):
    return Config(
        _env_file=None,
        sqlite_path=tmp_path / "test.db",
        upload_path=tmp_path / "uploads",
        chroma_path=tmp_path / "vectors",
        chunk_size=24,
        chunk_overlap=5,
    )


@pytest.fixture
def client(cfg):
    with TestClient(create_app(cfg)) as c:
        state = c.app.state
        state.provider = MockProvider
        state.search.model = TestEncoder()
        state.search.encode = lambda texts, prefix: [[1.0, 0.0, 0.0] for text in texts]
        yield c


def pdf(*pages, password=None):
    with pymupdf.open() as doc:
        for text in pages:
            doc.new_page().insert_text((60, 60), text)
        if password:
            return doc.tobytes(
                encryption=pymupdf.PDF_ENCRYPT_AES_256,
                user_pw=password,
                owner_pw=password,
            )
        return doc.tobytes()


def upload(client, chat, content, name="notes.pdf"):
    return client.post(
        f"/api/chats/{chat}/documents",
        files={"file": (name, content, "application/pdf")},
    )


def new(client):
    r = client.post("/api/chats")
    assert r.status_code == 201
    return r.json()["id"]
