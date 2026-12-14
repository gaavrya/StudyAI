import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import documents, messages
from .config import Config
from .database import Database, now, uid
from .llm import Provider
from .schemas import Chat, Preferences, Rename
from .search import Search


def erase_chat(state, chat_id):
    state.db.execute(
        "INSERT OR IGNORE INTO pending_chat_deletions VALUES(?)", (chat_id,)
    )
    for doc in state.db.rows("SELECT * FROM documents WHERE chat_id=?", (chat_id,)):
        documents.erase(state, doc)
    state.db.execute("DELETE FROM chats WHERE id=?", (chat_id,))


def create_app(config=None):
    cfg = config or Config()

    @asynccontextmanager
    async def lifespan(app):
        state = app.state
        logging.basicConfig(level=cfg.log_level)
        state.config = cfg
        cfg.upload_path.mkdir(exist_ok=True, parents=True)
        state.db = Database(cfg.sqlite_path)
        state.db.initialize()
        state.search = Search(cfg)
        state.lock = asyncio.Lock()
        for item in state.db.rows("SELECT chat_id FROM pending_chat_deletions"):
            erase_chat(state, item["chat_id"])
        for doc in state.db.rows("SELECT * FROM documents WHERE status!='ready'"):
            documents.erase(state, doc)
        state.provider = Provider
        saved = state.db.rows("SELECT value FROM preferences WHERE id=1")
        state.preferences = (
            Preferences.model_validate_json(saved[0]["value"])
            if saved
            else Preferences(
                provider=cfg.llm_provider, top_k=cfg.top_k, temperature=cfg.temperature
            )
        )
        yield

    app = FastAPI(title="StudyAI", version="1.0", lifespan=lifespan)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )
    state = app.state

    @app.middleware("http")
    async def local_requests(request: Request, call_next):
        origin = request.headers.get("origin")
        if (
            request.method not in ("GET", "HEAD")
            and origin
            and urlsplit(origin).netloc != request.headers["host"]
        ):
            return JSONResponse(
                {"detail": "Недопустимый источник запроса"}, status_code=403
            )
        length = request.headers.get("content-length")
        if request.method == "POST" and request.url.path.endswith("/documents"):
            if length is None or not length.isdecimal():
                return JSONResponse(
                    {"detail": "Требуется Content-Length"}, status_code=411
                )
            if int(length) > cfg.max_file_mb * 1024**2 + 65536:
                return JSONResponse({"detail": "Слишком большой файл"}, status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    @app.get("/api/chats", response_model=list[Chat])
    def chats():
        return state.db.rows("SELECT * FROM chats ORDER BY updated_at DESC")

    @app.post("/api/chats", response_model=Chat, status_code=201)
    def create():
        key, date = uid(), now()
        state.db.execute(
            "INSERT INTO chats VALUES(?,?,?,?)", (key, "Новый чат", date, date)
        )
        return state.db.record("chats", key)

    @app.get("/api/chats/{chat_id}", response_model=Chat)
    def chat(chat_id: str):
        return state.db.record("chats", chat_id)

    @app.patch("/api/chats/{chat_id}", response_model=Chat)
    def rename(chat_id: str, data: Rename):
        state.db.execute(
            "UPDATE chats SET title=?,updated_at=? WHERE id=?",
            (data.title, now(), chat_id),
        )
        return chat(chat_id)

    @app.delete("/api/chats/{chat_id}", status_code=204)
    async def delete(chat_id: str):
        async with state.lock:
            chat(chat_id)
            await run_in_threadpool(erase_chat, state, chat_id)

    @app.get("/api/settings")
    def settings():
        return dict(
            **state.preferences.model_dump(),
            ollama_model=cfg.ollama_model,
            cloud_model=cfg.cloud_model,
            max_file_mb=cfg.max_file_mb,
        )

    @app.patch("/api/settings")
    def edit(data: Preferences):
        state.db.execute(
            "REPLACE INTO preferences VALUES(1,?)", (data.model_dump_json(),)
        )
        state.preferences = data
        return settings()

    @app.post("/api/settings/test-connection")
    async def test_connection():
        try:
            online = await state.provider(cfg, state.preferences).check()
            detail = (
                "Модель доступна"
                if online
                else "Выбранная модель отсутствует у провайдера"
            )
        except ValueError as exc:
            online, detail = False, str(exc)
        except Exception:
            online, detail = (
                False,
                "Нет соединения. Проверьте сервер модели и конфигурацию .env.",
            )
        return {"online": online, "detail": detail}

    app.include_router(documents.router)
    app.include_router(messages.router)
    app.mount(
        "/",
        StaticFiles(
            directory=Path(__file__).resolve().parents[1] / "frontend", html=True
        ),
    )
    return app


app = create_app()
