"""Постраничная индексация и поиск по косинусному расстоянию."""

import logging
import re
from functools import cached_property

import pymupdf


def extract_pages(path):
    try:
        with pymupdf.open(path) as pdf:
            if not pdf.is_pdf or pdf.is_repaired:
                raise ValueError("Повреждённый PDF")
            if pdf.needs_pass:
                raise ValueError("PDF защищён паролем")
            if len(pdf) > 2000:
                raise ValueError("Допустимо до 2000 страниц")
            pages = []
            total = 0
            for page in pdf:
                text = page.get_text(sort=True).replace("\x00", "")
                total += len(text)
                if total > 4_000_000:
                    raise ValueError("Слишком большой объём извлечённого текста")
                pages.append(re.sub(r"[^\S\n]+", " ", text).strip())
    except (pymupdf.FileDataError, RuntimeError) as exc:
        raise ValueError("Не удалось прочитать PDF") from exc
    if not any(pages):
        raise ValueError("В PDF нет текстового слоя. Для сканов требуется OCR.")
    return pages


def split_page(text, tokenizer, size, overlap):
    offsets = tokenizer(
        text, add_special_tokens=False, truncation=False, return_offsets_mapping=True
    )["offset_mapping"]
    start = 0
    while start < len(offsets):
        end = min(start + size, len(offsets))
        if end < len(offsets):
            for i in range(end - 1, start + max(overlap, size // 2), -1):
                if "\n" in text[offsets[i - 1][1] : offsets[i][0]]:
                    end = i
                    break
        yield text[offsets[start][0] : offsets[end - 1][1]].strip()
        if end == len(offsets):
            break
        start = end - overlap


class Search:
    def __init__(self, config):
        self.config = config

    @cached_property
    def model(self):
        from sentence_transformers import SentenceTransformer

        try:
            return SentenceTransformer(
                self.config.embedding_model, device="cpu", local_files_only=True
            )
        except OSError:
            return SentenceTransformer(self.config.embedding_model, device="cpu")

    @cached_property
    def collection(self):
        import chromadb

        client = chromadb.PersistentClient(path=str(self.config.chroma_path))
        collection = client.get_or_create_collection(
            "studyai",
            metadata={"hnsw:space": "cosine", "encoder": self.config.embedding_model},
            embedding_function=None,
        )
        if collection.metadata.get("encoder") != self.config.embedding_model:
            raise ValueError(
                "Для новой embedding-модели требуется отдельное хранилище данных"
            )
        return collection

    def encode(self, texts, prefix):
        return self.model.encode(
            [prefix + t for t in texts],
            normalize_embeddings=True,
            show_progress_bar=False,
        ).tolist()

    def index(self, doc, pages):
        tokenizer = self.model.tokenizer
        limit = self.model.max_seq_length - len(tokenizer("passage: ")["input_ids"]) - 1
        size = min(self.config.chunk_size, limit)
        if size <= self.config.chunk_overlap:
            raise ValueError("Перекрытие превышает окно embedding-модели")
        count = 0
        for page, text in enumerate(pages, 1):
            chunks = list(split_page(text, tokenizer, size, self.config.chunk_overlap))
            for start in range(0, len(chunks), 32):
                batch = chunks[start : start + 32]
                ids = [f"{doc['id']}-{count + i}" for i in range(len(batch))]
                metadata = [
                    dict(
                        document_id=doc["id"],
                        chat_id=doc["chat_id"],
                        document_name=doc["original_name"],
                        page_number=page,
                        ordinal=count + i,
                    )
                    for i in range(len(batch))
                ]
                self.collection.add(
                    ids=ids,
                    documents=batch,
                    metadatas=metadata,
                    embeddings=self.encode(batch, "passage: "),
                )
                count += len(batch)
        return count

    def remove(self, doc_id):
        if self.config.chroma_path.exists():
            self.collection.delete(where={"document_id": doc_id})

    def retrieve(self, chat_id, question, k, include_neighbors=False):
        vector = self.encode([question], "query: ")
        hits = self._ranked(vector, {"chat_id": chat_id}, k, "semantic")
        if include_neighbors and hits:
            anchor = hits[0]
            # Раздел на странице часто продолжается сразу за границей лучшего чанка.
            where = {
                "$and": [
                    {"chat_id": chat_id},
                    {"document_id": anchor["document_id"]},
                    {"page_number": anchor["page_number"]},
                    {
                        "ordinal": {
                            "$in": [anchor["ordinal"] - 1, anchor["ordinal"] + 1]
                        }
                    },
                ]
            }
            existing = {h["chunk_id"] for h in hits}
            for neighbor in self._ranked(vector, where, 2, "neighbor"):
                if neighbor["chunk_id"] not in existing:
                    hits.append(neighbor)
        return hits

    def _ranked(self, vector, where, k, origin):
        result = self.collection.query(
            query_embeddings=vector, where=where, n_results=k
        )
        hits = []
        for rank, (key, text, meta, dist) in enumerate(
            zip(
                result["ids"][0],
                result["documents"][0],
                result["metadatas"][0],
                result["distances"][0],
            ),
            1,
        ):
            threshold = self.config.min_similarity
            keep = threshold is None or 1 - dist >= threshold
            logging.getLogger("studyai.rag").info(
                "retrieval origin=%s rank=%d chunk=%s page=%d similarity=%.6f threshold=%s kept=%s",
                origin,
                rank,
                key,
                meta["page_number"],
                1 - dist,
                threshold,
                keep,
            )
            if keep:
                hits.append(dict(**meta, chunk_id=key, excerpt=text, distance=dist))
        return hits
