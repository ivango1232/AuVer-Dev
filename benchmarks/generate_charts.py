import csv

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator, FuncFormatter

from analyze_results import NAMES, OUT
from generate_data import METHODS, RATES, SIZES

COLORS = dict(snapshot="#2465B4", delta="#E07918", hybrid="#078E87")
CHARTS = (
    ("storage_comparison", "physical_bytes_mean", 2**20, "Физический объём хранения", "МиБ",
     "Вся история из 10 версий с индексами и TOAST"),
    ("creation_time_comparison", "create_ms_mean", 1, "Время создания версии", "мс",
     "Среднее для v2–v10 с фиксацией транзакции"),
    ("reconstruction_time_comparison", "replay_ms_mean", 1, "Время воспроизведения версии", "мс",
     "Среднее для v1–v10 с передачей всех строк клиенту БД"),
)


def number(value):
    digits = 2 if value < 10 else 1 if value < 1000 else 0
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def plot(rows, path, field, divisor, title, unit, subtitle, sizes=SIZES, dpi=300):
    plt.rcParams.update({"font.family": "DejaVu Sans", "text.color": "#17283E",
                         "axes.spines.top": False, "axes.spines.right": False,
                         "axes.spines.bottom": False, "axes.spines.left": False})
    fig, panels = plt.subplots(1, len(sizes), figsize=(13.2, 6.7), squeeze=False, facecolor="white")
    fig.subplots_adjust(left=.069, right=.985, bottom=.155, top=.728, wspace=.33)
    fig.text(.017, .935, title + ", " + unit, weight="bold", fontsize=21)
    fig.text(.018, .874, subtitle + "  ·  3 повтора", fontsize=13.0, color="#3D526B")
    fig.legend(handles=[Patch(facecolor=COLORS[m], label=NAMES[m]) for m in METHODS], loc="upper right",
               bbox_to_anchor=(.992, .993), ncol=3, frameon=False, handlelength=1, handletextpad=.45,
               columnspacing=1.1, fontsize=13.5)
    for ax, size in zip(panels[0], sizes, strict=True):
        ax.set_title(f"{size:,} строк".replace(",", " "), fontsize=16, pad=13, weight="bold")
        peak = max(float(rows[size, p, m][field]) / divisor for p in RATES for m in METHODS)
        for group, p in enumerate(RATES):
            for level, method in enumerate(METHODS):
                value = float(rows[size, p, method][field]) / divisor
                y = 4 * group + level
                ax.barh(y, value, height=.82, color=COLORS[method], zorder=2)
                ax.text(value + peak * .026, y, number(value), va="center", fontsize=12.8,
                        bbox=dict(facecolor="white", edgecolor="none", pad=0.3))
        ax.set_ylim(10.73, -.73)
        ax.set_yticks([1, 5, 9], [f"{p}%" for p in RATES], fontsize=13, weight="bold")
        ax.set_xlim(0, peak * 1.31)
        ax.xaxis.set_major_locator(MaxNLocator(nbins=4, steps=[1, 2, 2.5, 5, 10]))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:g}".replace(".", ",")))
        ax.tick_params(axis="both", length=0, pad=7)
        ax.tick_params(axis="x", labelsize=11, colors="#536578")
        ax.grid(axis="x", color="#E2E8ED", zorder=0)
        ax.axvline(0, color="#B5C4D0")
        for y in (3, 7):
            ax.axhline(y, color="#DFE6EF", lw=.85)
    fig.text(.018, .035, "Слева — доля изменённых строк. Для каждого размера таблицы своя шкала.",
             color="#3D526B", fontsize=12.5)
    fig.savefig(path, facecolor="white", dpi=dpi)
    plt.close(fig)


def main():
    with (OUT / "summary.csv").open(encoding="utf-8", newline="") as stream:
        rows = {(int(r["size"]), int(r["percent"]), r["method"]): r for r in csv.DictReader(stream)}
    target = OUT / "charts"
    target.mkdir(exist_ok=True)
    for filename, *config in CHARTS:
        plot(rows, target / (filename + ".png"), *config)
        print(filename, "300 DPI")


if __name__ == "__main__":
    main()
