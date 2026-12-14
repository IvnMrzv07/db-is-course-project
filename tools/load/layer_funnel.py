"""Діаграма-лійка пропускної здатності шарів за замірами `bottlenecks.py` (Етап 14).

    python tools/load/layer_funnel.py [--src docs/coursework/stages/bottlenecks-summary]
                                      [--out docs/coursework/stages/final-defense/layer-throughput.png]

Дві панелі з власними осями (одиниці різні): шлях запису в док/с і шлях пошуку в запитах/с за p95 ≤ 100 мс.
У кожній панелі шари відсортовано від найвужчого (угорі) до найширшого; вісь логарифмічна. Потрібен matplotlib.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
BLUE, BLUE_LIGHT = '#257de0', '#9ec5f0'
TEXT, MUTED, GRID = '#191919', '#666666', '#e7e7e7'


def num(value: float) -> str:
    return f'{value:,.0f}'.replace(',', ' ')


def load(src: Path, name: str) -> dict:
    return json.loads((src / name).read_text(encoding='utf-8'))


def ramp_limit(data: dict) -> float:
    return data['max_rps_under_threshold'] or 0


def write_layers(src: Path) -> list[tuple[str, float, str]]:
    generator, rabbit = load(src, 'generator.json'), load(src, 'rabbitmq.json')['runs']
    one, three = load(src, 'shard-write-1-c4.json'), load(src, 'shard-write-3-c4.json')
    pipeline = load(src, 'pipeline-max.json')['max']
    return [
        ('Конвеєр MAX end-to-end (3 шарди)', pipeline['committed_docs_per_sec'], 'підтверджені коміти'),
        ('MongoDB, 3 шарди × 256 МБ', three['docs_per_sec'], f"1-ша хв {num(three['first_minute_docs_per_sec'])}; зависання 2PC"),
        ('MongoDB, 1 шард × 768 МБ', one['docs_per_sec'], f"1-ша хв {num(one['first_minute_docs_per_sec'])}, остання {num(one['last_minute_docs_per_sec'])}"),
        ('Генератор load-cs (1 ядро)', generator['generate_docs_per_sec'], 'CPU-bound'),
        ('RabbitMQ consume + JSON', max(run['consume_docs_per_sec'] for run in rabbit), 'prefetch 4'),
        ('RabbitMQ publish (confirms)', max(run['publish_docs_per_sec'] for run in rabbit), f"{max(run['publish_mb_per_sec'] for run in rabbit):.0f} МБ/с"),
    ]


def search_layers(src: Path) -> list[tuple[str, float, str]]:
    redis = load(src, 'redis.json')
    network = next(row for row in redis['redis_benchmark'] if row['path'] == 'network' and row['pipeline'] == 1
                   and row['value_bytes'] > 1000)
    return [
        ('Elasticsearch без кешу', ramp_limit(load(src, 'search-ramp-engine.json')), 'p95 ≤ 100 мс'),
        ('Пошук, кеш + ≤20 % повторів', ramp_limit(load(src, 'search-ramp-mixed.json')), 'p95 ≤ 100 мс'),
        ('API з теплим кешем Redis', ramp_limit(load(src, 'search-ramp-warm-cache.json')), 'p95 ≤ 100 мс'),
        ('Redis GET, redis-py (1 з\'єднання)', redis['redis_py_get']['ops_per_sec'], f"{redis['redis_py_get']['value_bytes_median'] // 1000} КБ"),
        ('Redis GET, 50 клієнтів', network['GET']['rps'], f"{network['value_bytes'] // 1000} КБ, мережа Docker"),
    ]


def panel(axis, rows, unit: str, title: str):
    rows = sorted(rows, key=lambda row: row[1])
    labels = [row[0] for row in rows][::-1]
    values = [max(row[1], 1) for row in rows][::-1]
    colors = [BLUE_LIGHT] * (len(rows) - 1) + [BLUE]
    bars = axis.barh(labels, values, color=colors, height=0.62, edgecolor='white', linewidth=2)
    axis.set_xscale('log')
    axis.set_xlim(min(values) / 2, max(values) * 12)
    for bar, (_, value, note) in zip(bars, rows[::-1]):
        axis.text(bar.get_width() * 1.12, bar.get_y() + bar.get_height() / 2,
                  f'{value:,.0f} {unit}'.replace(',', ' ') + (f'  ·  {note}' if note else ''),
                  va='center', ha='left', fontsize=9, color=TEXT)
    axis.set_title(title, loc='left', fontsize=11, color=TEXT, pad=10)
    axis.tick_params(axis='y', length=0, labelsize=9.5, colors=TEXT)
    axis.tick_params(axis='x', labelsize=8, colors=MUTED)
    axis.grid(axis='x', color=GRID, linewidth=0.8)
    axis.set_axisbelow(True)
    for side in ('top', 'right', 'left'):
        axis.spines[side].set_visible(False)
    axis.spines['bottom'].set_color(GRID)
    axis.set_xlabel(f'{unit}, логарифмічна шкала', fontsize=8.5, color=MUTED)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--src', type=Path, default=ROOT / 'docs/coursework/stages/bottlenecks-summary')
    parser.add_argument('--out', type=Path, default=ROOT / 'docs/coursework/stages/final-defense/layer-throughput.png')
    options = parser.parse_args()
    plt.rcParams['font.family'] = 'DejaVu Sans'
    figure, axes = plt.subplots(2, 1, figsize=(11, 7.6), gridspec_kw={'height_ratios': [6, 5], 'hspace': 0.55})
    panel(axes[0], write_layers(options.src), 'док/с', 'Шлях запису: від найвужчого шару до найширшого')
    panel(axes[1], search_layers(options.src), 'зап/с', 'Шлях пошуку: найбільший темп за p95 ≤ 100 мс')
    figure.text(0.01, 0.005, 'Стенд cs-sharded-replicated, 14.12.2026, один хост (Docker Desktop, WSL2, 12 ядер). '
                'Темніший стовпчик — найвужчий шар панелі. Джерело: docs/coursework/stages/bottlenecks-summary/*.json',
                fontsize=7.5, color=MUTED)
    figure.savefig(options.out, dpi=150, bbox_inches='tight', facecolor='white')
    print(options.out)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
