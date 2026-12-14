import json
from contextlib import aclosing

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from .database import now, uid
from .generation import grounded_answer, log
from .rag import INSUFFICIENT, UNCONFIRMED, render, search_query
from .schemas import Message, Question

router = APIRouter(prefix="/api/chats")


@router.get("/{chat_id}/messages", response_model=list[Message])
def history(chat_id: str, request: Request):
    db = request.app.state.db
    db.record("chats", chat_id)
    messages = db.rows(
        "SELECT * FROM messages WHERE chat_id=? ORDER BY rowid", (chat_id,)
    )
    sources = db.rows(
        """SELECT s.* FROM message_sources s JOIN messages m ON m.id=s.message_id
        WHERE m.chat_id=? ORDER BY s.number""",
        (chat_id,),
    )
    by_message = {}
    for source in sources:
        by_message.setdefault(source["message_id"], []).append(source)
    for msg in messages:
        msg["sources"] = by_message.get(msg["id"], [])
        msg["html"] = render(msg["content"]) if msg["role"] == "assistant" else ""
    return messages


def event(**fields):
    return json.dumps(fields, ensure_ascii=False) + "\n"


async def start(request, chat_id, question):
    state = request.app.state
    db = state.db
    if state.lock.locked():
        raise HTTPException(409, "Дождитесь окончания текущей операции")
    await state.lock.acquire()
    key = uid()
    old = None
    try:
        chat = db.record("chats", chat_id)
        recent = db.rows(
            "SELECT * FROM messages WHERE chat_id=? ORDER BY rowid DESC LIMIT 8",
            (chat_id,),
        )[::-1]
        provider = state.provider(state.config, state.preferences)
        with db.connect() as conn:
            if question is None:
                if len(recent) < 2 or recent[-1]["role"] != "assistant":
                    raise HTTPException(409, "Нет ответа для повторной генерации")
                old = recent.pop()["id"]
                key = old
                question = recent.pop()["content"]
            else:
                conn.execute(
                    "INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                    (uid(), chat_id, "user", question, "", "complete", now()),
                )
            title = (
                question[:60]
                if not recent and chat["title"] == "Новый чат"
                else chat["title"]
            )
            conn.execute(
                "UPDATE chats SET title=?,updated_at=? WHERE id=?",
                (title, now(), chat_id),
            )
            if old is None:
                conn.execute(
                    "INSERT INTO messages VALUES(?,?,?,?,?,?,?)",
                    (
                        key,
                        chat_id,
                        "assistant",
                        "",
                        provider.model,
                        "generating",
                        now(),
                    ),
                )
    except BaseException:
        state.lock.release()
        raise

    async def stream():
        answer = ""
        status = "stopped"
        sources = []
        try:
            ready = db.rows(
                "SELECT id FROM documents WHERE chat_id=? AND status='ready'",
                (chat_id,),
            )
            hits = []
            if ready:
                hits = await run_in_threadpool(
                    state.search.retrieve,
                    chat_id,
                    search_query(question, recent),
                    state.preferences.top_k,
                    include_neighbors=True,
                )
            if hits:
                async with aclosing(
                    grounded_answer(
                        provider, question, recent, hits, state.config.context_chars
                    )
                ) as events:
                    async for phase, content, used in events:
                        if phase == "repair":
                            yield event(phase="repair")
                            continue
                        # delta сохраняет совместимость с построчными потребителями.
                        delta = (
                            content[len(answer) :]
                            if content.startswith(answer)
                            else content
                        )
                        reset = not content.startswith(answer)
                        answer, sources = content, used
                        yield event(
                            delta=delta, reset=reset, html=render(content), phase=phase
                        )
            else:
                answer = (
                    INSUFFICIENT
                    if ready
                    else "Прикрепите PDF с текстовым слоем, чтобы задать вопрос по материалам."
                )
                yield event(delta=answer, html=render(answer), phase="final")
            status = "error" if answer == UNCONFIRMED else "complete"
        except Exception as exc:
            log.warning("generation failed error_type=%s", type(exc).__name__)
            status = "error"
            sources = []
            answer = "Не удалось сформировать ответ. Проверьте embedding-модель и подключение к LLM в настройках."
        finally:
            try:
                with db.connect() as conn:
                    if old is None or status == "complete":
                        if old:
                            conn.execute(
                                "DELETE FROM message_sources WHERE message_id=?", (old,)
                            )
                            conn.execute(
                                "UPDATE messages SET model=?,created_at=? WHERE id=?",
                                (provider.model, now(), old),
                            )
                        conn.execute(
                            "UPDATE messages SET content=?,status=? WHERE id=?",
                            (answer, status, key),
                        )
                        for s in sources:
                            conn.execute(
                                """INSERT INTO message_sources
                            (message_id,number,document_id,document_name,page_number,chunk_id,excerpt,distance)
                            VALUES(?,?,?,?,?,?,?,?)""",
                                (
                                    key,
                                    s["number"],
                                    s["document_id"],
                                    s["document_name"],
                                    s["page_number"],
                                    s["chunk_id"],
                                    s["excerpt"],
                                    s["distance"],
                                ),
                            )
            finally:
                state.lock.release()
        yield event(
            done=True, status=status, message=answer if status == "error" else ""
        )

    return StreamingResponse(stream(), media_type="application/x-ndjson")


@router.post("/{chat_id}/messages")
async def send(chat_id: str, question: Question, request: Request):
    return await start(request, chat_id, question.content)


@router.post("/{chat_id}/regenerate")
async def regenerate(chat_id: str, request: Request):
    return await start(request, chat_id, None)
