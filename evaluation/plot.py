"""Построение векторной диаграммы по двум отчётам с одинаковым k (ReportLab)."""
import argparse
import json
from pathlib import Path

from reportlab.graphics import renderPDF
from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.shapes import Drawing, Rect, String
from reportlab.lib.colors import HexColor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).resolve().parent / "results")
    directory = parser.parse_args().directory
    reports = [json.loads((directory / f"{method}.json").read_text()) for method in ("bm25", "semantic")]
    k = reports[0]["top_k"]
    if k != reports[1]["top_k"]:
        parser.error("Значения k в отчётах должны совпадать.")
    keys = ["hit_rate_at_k", "recall_at_k", "mrr_full_ranking"]
    drawing = Drawing(480, 280)
    drawing.add(String(30, 252, f"StudyAI  /  Retrieval on {reports[0]['answerable_test_count']} answerable test questions",
                       fontSize=13, fontName="Helvetica-Bold"))
    chart = VerticalBarChart()
    chart.x, chart.y, chart.width, chart.height = 42, 52, 408, 162
    chart.data = [[r[key] for key in keys] for r in reports]
    chart.categoryAxis.categoryNames = [f"Hit Rate@{k}", f"Recall@{k}", "MRR"]
    chart.valueAxis.valueMin, chart.valueAxis.valueMax, chart.valueAxis.valueStep = 0, 1, .25
    chart.valueAxis.visibleGrid = True
    chart.valueAxis.gridStrokeColor = HexColor("#d1dbd7")
    chart.bars.strokeColor = None
    for index, (color, label) in enumerate([("#596676", "BM25"), ("#226853", "Multilingual E5")]):
        chart.bars[index].fillColor = HexColor(color)
        left = 55 + 153 * index
        drawing.add(Rect(left, 14, 10, 10, fillColor=HexColor(color), strokeColor=None))
        drawing.add(String(left + 17, 14, label, fontSize=10))
    drawing.add(chart)
    renderPDF.drawToFile(drawing, str(directory / "retrieval.pdf"))


if __name__ == "__main__":
    main()
