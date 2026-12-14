import hashlib
import logging
import re
import shutil

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from .database import now, uid
from .search import extract_pages
from .schemas import Document

router = APIRouter(prefix="/api")


def erase(state, doc):
    state.db.execute("UPDATE documents SET status='deleting' WHERE id=?", (doc["id"],))
    state.search.remove(doc["id"])
    (state.config.upload_path / doc["stored_name"]).unlink(missing_ok=True)
    state.db.execute("DELETE FROM documents WHERE id=?", (doc["id"],))


def ingest(state, chat, upload):
    state.db.record("chats", chat)
    name = re.split(r"[/\\]", upload.filename or "")[-1]
    name = "".join(c for c in name if c.isprintable())[-200:]
    if (
        upload.content_type
        not in {
            None,
            "application/pdf",
            "application/octet-stream",
            "application/x-pdf",
        }
        or not name.lower().endswith(".pdf")
        or upload.file.read(5) != b"%PDF-"
    ):
        raise HTTPException(415, "Выберите файл в формате PDF")
    upload.file.seek(0)
    digest = hashlib.sha256()
    size = 0
    while block := upload.file.read(65536):
        size += len(block)
        if size > state.config.max_file_mb * 1024**2:
            raise HTTPException(413, "Файл превышает допустимый размер")
        digest.update(block)
    if state.db.rows(
        "SELECT id FROM documents WHERE chat_id=? AND file_hash=?",
        (chat, digest.hexdigest()),
    ):
        raise HTTPException(409, "Этот файл уже добавлен в чат")
    key = uid()
    target = state.config.upload_path / (key + ".pdf")
    state.db.execute(
        """INSERT INTO documents(id, chat_id, original_name, stored_name,
        file_size, file_hash, status, created_at) VALUES(?,?,?,?,?,?,?,?)""",
        (key, chat, name, target.name, size, digest.hexdigest(), "indexing", now()),
    )
    doc = state.db.record("documents", key)
    try:
        upload.file.seek(0)
        with target.open("xb") as file:
            shutil.copyfileobj(upload.file, file)
        pages = extract_pages(target)
        log = logging.getLogger("studyai.rag")
        log.info(
            "extraction document=%s pages=%d chars=%d",
            key,
            len(pages),
            sum(map(len, pages)),
        )
        count = state.search.index(doc, pages)
        log.info("index document=%s chunks=%d", key, count)
        if not count:
            raise ValueError("Нет доступных текстовых фрагментов")
        state.db.execute(
            "UPDATE documents SET page_count=?,chunk_count=?,status='ready' WHERE id=?",
            (len(pages), count, key),
        )
    except Exception as exc:
        erase(state, doc)
        if isinstance(exc, ValueError):
            raise HTTPException(422, str(exc)) from exc
        raise HTTPException(
            503,
            "Ошибка индексации. Проверьте доступность embedding-модели и свободное место.",
        ) from exc
    return state.db.record("documents", key)


@router.get("/chats/{chat_id}/documents", response_model=list[Document])
def documents(chat_id: str, request: Request):
    db = request.app.state.db
    db.record("chats", chat_id)
    return db.rows(
        "SELECT * FROM documents WHERE chat_id=? ORDER BY created_at", (chat_id,)
    )


@router.post("/chats/{chat_id}/documents", status_code=201, response_model=Document)
async def upload(chat_id: str, request: Request, file: UploadFile = File()):
    state = request.app.state
    async with state.lock:
        return await run_in_threadpool(ingest, state, chat_id, file)


@router.get("/documents/{doc_id}", response_model=Document)
def document(doc_id: str, request: Request):
    return request.app.state.db.record("documents", doc_id)


@router.get("/documents/{doc_id}/file")
def pdf(doc_id: str, request: Request):
    state = request.app.state
    doc = state.db.record("documents", doc_id)
    if doc["status"] != "ready":
        raise HTTPException(409, "Документ обрабатывается")
    return FileResponse(
        state.config.upload_path / doc["stored_name"],
        media_type="application/pdf",
        filename=doc["original_name"],
        content_disposition_type="inline",
    )


@router.delete("/documents/{doc_id}", status_code=204)
async def delete(doc_id: str, request: Request):
    state = request.app.state
    async with state.lock:
        await run_in_threadpool(erase, state, state.db.record("documents", doc_id))
