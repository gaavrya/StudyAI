"""Пересобрать авторские PDF из corpus.json для загрузки через интерфейс StudyAI."""
import json
from html import escape
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parent


def main():
    corpus = json.loads((ROOT / "corpus.json").read_text(encoding="utf-8"))
    directory = ROOT / "documents"
    directory.mkdir(exist_ok=True)
    for filename, sections in corpus.items():
        with pymupdf.open() as pdf:
            for number, (heading, paragraph) in enumerate(sections, 1):
                page = pdf.new_page(width=520, height=650)
                html = f"""
                    <small>StudyAI · Демонстрационный материал</small>
                    <h1>{escape(heading)}</h1>
                    <p>{escape(paragraph)}</p>
                    <small>Страница {number}</small>
                """
                page.insert_htmlbox(
                    pymupdf.Rect(44, 54, 476, 600),
                    html,
                    css="* {font-family:sans-serif} h1 {color:#256a58} p {font-size:16pt;line-height:1.5}",
                )
            pdf.subset_fonts()
            pdf.save(directory / filename, garbage=4, deflate=True)


if __name__ == "__main__":
    main()
