"""Воспроизводимая оценка поиска по размеченным страницам демонстрационных PDF."""
import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import version
import json
import math
from pathlib import Path
import re
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter

from backend.search import Search, extract_pages
from backend.config import Config


ROOT = Path(__file__).resolve().parent
MODEL = "intfloat/multilingual-e5-small"


@dataclass(frozen=True)
class Page:
    document: str
    number: int
    text: str


def read_pages():
    pages = []
    for path in sorted((ROOT / "documents").glob("*.pdf")):
        for number, content in enumerate(extract_pages(path), 1):
            if not content.strip():
                raise ValueError(f"Пустая страница {path.name}, {number}")
            pages.append(Page(path.name, number, content))
    if not pages:
        raise ValueError("Сначала выполните python -m evaluation.build_pdfs")
    return pages


def words(text):
    return re.findall(r"[^\W_]+", text.casefold(), re.UNICODE)


class BM25:
    def __init__(self, pages):
        self.frequencies = [Counter(words(page.text)) for page in pages]
        self.lengths = [sum(freq.values()) for freq in self.frequencies]
        self.average_length = mean(self.lengths)
        df = Counter(term for freq in self.frequencies for term in freq)
        self.idf = {term: math.log1p((len(pages) - n + .5) / (n + .5)) for term, n in df.items()}

    def scores(self, query):
        terms = set(words(query))
        k1, b = 1.5, .75
        scores = []
        for freq, length in zip(self.frequencies, self.lengths):
            norm = k1 * (1 - b + b * length / self.average_length)
            scores.append(sum(
                self.idf[t] * freq[t] * (1 + k1) / (freq[t] + norm)
                for t in sorted(terms.intersection(freq))
            ))
        return scores


class Semantic:
    def __init__(self, pages, model_name, temporary):
        config = Config(_env_file=None, chroma_path=Path(temporary), embedding_model=model_name,
                        min_similarity=None, chunk_size=400, chunk_overlap=64)
        self.search = Search(config)
        self.positions = {(p.document, p.number): i for i, p in enumerate(pages)}
        for document in sorted({p.document for p in pages}):
            texts = [p.text for p in pages if p.document == document]
            doc = {"id": document, "chat_id": "evaluation", "original_name": document}
            count = self.search.index(doc, texts)
            if count != len(texts):
                raise ValueError("Для постраничной метрики нужен один фрагмент на страницу.")

    def scores(self, query):
        hits = self.search.retrieve("evaluation", query, len(self.positions))
        if len(hits) != len(self.positions):
            raise ValueError("Векторный индекс вернул неполную выдачу.")
        scores = [0.0] * len(self.positions)
        for hit in hits:
            idx = self.positions[(hit["document_name"], hit["page_number"])]
            scores[idx] = 1.0 - hit["distance"]
        return scores


def threshold_accuracy(rows, cutoff):
    positive = [r for r in rows if r["answerable"]]
    negative = [r for r in rows if not r["answerable"]]
    recall = mean(r["top_score"] >= cutoff for r in positive)
    specificity = mean(r["top_score"] < cutoff for r in negative)
    return (recall + specificity) / 2, recall, specificity


def calibrate(rows):
    # Смена решения возможна только при пересечении наблюдавшегося значения.
    values = sorted({r["top_score"] for r in rows})
    candidates = [values[0], *(mean(pair) for pair in zip(values, values[1:])),
                  math.nextafter(values[-1], math.inf)]
    return max(candidates, key=lambda t: threshold_accuracy(rows, t)[:2])


def measure(search, questions, pages, k):
    rows = []
    for q in questions:
        start = perf_counter()
        scores = search.scores(q["question"])
        ranked = sorted(range(len(pages)), key=scores.__getitem__, reverse=True)
        elapsed = (perf_counter() - start) * 1000
        relevant = {(r["document"], r["page"]) for r in q["relevant"]}
        positions = [i for i, n in enumerate(ranked, 1)
                     if (pages[n].document, pages[n].number) in relevant]
        hits = sum(i <= k for i in positions)
        rows.append({
            "id": q["id"], "split": q["split"], "answerable": q["answerable"],
            "top_score": scores[ranked[0]], "latency_ms": elapsed,
            "top_k": [{"document": pages[n].document, "page": pages[n].number,
                       "score": scores[n]} for n in ranked[:k]],
            "hit": int(hits > 0) if relevant else None,
            "recall": hits / len(relevant) if relevant else None,
            "rr": 1 / min(positions) if positions else None,
        })
    threshold = calibrate([r for r in rows if r["split"] == "calibration"])
    test = [r for r in rows if r["split"] == "test"]
    answerable = [r for r in test if r["answerable"]]
    balanced, sensitivity, specificity = threshold_accuracy(test, threshold)
    return {
        "top_k": k, "test_count": len(test), "answerable_test_count": len(answerable),
        "hit_rate_at_k": mean(r["hit"] for r in answerable),
        "recall_at_k": mean(r["recall"] for r in answerable),
        "mrr_full_ranking": mean(r["rr"] for r in answerable),
        "mean_retrieval_ms": mean(r["latency_ms"] for r in test),
        "threshold_from_calibration": threshold,
        "answerability_balanced_accuracy": balanced,
        "answerability_sensitivity": sensitivity,
        "answerability_specificity": specificity,
        "questions": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--method", choices=["bm25", "semantic", "both"], default="both")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--output", type=Path, default=ROOT / "results")
    args = parser.parse_args()
    pages = read_pages()
    if not 1 <= args.k <= len(pages):
        parser.error(f"k должен быть от 1 до {len(pages)}")
    questions = json.loads((ROOT / "questions.json").read_text(encoding="utf-8"))
    keys = {(p.document, p.number) for p in pages}
    for q in questions:
        refs = {(r["document"], r["page"]) for r in q["relevant"]}
        if bool(refs) != q["answerable"] or not refs <= keys:
            raise ValueError(f"Проверьте разметку вопроса {q['id']}")
    args.output.mkdir(parents=True, exist_ok=True)
    methods = ("bm25", "semantic") if args.method == "both" else (args.method,)
    for method in methods:
        with TemporaryDirectory(prefix="studyai-eval-") as temporary:
            search = BM25(pages) if method == "bm25" else Semantic(pages, args.model, temporary)
            report = measure(search, questions, pages, args.k)
        report.update(method=method, model=args.model if method == "semantic" else None,
                      created_at=datetime.now(timezone.utc).isoformat())
        report["versions"] = {name: version(name) for name in
                              ("PyMuPDF", "chromadb", "sentence-transformers", "torch")}
        report["input_sha256"] = {
            path.name: sha256(path.read_bytes()).hexdigest()
            for path in [ROOT / "questions.json", *sorted((ROOT / "documents").glob("*.pdf"))]
        }
        path = args.output / f"{method}.json"
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{method}  Hit@{args.k} {report['hit_rate_at_k']:.3f}  "
              f"Recall@{args.k} {report['recall_at_k']:.3f}  "
              f"MRR {report['mrr_full_ranking']:.3f}  → {path}")


if __name__ == "__main__":
    main()
