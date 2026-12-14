"""Поток проверенных Markdown-блоков из структурированного ответа LLM."""

import json
import logging
import re
from contextlib import aclosing

from .rag import (
    INSUFFICIENT,
    REPAIR,
    UNCONFIRMED,
    InvalidBlock,
    build_prompt,
    verify_block,
)

log = logging.getLogger("studyai.rag")
START = re.compile(r'^\s*\{\s*"blocks"\s*:\s*\[')
DECODER = json.JSONDecoder()


class Draft:
    def __init__(self, hits):
        self.hits = hits
        self.raw = ""
        self.offset = 0
        self.paragraphs = []
        self.used = set()

    def add(self, block):
        try:
            text, ids = verify_block(block, self.hits)
        except (AttributeError, KeyError, TypeError) as exc:
            raise InvalidBlock("invalid_fields") from exc
        self.paragraphs.append(text)
        self.used.update(ids)

    def read_token(self, token):
        self.raw += token
        if len(self.raw) > 50000:
            raise InvalidBlock("response_too_long")
        if "}" not in token:
            return False
        if not self.offset:
            match = START.match(self.raw)
            if not match:
                return False
            self.offset = match.end()
        previous = len(self.paragraphs)
        while self.offset < len(self.raw):
            pos = self.offset
            while pos < len(self.raw) and self.raw[pos] in " \r\n\t,":
                pos += 1
            try:
                block, end = DECODER.raw_decode(self.raw, pos)
            except json.JSONDecodeError:
                break  # Следующий сетевой пакет может завершить объект.
            self.add(block)
            self.offset = end
        return len(self.paragraphs) > previous

    def finish(self):
        try:
            blocks = json.loads(self.raw)["blocks"]
        except (ValueError, KeyError, TypeError) as exc:
            raise InvalidBlock("invalid_json") from exc
        if not isinstance(blocks, list):
            raise InvalidBlock("invalid_blocks")
        # Проверяем весь объект, включая данные после последнего показанного блока.
        self.paragraphs.clear()
        self.used.clear()
        for block in blocks:
            self.add(block)
        return self.result()

    def result(self):
        text = "\n\n".join(self.paragraphs) or INSUFFICIENT
        return text, [s for s in self.hits if s["number"] in self.used]


async def grounded_answer(provider, question, history, hits, limit):
    prompt, sources = build_prompt(question, history, hits, limit - len(REPAIR))
    log.info(
        "prompt chars=%d history_available=%d chunks=%s",
        sum(len(m["content"]) for m in prompt),
        len(history),
        [(s["number"], s.get("chunk_id"), s["page_number"]) for s in sources],
    )
    if not sources:
        yield "final", INSUFFICIENT, []
        return
    partial = None
    for attempt in (1, 2):
        draft = Draft(sources)
        try:
            async with aclosing(provider.grounded(prompt)) as tokens:
                async for token in tokens:
                    if draft.read_token(token):
                        partial = draft.result()
                        yield "preview", *partial
            answer, used = draft.finish()
        except InvalidBlock as exc:
            log.info(
                "validation attempt=%d raw_chars=%d reason=%s",
                attempt,
                len(draft.raw),
                exc,
            )
            if attempt == 1:
                yield "repair", "", []
                prompt = [
                    dict(role="system", content=prompt[0]["content"] + REPAIR),
                    prompt[1],
                ]
                continue
            if partial:
                text, used = partial
                yield (
                    "final",
                    text
                    + "\n\nЧасть ответа опущена: для неё не удалось проверить источники.",
                    used,
                )
            else:
                yield "final", UNCONFIRMED, []
            return
        log.info(
            "generation attempt=%d raw_chars=%d blocks=%d cited=%s",
            attempt,
            len(draft.raw),
            len(draft.paragraphs),
            [s["number"] for s in used],
        )
        yield "final", answer, used
        return
