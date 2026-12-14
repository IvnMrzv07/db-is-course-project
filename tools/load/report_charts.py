"""Static report charts (PNG for the DOCX): search latency vs RPS and the write/read ramp.

    python -X utf8 tools/load/report_charts.py

Inputs: docs/coursework/stages/bottlenecks-summary/search-ramp-*.json and
docs/coursework/stages/final-report/write-read-ramp.json (tools/load/write_read_ramp.py).
Outputs: docs/coursework/stages/final-report/search-latency-rps.png and write-read-ramp.png.
Palette: reference categorical slots 1-3 (blue, orange, aqua), light surface; every series is
also direct-labelled and drawn with its own marker, so identity never depends on colour alone.
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

ROOT = Path(__file__).resolve().parents[2]
BOTTLENECKS = ROOT / "docs/coursework/stages/bottlenecks-summary"
OUT = ROOT / "docs/coursework/stages/final-report"
SERIES = ["#257de0", "#f47230", "#00b894"]
INK, MUTED, GRID = "#191919", "#666666", "#e6e6e6"
MARKERS = ["o", "s", "^"]

plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "axes.edgecolor": MUTED, "axes.labelcolor": INK,
    "xtick.color": MUTED, "ytick.color": MUTED, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True,
})


def label_end(ax, x, y, text, color_index):
    ax.annotate(text, (x, y), xytext=(6, 0), textcoords="offset points", va="center",
                color=INK, fontsize=9)


def search_chart() -> Path:
    runs = [("search-ramp-engine.json", "Elasticsearch без кешу"),
            ("search-ramp-mixed.json", "Кеш увімкнено, повторів ≤ 20 %"),
            ("search-ramp-warm-cache.json", "Усі відповіді з Redis")]
    fig, ax = plt.subplots(figsize=(8.6, 4.6), dpi=200)
    for i, (name, label) in enumerate(runs):
        steps = json.loads((BOTTLENECKS / name).read_text(encoding="utf-8"))["steps"]
        x = [s["actual_rps"] for s in steps]
        y = [s["p95_ms"] for s in steps]
        ax.plot(x, y, color=SERIES[i], linewidth=2, marker=MARKERS[i], markersize=6, label=label)
        label_end(ax, x[-1], y[-1], f"{label}: {x[-1]:.0f} зап/с, p95 " + f"{y[-1]:,.0f}".replace(",", " ") + " мс", i)
    ax.axhline(100, color=INK, linewidth=1, linestyle=(0, (4, 3)))
    ax.text(140, 108, "поріг p95 = 100 мс", color=INK, fontsize=9)
    ax.set_yscale("log")
    ax.set_xlim(0, 175)
    ax.set_xlabel("Фактичне навантаження, запитів/с")
    ax.set_ylabel("p95 затримки пошуку, мс (лог. шкала)")
    ax.legend(loc="upper left", bbox_to_anchor=(0.26, 0.86), frameon=False, fontsize=9)
    fig.tight_layout()
    path = OUT / "search-latency-rps.png"
    fig.savefig(path)
    plt.close(fig)
    return path


def ramp_chart() -> Path | None:
    source = OUT / "write-read-ramp.json"
    if not source.exists():
        return None
    data = json.loads(source.read_text(encoding="utf-8"))
    steps = data["steps"]
    labels = [s["label"] for s in steps]
    x = list(range(len(steps)))
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(8.6, 6.4), dpi=200, sharex=True,
                                      gridspec_kw={"height_ratios": [1, 1.15]})
    target = [s["target_rate"] or None for s in steps]
    committed = [s["committed_per_sec"] for s in steps]
    top.plot(x, committed, color=SERIES[0], linewidth=2, marker="o", markersize=6, label="Записано, док/с (MongoDB)")
    top.plot([i for i, t in zip(x, target) if t], [t for t in target if t], color=MUTED, linewidth=1,
             linestyle=(0, (4, 3)), marker="", label="Цільовий темп, док/с")
    for i, v in zip(x, committed):
        top.annotate(f"{v:,.0f}".replace(",", " "), (i, v), xytext=(0, 7), textcoords="offset points",
                     ha="center", fontsize=8, color=INK)
    top.set_ylabel("Запис, док/с")
    top.legend(loc="upper left", frameon=False, fontsize=9)
    top.set_ylim(0, max(committed) * 1.25)

    commit = [s["commit_p95_ms"] for s in steps]
    read95 = [s["reads"].get("p95_ms") for s in steps]
    read50 = [s["reads"].get("p50_ms") for s in steps]
    bottom.plot(x, commit, color=SERIES[1], linewidth=2, marker="s", markersize=6, label="p95 коміту батча")
    bottom.plot(x, read95, color=SERIES[0], linewidth=2, marker="o", markersize=6, label="p95 фонового читання")
    bottom.plot(x, read50, color=SERIES[2], linewidth=2, marker="^", markersize=6, label="p50 фонового читання")
    base = data.get("baseline", {})
    if base.get("p95_ms") is not None:
        bottom.axhline(base["p95_ms"], color=SERIES[0], linewidth=1, linestyle=(0, (2, 2)))
        bottom.text(0, base["p95_ms"] * 1.12, f"p95 читання без запису: {base['p95_ms']} мс", fontsize=8, color=INK)
    bottom.axhline(100, color=INK, linewidth=1, linestyle=(0, (4, 3)))
    bottom.text(len(x) - 1, 112, "100 мс", fontsize=8, color=INK, ha="right")
    bottom.set_yscale("log")
    bottom.set_ylabel("Затримка, мс (лог. шкала)")
    bottom.set_xticks(x, labels)
    bottom.set_xlabel(f"Цільовий темп запису, док/с (фонове читання {data['read_rate']} чит/с)")
    bottom.legend(loc="center left", bbox_to_anchor=(0.0, 0.69), frameon=False, fontsize=9, ncol=3)
    fig.tight_layout()
    path = OUT / "write-read-ramp.png"
    fig.savefig(path)
    plt.close(fig)
    return path


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    print(search_chart())
    print(ramp_chart())
