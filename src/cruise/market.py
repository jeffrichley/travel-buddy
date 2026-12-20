"""The report's Market views: pure HTML over `MarketRow`s, no store access.

Four views over each Sailing's latest cheapest-class Deal (Sold Out and departed
Sailings left out): Deals by region x month, median price per night by region x month,
discount distribution, discount by region. Charts are inline SVG or plain tables.
"""

from collections import defaultdict
from collections.abc import Callable
from datetime import date
from html import escape
from statistics import median

from cruise.regions import region_name as _region
from cruise.repository import MarketRow
from cruise.ticker import is_sold_out

EMPTY = (
    '<p class="mute">No observations yet: run `look` or `cruise catalog refresh`.</p>'
)
_BIN = 5
_MIN_BAR = 1.0


def live(rows: list[MarketRow], today: date) -> list[MarketRow]:
    """Rows still on sale: not Sold Out and not yet departed."""
    return [r for r in rows if r.start_date >= today and not is_sold_out(r.status_tags)]


def _discount(row: MarketRow) -> float | None:
    if row.discount_pct is not None:
        return float(row.discount_pct)
    if row.brochure_price:
        return (1 - row.price / row.brochure_price) * 100
    return None


def _heatmap(
    rows: list[MarketRow],
    value: Callable[[list[MarketRow]], float],
    show: Callable[[float], str],
) -> str:
    cells: dict[tuple[str, tuple[int, int]], list[MarketRow]] = defaultdict(list)
    for r in rows:
        cells[(_region(r.region_id), (r.start_date.year, r.start_date.month))].append(r)
    months = sorted({m for _, m in cells})
    regions = sorted({reg for reg, _ in cells})
    values = {k: value(v) for k, v in cells.items()}
    top = max(values.values())
    head = "".join(f"<th>{date(y, m, 1):%b %Y}</th>" for y, m in months)
    body = []
    for reg in regions:
        tds = []
        for month in months:
            group = cells.get((reg, month))
            if not group:
                tds.append('<td class="num"></td>')
                continue
            v = values[(reg, month)]
            shade = 0.12 + 0.6 * v / top
            tds.append(
                f'<td class="num heat" data-count="{len(group)}" '
                f'style="background:rgba(37,99,235,{shade:.2f})">{show(v)}</td>'
            )
        body.append(f"<tr><th>{escape(reg)}</th>{''.join(tds)}</tr>")
    return (
        f'<div class="scroll"><table class="heatmap"><thead><tr><th></th>{head}</tr>'
        f"</thead><tbody>{''.join(body)}</tbody></table></div>"
    )


def _histogram(values: list[float]) -> str:
    bins: dict[int, int] = defaultdict(int)
    for v in values:
        bins[int(max(0.0, min(v, 99.9)) // _BIN)] += 1
    tops = max(bins.values())
    n_bins = 100 // _BIN
    w, h, pad = 560, 160, 24
    bar = (w - 2 * pad) / n_bins
    parts = [f'<svg class="chart" viewBox="0 0 {w} {h + 20}" role="img">']
    for i in range(n_bins):
        count = bins.get(i, 0)
        bh = count / tops * (h - pad)
        x = pad + i * bar
        parts.append(
            f'<rect x="{x + 1:.1f}" y="{h - bh:.1f}" width="{bar - 2:.1f}" '
            f'height="{max(bh, 0):.1f}" fill="#2563eb"><title>{i * _BIN}-'
            f"{(i + 1) * _BIN}% off: {count}</title></rect>"
        )
        if i % 4 == 0:
            parts.append(
                f'<text class="axis" x="{x:.1f}" y="{h + 14}">{i * _BIN}%</text>'
            )
    parts.append("</svg>")
    return "".join(parts)


def _quartiles(values: list[float]) -> tuple[float, float, float, float, float]:
    s = sorted(values)
    last = len(s) - 1
    return (s[0], s[round(last * 0.25)], median(s), s[round(last * 0.75)], s[last])


def _box_by_region(rows: list[MarketRow]) -> str:
    groups: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        d = _discount(r)
        if d is not None:
            groups[_region(r.region_id)].append(d)
    if not groups:
        return EMPTY
    label_w, w, row_h = 130, 560, 26
    scale = (w - label_w - 10) / 100
    parts = [
        f'<svg class="chart" viewBox="0 0 {w} {row_h * len(groups) + 6}" role="img">'
    ]
    for i, reg in enumerate(sorted(groups)):
        lo, q1, mid, q3, hi = _quartiles(groups[reg])
        y = i * row_h + 4

        def x(v: float) -> float:
            return label_w + v * scale

        parts.append(
            f'<text class="axis" x="{label_w - 6}" y="{y + 14}" text-anchor="end">'
            f"{escape(reg)} ({len(groups[reg])})</text>"
            f'<line x1="{x(lo):.1f}" x2="{x(hi):.1f}" y1="{y + 10}" y2="{y + 10}" '
            'stroke="#64748b"/>'
            f'<rect x="{x(q1):.1f}" y="{y + 2}" width="{max(x(q3) - x(q1), _MIN_BAR):.1f}"'
            f' height="16" fill="#bfdbfe" stroke="#2563eb"><title>{lo:.0f}% to {hi:.0f}%,'
            f" median {mid:.0f}%</title></rect>"
            f'<line x1="{x(mid):.1f}" x2="{x(mid):.1f}" y1="{y + 2}" y2="{y + 18}" '
            'stroke="#1d4ed8" stroke-width="2"/>'
        )
    parts.append("</svg>")
    return "".join(parts)


def market_html(rows: list[MarketRow], today: date) -> str:
    """The four Market views, or an empty-state line when nothing is on sale."""
    rows = live(rows, today)
    if not rows:
        return EMPTY
    discounts = [d for r in rows if (d := _discount(r)) is not None]
    views = [
        ("Deals by region and month", _heatmap(rows, len, lambda v: f"{v:.0f}")),
        (
            "Median price per night by region and month",
            _heatmap(
                rows,
                lambda g: median(r.price / r.nights for r in g),
                lambda v: f"${v:,.0f}",
            ),
        ),
        (
            "Discount distribution",
            _histogram(discounts) if discounts else EMPTY,
        ),
        ("Discount by region", _box_by_region(rows)),
    ]
    return (
        '<div class="grid2">'
        + "".join(
            f'<div class="card"><h3>{title}</h3>{html}</div>' for title, html in views
        )
        + "</div>"
    )
