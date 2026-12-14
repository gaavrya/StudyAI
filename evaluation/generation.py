"""Измерение времени настоящего ответа Ollama по сохранённой выдаче."""

import argparse
import asyncio
import json
from pathlib import Path
from statistics import mean
from time import perf_counter

import httpx

from backend.config import Config
from backend.llm import Provider
from backend.generation import grounded_answer
from backend.schemas import Preferences
from evaluation.run import ROOT, read_pages


async def experiment(report_path, output, count):
    config = Config()
    preferences = Preferences(
        provider="ollama", top_k=config.top_k, temperature=config.temperature
    )
    provider = Provider(config, preferences)
    if not await provider.check():
        raise ValueError(f"Модель {provider.model} отсутствует в локальном Ollama.")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    questions = {
        q["id"]: q
        for q in json.loads((ROOT / "questions.json").read_text(encoding="utf-8"))
    }
    pages = {(p.document, p.number): p.text for p in read_pages()}
    results = []
    for row in [r for r in report["questions"] if r["split"] == "test"][:count]:
        question = questions[row["id"]]
        hits = [
            {
                "document_name": h["document"],
                "page_number": h["page"],
                "excerpt": pages[h["document"], h["page"]],
            }
            for h in row["top_k"]
            if h["score"] >= report["threshold_from_calibration"]
        ]
        elapsed = None
        sources = []
        if hits:
            start = perf_counter()
            async for phase, text, used in grounded_answer(
                provider, question["question"], [], hits, config.context_chars
            ):
                if phase == "final":
                    answer, sources = text, used
            elapsed = perf_counter() - start
        else:
            answer = "Поиск не вернул фрагментов выше порога."
        results.append(
            {
                "id": row["id"],
                "question": question["question"],
                "expected": question["expected"],
                "answer": answer,
                "sources": sources,
                "generation_seconds": elapsed,
            }
        )
    timings = [
        r["generation_seconds"] for r in results if r["generation_seconds"] is not None
    ]
    summary = {
        "method": report["method"],
        "model": provider.model,
        "requests_sent": len(timings),
        "mean_generation_seconds": mean(timings) if timings else None,
        "questions": results,
    }
    output.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=ROOT / "results/semantic.json")
    parser.add_argument("--output", type=Path, default=ROOT / "results/generation.json")
    parser.add_argument("--count", type=int, default=21)
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count должен быть положительным")
    try:
        asyncio.run(experiment(args.report, args.output, args.count))
    except (httpx.HTTPError, ValueError, OSError) as error:
        parser.exit(1, f"Эксперимент недоступен. {error}\n")


if __name__ == "__main__":
    main()
