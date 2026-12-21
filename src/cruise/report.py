"""The static HTML report: one self-contained page rebuilt from the store.

A report is an ordered list of `Section`s. Each section builder takes the shared
`ReportContext` and returns zero or more sections; the page puts a sticky jump bar over
them. To add a section (Fired, Watches, Biggest moves, Market, Journeys), write a
builder and place it in `SECTION_BUILDERS`: list order is page order. No network
assets: charts are inline SVG and the one script just highlights a clicked row.
"""

import zlib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from html import escape
from pathlib import Path

from cruise.catalog import LABEL as CATALOG_LABEL
from cruise.deals import tell_apart
from cruise.detail import Package
from cruise.journey import Departure, Journey
from cruise.journey_source import JOURNEY_PREFIX
from cruise.journey_verify import SEARCH_NAME as VERIFY_NAME
from cruise.market import market_html
from cruise.output import earlier_note
from cruise.queries import Search
from cruise.regions import region_name
from cruise.repository import (
    SEARCH_CABIN,
    ClassSeries,
    Firing,
    Repository,
    SailingSeries,
)
from cruise.saved_journeys import SavedJourney
from cruise.ticker import parse_status
from cruise.watches import Condition, Watch, condition_label

REPORT_NAME = "report.html"
_W, _H = 720, 240
_PAD_L, _PAD_R, _PAD_T, _PAD_B = 56, 12, 12, 28


@dataclass(frozen=True)
class Section:
    """One block of the page.

    Attributes:
        id: Anchor id; the jump bar links to `#id`.
        title: Jump bar label and heading.
        body: Trusted HTML (already escaped) for the section's content.
    """

    id: str
    title: str
    body: str


@dataclass(frozen=True)
class ReportContext:
    """What every section builder reads.

    Attributes:
        repo: The store.
        searches: The saved Searches still in `queries.toml`, in order.
        runs: Every look (not catalog, verify or Journey runs) as (run id, start time),
            oldest first.
        ports_review: Lines naming Ports to check (`ports.review_lines`), may be empty.
        watches: The saved Watches still in `queries.toml`, in order.
        paused: Names of the Paused queries (shown on the jump bar only).
        journeys: The saved Journeys to show, in order (Paused ones left out).
    """

    repo: Repository
    searches: list[Search]
    runs: list[tuple[int, datetime]]
    ports_review: list[str]
    watches: list[Watch] = field(default_factory=list)
    paused: list[str] = field(default_factory=list)
    journeys: list[SavedJourney] = field(default_factory=list)


SectionBuilder = Callable[[ReportContext], list[Section]]


def _money(amount: float) -> str:
    return f"${amount:,.0f}"


def _delta(now: int, before: int) -> str:
    diff = now - before
    if diff == 0:
        return '<span class="mute">no change</span>'
    cls = "down" if diff < 0 else "up"
    sign = "-" if diff < 0 else "+"
    pct = abs(diff) / before * 100
    return f'<span class="{cls}">{sign}${abs(diff):,} ({sign}{pct:.0f}%)</span>'


def _spark(prices: list[int], w: int = 110, h: int = 24) -> str:
    if len(prices) < 2:  # noqa: PLR2004  (a line needs two points)
        return ""
    lo, hi = min(prices), max(prices)
    span = (hi - lo) or 1
    pts = " ".join(
        f"{i / (len(prices) - 1) * (w - 4) + 2:.1f},"
        f"{h - 2 - (p - lo) / span * (h - 4):.1f}"
        for i, p in enumerate(prices)
    )
    color = (
        "#15803d"
        if prices[-1] < prices[0]
        else "#b91c1c"
        if prices[-1] > prices[0]
        else "#64748b"
    )
    return (
        f'<svg class="spark" width="{w}" height="{h}">'
        f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="1.5"/>'
        "</svg>"
    )


def _tags(status: str, package: Package | None = None) -> str:
    parsed = parse_status(status)
    out = ""
    if package is not None and package.is_cruisetour:
        out += f'<span class="tag">{escape(package.label)}</span>'
    if "resident-rate" in parsed:
        out += '<span class="tag res">Resident Rate</span>'
    if "sold-out" in parsed:
        out += '<span class="tag">Sold Out</span>'
    return out


def _marker(kind: str, cx: float, cy: float) -> str:
    """A Firing marker whose shape tells the condition kind (ring if none fits).

    Price is a diamond, per night a square, discount a triangle, status a cross, any
    drop a downward triangle, below first or lowest a hexagon and new a plus.
    """
    x, y = cx, cy
    shape = "drop" if kind.startswith("drop") else kind
    shape = "below" if shape.startswith("below") else shape
    shapes = {
        "price": f'<polygon points="{x},{y - 6} {x + 6},{y} {x},{y + 6} {x - 6},{y}"/>',
        "per_night": f'<rect x="{x - 5}" y="{y - 5}" width="10" height="10"/>',
        "discount": f'<polygon points="{x},{y - 6} {x + 6},{y + 5} {x - 6},{y + 5}"/>',
        "status": _stroke(
            f"M{x - 5},{y - 5}L{x + 5},{y + 5}M{x - 5},{y + 5}L{x + 5},{y - 5}"
        ),
        "drop": f'<polygon points="{x - 6},{y - 5} {x + 6},{y - 5} {x},{y + 6}"/>',
        "below": (
            f'<polygon points="{x - 6},{y} {x - 3},{y - 5} {x + 3},{y - 5} '
            f'{x + 6},{y} {x + 3},{y + 5} {x - 3},{y + 5}"/>'
        ),
        "new": _stroke(f"M{x - 6},{y}L{x + 6},{y}M{x},{y - 6}L{x},{y + 6}"),
    }
    return shapes.get(shape, f'<circle cx="{x}" cy="{y}" r="5" fill="none"/>')


def _stroke(path: str) -> str:
    return f'<path d="{path}" fill="none"/>'


def _chart(
    series: list[SailingSeries],
    run_ids: list[int],
    threshold: int | None = None,
    firings: list[Firing] | None = None,
    latest_run: int | None = None,
) -> str:
    """Price over time: bold cheapest-per-look line over faded per-Sailing lines.

    A Watch adds a dashed labelled `threshold` line and a marker per Firing: the
    latest run's always show, any other only while its Sailing is highlighted.
    """
    firings = firings or []
    prices = [p.price for s in series for p in s.points]
    prices += [f.price for f in firings] + ([threshold] if threshold else [])
    lo, hi = min(prices), max(prices)
    span = (hi - lo) or 1
    inner_w, inner_h = _W - _PAD_L - _PAD_R, _H - _PAD_T - _PAD_B
    slot = {run: i for i, run in enumerate(run_ids)}

    def x(run: int) -> float:
        if len(run_ids) == 1:
            return _PAD_L + inner_w / 2
        return _PAD_L + slot[run] / (len(run_ids) - 1) * inner_w

    def y(price: int) -> float:
        return _PAD_T + inner_h - (price - lo) / span * inner_h

    parts = [f'<svg class="chart" viewBox="0 0 {_W} {_H}" role="img">']
    parts.extend(
        f'<line class="grid" x1="{_PAD_L}" x2="{_W - _PAD_R}" '
        f'y1="{y(tick):.1f}" y2="{y(tick):.1f}"/>'
        f'<text class="axis" x="{_PAD_L - 6}" y="{y(tick) + 4:.1f}" '
        f'text-anchor="end">{_money(tick)}</text>'
        for tick in (lo, (lo + hi) // 2, hi)
    )
    for s in series:
        coords = " ".join(f"{x(p.run_id):.1f},{y(p.price):.1f}" for p in s.points)
        dots = "".join(
            f'<circle cx="{x(p.run_id):.1f}" cy="{y(p.price):.1f}" r="3"/>'
            for p in s.points
            if len(s.points) == 1
        )
        parts.append(
            f'<g class="sailing" data-sailing="{s.sailing_id}">'
            f'<polyline points="{coords}" fill="none"/>{dots}</g>'
        )
    cheapest = []
    for run in run_ids:
        at_run = [p.price for s in series for p in s.points if p.run_id == run]
        if at_run:
            cheapest.append((run, min(at_run)))
    coords = " ".join(f"{x(r):.1f},{y(p):.1f}" for r, p in cheapest)
    dots = "".join(
        f'<circle cx="{x(r):.1f}" cy="{y(p):.1f}" r="3.5"/>' for r, p in cheapest
    )
    parts.append(
        f'<g class="cheapest"><polyline points="{coords}" fill="none"/>{dots}</g>'
    )
    if threshold is not None:
        parts.append(
            f'<line class="threshold" x1="{_PAD_L}" x2="{_W - _PAD_R}" '
            f'y1="{y(threshold):.1f}" y2="{y(threshold):.1f}"/>'
            f'<text class="axis" x="{_W - _PAD_R}" y="{y(threshold) - 4:.1f}" '
            f'text-anchor="end">≤ {_money(threshold)}</text>'
        )
    for f in firings:
        kind = Condition.from_key(f.condition).kind
        old = "" if f.run_id == latest_run else " old"
        parts.append(
            f'<g class="fm{old}" data-sailing="{f.sailing_id}">'
            f"<title>{escape(condition_label(f.condition))}</title>"
            f"{_marker(kind, round(x(f.run_id), 1), round(y(f.price), 1))}</g>"
        )
    parts.append("</svg>")
    return "".join(parts)


def _label(s: SailingSeries, by_series: bool = False, mark: str = "") -> str:
    when = f"{s.start_date:%b} {s.start_date.day}, {s.start_date.year}"
    series = f" · {escape(s.cabin_class)} {escape(s.rate_type)}" if by_series else ""
    return f"{escape(s.ship_name)} · {when} · {s.nights}n{series}{escape(mark)}"


def _marks(series: list[SailingSeries]) -> list[str]:
    """The `#` that tells look-alike deals apart (the route cell already shows ends)."""
    return tell_apart(
        [
            (
                (s.ship_name, s.start_date, s.nights, s.start_port_name, s.cabin_class,
                 s.rate_type),
                s.end_port_name,
                s.fastdeal,
            )
            for s in series
        ],
        shows_end=True,
    )  # fmt: skip


def _row(s: SailingSeries, by_series: bool = False, mark: str = "") -> str:
    prices = [p.price for p in s.points]
    now = s.points[-1]
    change = _delta(now.price, prices[-2]) if len(prices) > 1 else ""
    return (
        f'<tr data-sailing="{s.sailing_id}">'
        f"<td>{_label(s, by_series, mark)}{_tags(now.status_tags, s.package)}</td>"
        f"<td>{escape(s.line)}: {escape(s.start_port_name)} → "
        f"{escape(s.end_port_name)}</td>"
        f'<td class="num">{_money(now.price)}</td>'
        f'<td class="num">{_money(now.price / s.nights)}</td>'
        f'<td class="num">{change}</td>'
        f"<td>{_spark(prices)}</td></tr>"
    )


def _threshold(watch: Watch) -> int | None:
    """The price line a Watch draws: its lowest price condition, if it has one."""
    prices = [int(c.value) for c in watch.conditions if c.kind == "price"]
    return min(prices) if prices else None


def _search_section(
    ctx: ReportContext, search: Search, watch: Watch | None = None
) -> Section:
    series = [s for s in ctx.repo.search_history(search.name) if s.points]
    anchor = f"{'watch' if watch else 'search'}-{search.name}"
    if not series:
        return Section(anchor, search.name, '<p class="mute">No Sailings yet.</p>')
    latest_run = ctx.runs[-1][0]
    current = [s for s in series if s.points[-1].run_id == latest_run] or series
    current.sort(key=lambda s: (s.points[-1].price, s.points[-1].price / s.nights))
    by_series = len({s.sailing_id for s in current}) < len(current)
    rows = "".join(
        _row(s, by_series, mark)
        for s, mark in zip(current, _marks(current), strict=True)
    )
    chart = _chart(series, [r for r, _ in ctx.runs])
    note = ""
    if watch:
        chart = _chart(
            series,
            [r for r, _ in ctx.runs],
            _threshold(watch),
            ctx.repo.firings(watch=watch.name),
            latest_run,
        )
        note = " · fires on " + escape(
            ", ".join(condition_label(c.key) for c in watch.conditions)
        )
    body = (
        f'<p class="mute">{len({s.sailing_id for s in current})} Sailings · click a row to highlight it'
        f"{note}</p>"
        f'<div class="card">{chart}'
        "<table><thead><tr><th>Sailing</th><th>Route</th>"
        '<th class="num">Now</th><th class="num">/night</th>'
        '<th class="num">Since last look</th><th>History</th></tr></thead>'
        f"<tbody>{rows}</tbody></table></div>"
    )
    return Section(anchor, search.name, body)


def ports_section(ctx: ReportContext) -> list[Section]:
    """Unchecked or coordinate-less Ports, at the top; nothing when all are fine."""
    if not ctx.ports_review:
        return []
    lines = "<br>".join(escape(line) for line in ctx.ports_review)
    return [Section("ports", "Ports to check", f'<div class="card">{lines}</div>')]


_EXPLAIN = (
    "A Firing is a Watch's condition turning true for a Sailing. “again” means the "
    "price fell below its last Firing; Sailings that stay true are not repeated here."
)


def _sailing_cell(f: Firing, mark: str = "") -> str:
    when = f"{f.start_date:%b} {f.start_date.day}, {f.start_date.year}"
    flag = '<span class="tag res">may need residency proof</span>' if f.resident else ""
    cruisetour = _tags("", f.package)
    return (
        f"{escape(f.ship_name)} · {when} · {f.nights}n · {escape(f.cabin_class)}"
        f"{escape(mark)}{flag}{cruisetour}"
    )


def fired_section(ctx: ReportContext) -> list[Section]:
    """The Fired this run table, right under the Ports review; none with no Watches."""
    if not ctx.watches or not ctx.runs:
        return []
    run_id = ctx.runs[-1][0]
    fired = ctx.repo.firings(run_id=run_id)
    prices = {
        (w.name, s.sailing_id, s.cabin_class, s.rate_type): [p.price for p in s.points]
        for w in ctx.watches
        for s in ctx.repo.search_history(w.name)
    }
    marks = tell_apart(
        [
            (
                (
                    f.watch,
                    f.condition,
                    f.ship_name,
                    f.start_date,
                    f.nights,
                    f.cabin_class,
                ),
                f.end_port_name,
                f.fastdeal,
            )
            for f in fired
        ]
    )
    rows = "".join(
        f"<tr><td>{escape(f.watch)}</td><td>{_sailing_cell(f, mark)}</td>"
        f"<td>{escape(condition_label(f.condition))}"
        f'<span class="mute">{escape(earlier_note(f))}</span></td>'
        f'<td class="num">{_money(f.price)}</td>'
        f'<td class="num">{_money(f.per_night)}</td>'
        f"<td>{_spark(prices.get((f.watch, f.sailing_id, f.cabin_class, f.rate_type), []))}"
        f"{'<span class="tag">again</span>' if f.again else ''}</td></tr>"
        for f, mark in zip(fired, marks, strict=True)
    )
    table = (
        "<table><thead><tr><th>Watch</th><th>Sailing</th><th>Condition</th>"
        '<th class="num">Price</th><th class="num">/night</th><th>History</th></tr>'
        f"</thead><tbody>{rows}</tbody></table>"
        if fired
        else '<p class="mute">Nothing fired this run.</p>'
    )
    still = len(ctx.repo.still_firing(run_id))
    quiet = f'<p class="mute">{still} still firing (not repeated).</p>' if still else ""
    body = f'<p class="mute">{_EXPLAIN}</p><div class="card">{table}</div>{quiet}'
    return [Section("fired", "Fired this run", body)]


def watch_sections(ctx: ReportContext) -> list[Section]:
    """One section per saved Watch, in `queries.toml` order."""
    return [_search_section(ctx, w.search, w) for w in ctx.watches]


def search_sections(ctx: ReportContext) -> list[Section]:
    """One section per saved Search, in `queries.toml` order."""
    return [_search_section(ctx, s) for s in ctx.searches]


_MOVES_SHOWN = 10


def _move(series: ClassSeries) -> tuple[float, str] | None:
    """(abs % change, row html) for a series that moved in the latest run, else None."""
    if len(series.points) < 2 or "sold-out" in parse_status(  # noqa: PLR2004
        series.points[-1].status_tags
    ):
        return None
    prices = [p.price for p in series.points]
    now, before = prices[-1], prices[-2]
    if now == before:
        return None
    region = region_name(series.region_id)
    when = f"{series.start_date:%b} {series.start_date.day}, {series.start_date.year}"
    row = (
        f"<tr><td>{escape(series.ship_name)} · {when} · {series.nights}n"
        f"{_tags(series.points[-1].status_tags)}</td>"
        f"<td>{escape(series.line)}</td><td>{escape(region)}</td>"
        f"<td>{escape(series.cabin_class)}</td>"
        f'<td class="num">{_money(now)}</td><td class="num">{_delta(now, before)}</td>'
        f"<td>{_spark(prices)}</td></tr>"
    )
    return abs(now - before) / before, row


def _look_series(ctx: ReportContext) -> list[ClassSeries]:
    """The latest look's class series, each on its looks only (not other run kinds)."""
    looks = {run_id for run_id, _ in ctx.runs}
    return [
        replace(s, points=[p for p in s.points if p.run_id in looks])
        for s in ctx.repo.class_series(ctx.runs[-1][0])
    ]


def moves_section(ctx: ReportContext) -> list[Section]:
    """Sailings whose price changed most in the latest look, with sparklines."""
    moves = (
        sorted(
            (m for s in _look_series(ctx) if (m := _move(s))),
            key=lambda m: -m[0],
        )
        if ctx.runs
        else []
    )
    if not moves:
        body = (
            '<p class="mute">No price changes yet: they show after a second look.</p>'
        )
    else:
        rows = "".join(row for _, row in moves[:_MOVES_SHOWN])
        body = (
            '<div class="card"><table><thead><tr><th>Sailing</th><th>Line</th>'
            '<th>Region</th><th>Cabin</th><th class="num">Now</th>'
            '<th class="num">Since last look</th><th>History</th></tr></thead>'
            f"<tbody>{rows}</tbody></table></div>"
        )
    return [Section("moves", "Biggest moves", body)]


def market_section(ctx: ReportContext) -> list[Section]:
    """The four Market views over every stored Sailing's latest cheapest-class Deal."""
    runs = ctx.repo.runs()
    today = runs[-1][1].astimezone().date() if runs else date.min
    return [
        Section(
            "market", "Market", market_html(ctx.repo.market_rows(SEARCH_CABIN), today)
        )
    ]


_PX_PER_DAY = 24  # one scale for every strip, so lengths compare across Journeys
_LINE_COLORS = (
    "#1f3a8a",
    "#0e7490",
    "#b45309",
    "#7c3aed",
    "#be123c",
    "#4d7c0f",
    "#0f766e",
    "#a21caf",
)


def _line_color(line: str) -> str:
    """A stable colour per cruise line (the same line is the same colour everywhere)."""
    return _LINE_COLORS[zlib.crc32(line.encode()) % len(_LINE_COLORS)]


def _day(value: date) -> str:
    return f"{value:%b} {value.day}, {value.year}"


def _block(leg: Departure) -> str:
    """One Sailing: a coloured block as wide as its nights."""
    route = f"{leg.start_port_name} → {leg.end_port_name}"
    notes = []
    if leg.transfer_km:
        notes.append(f"Transfer {leg.transfer_km:.0f} km from {leg.transfer_from}")
    if leg.resident:
        notes.append("Resident Rate ⚑")
    if leg.package is not None and leg.package.is_cruisetour:
        notes.append(leg.package.label)
    if leg.met:
        notes.append(f"Port of call: {'; '.join(leg.met)}")
    cabin = f" {leg.cabin}" if leg.cabin else ""
    detail = f"{leg.nights}n · {_money(leg.price)}{cabin}{' ⚑' if leg.resident else ''}"
    tip = f"{leg.ship_name} ({leg.line}) · {_day(leg.depart)}"
    extra = "".join(f"<br>{escape(n)}" for n in notes)
    return (
        f'<div class="blk" title="{escape(tip)}" style="width:'
        f'{leg.nights * _PX_PER_DAY}px;background:{_line_color(leg.line)}">'
        f"<b>{escape(route)}</b><br>{detail} · {escape(leg.line)}{extra}</div>"
    )


def _gap(days: int, leg: Departure) -> str:
    """Days ashore before `leg`: a hatched gap as wide as the days."""
    where = leg.transfer_from or leg.start_port_name
    km = f" · {leg.transfer_km:.0f} km" if leg.transfer_km else ""
    tip = f"{days} days ashore in {where}{km}"
    return (
        f'<div class="gap" title="{escape(tip)}" style="width:'
        f'{days * _PX_PER_DAY}px">{days}d{km}</div>'
    )


def _strip(rank: int, name: str, journey: Journey) -> str:
    parts: list[str] = []
    ashore = [0, *journey.days_ashore]
    for leg, days in zip(journey.legs, ashore, strict=True):
        if days:
            parts.append(_gap(days, leg))
        parts.append(_block(leg))
    tags = ""
    if journey.has_resident:
        tags += '<span class="tag res">Resident Rate</span>'
    packages = [leg.package for leg in journey.legs if leg.package is not None]
    tags += "".join(
        f'<span class="tag">{escape(p.label)}</span>'
        for p in packages
        if p.is_cruisetour
    )
    km = f" · Transfer {journey.transfer_km:.0f} km" if journey.transfer_km else ""
    end = (
        f"{_day(journey.arrival)} · {journey.end_transfer_km:.0f} km to "
        f"{journey.end_name}"
        if journey.end_transfer_km
        else _day(journey.arrival)
    )
    split = (
        f" ({_money(journey.sailings_cost)} sailings + "
        f"{_money(journey.ashore_cost)} ashore)"
        if journey.ashore_cost
        else ""
    )
    return (
        '<div class="jr">'
        f"<div><b>{rank}. {escape(name)}</b> "
        f'<span class="mute">{_money(journey.cost_per_night)}/night · '
        f"{_money(journey.cost)}{split} · {journey.total_days} days{km}</span>"
        f"{tags}</div>"
        f'<div class="bar">{"".join(parts)}</div>'
        f'<div class="dates mute" style="width:{journey.total_days * _PX_PER_DAY}px">'
        f"<span>{_day(journey.first_departure)}</span><span>{escape(end)}</span></div>"
        "</div>"
    )


def journeys_section(ctx: ReportContext) -> list[Section]:
    """One strip per stored Journey of every saved, unpaused Journey search."""
    saved = [j for j in ctx.journeys if not j.paused]
    if not saved:
        return []
    parts = [
        '<p class="mute">Each Journey on its own strip, one scale for all: blocks are '
        "Sailings coloured by line, hatched gaps are days ashore. Hover a block for "
        "the ship and date.</p>"
    ]
    for entry in saved:
        stored = ctx.repo.latest_journeys(entry.name)
        if stored is None:
            note = '<p class="mute">Not run yet: the next look runs it.</p>'
            strips = ""
        else:
            note = (
                f'<p class="mute">As of {_day(stored.when.date())}'
                f"{'' if stored.journeys else ': no Journeys found.'}</p>"
            )
            strips = "".join(
                _strip(rank, entry.name, journey)
                for rank, journey in enumerate(stored.journeys, start=1)
            )
        parts.append(
            f'<div class="card"><h3>{escape(entry.name)}</h3>{note}'
            f'<div class="scroll">{strips}</div></div>'
        )
    return [Section("journeys", "Journeys", "".join(parts))]


# Page order. Fired and Watches come before Searches; Biggest moves, Market and
# Journeys after.
SECTION_BUILDERS: tuple[SectionBuilder, ...] = (
    ports_section,
    fired_section,
    watch_sections,
    search_sections,
    moves_section,
    market_section,
    journeys_section,
)

_CSS = """
:root{--ink:#1d2433;--mute:#6b7385;--line:#e3e6ec;--ok:#15803d}
*{box-sizing:border-box}
body{margin:0;font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
color:var(--ink);background:#f6f7f9}
nav{position:sticky;top:0;z-index:5;background:#0f172a;padding:8px 20px;display:flex;
gap:6px;flex-wrap:wrap;align-items:center}
nav .paused{margin-left:auto;color:#94a3b8;font-size:12px}
nav b{color:#fff;margin-right:12px}
nav a{color:#cbd5e1;text-decoration:none;padding:3px 9px;border-radius:6px;
background:#1e293b}
main{max-width:1280px;margin:0 auto;padding:20px 20px 80px}
h2{margin:28px 0 6px;border-bottom:2px solid var(--ink);padding-bottom:4px;
scroll-margin-top:60px}
.card{background:#fff;border:1px solid var(--line);border-radius:8px;padding:12px 14px}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:4px 8px;border-bottom:1px solid var(--line);
white-space:nowrap}
th{font-size:12px;color:var(--mute);text-transform:uppercase}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mute{color:var(--mute)}.down{color:var(--ok)}.up{color:#b91c1c}
.tag{display:inline-block;padding:0 6px;border-radius:9px;font-size:11px;
background:#eef2ff;color:#3730a3;margin-left:4px}
.tag.res{background:#fef9c3;color:#854d0e}
tbody tr{cursor:pointer}tbody tr.sel{background:#eff6ff}
.chart{width:100%;height:auto}
.chart .grid{stroke:#eee}.chart .axis{font-size:11px;fill:var(--mute)}
.chart .sailing polyline{stroke:#94a3b8;stroke-width:1;opacity:.35}
.chart .sailing circle{fill:#94a3b8;opacity:.35}
.chart .sailing.sel polyline{stroke:#2563eb;stroke-width:3;opacity:1}
.chart .sailing.sel circle{fill:#2563eb;opacity:1}
.chart .cheapest polyline{stroke:#0f172a;stroke-width:2.5}
.chart .cheapest circle{fill:#0f172a}
.chart .threshold{stroke:#b45309;stroke-width:1.5;stroke-dasharray:6 4}
.chart .fm polygon,.chart .fm rect{fill:#b45309;stroke:#fff}
.chart .fm path,.chart .fm circle{stroke:#b45309;stroke-width:2.5}
.chart .fm.old{display:none}.chart .fm.old.sel{display:inline}
html{scroll-behavior:smooth}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(480px,1fr));gap:12px}
.jr{margin:12px 0}
.bar{display:flex;gap:2px;margin-top:4px}
.blk{flex:none;height:56px;color:#fff;border-radius:4px;padding:3px 6px;font-size:11px;
line-height:1.25;overflow:hidden}
.gap{flex:none;height:56px;border-radius:4px;display:flex;align-items:center;
justify-content:center;font-size:11px;color:#64748b;overflow:hidden;
background:repeating-linear-gradient(45deg,#f1f5f9,#f1f5f9 4px,#e2e8f0 4px,#e2e8f0 8px)}
.dates{font-size:11px;display:flex;justify-content:space-between}
.scroll{overflow-x:auto}.heat{font-size:12px}
h3{margin:0 0 8px;font-size:14px}
"""

_JS = """
document.querySelectorAll('tr[data-sailing]').forEach(function (tr) {
  tr.addEventListener('click', function () {
    var sec = tr.closest('section');
    sec.querySelectorAll('.sel').forEach(function (e) { e.classList.remove('sel'); });
    tr.classList.add('sel');
    sec.querySelectorAll('.chart [data-sailing="' + tr.dataset.sailing + '"]')
      .forEach(function (g) { g.classList.add('sel'); });
  });
});
"""


def build_report(  # noqa: PLR0913  (the page's inputs)
    repo: Repository,
    searches: list[Search],
    ports_review: list[str] | None = None,
    watches: list[Watch] | None = None,
    *,
    paused_journeys: list[str] | None = None,
    journeys: list[SavedJourney] | None = None,
) -> str:
    """Build the whole page from what the store holds. No network.

    Args:
        repo: The store.
        searches: The Searches currently saved; history of deleted ones is dropped.
        ports_review: Ports to check, shown at the top.
        watches: The Watches currently saved.
        paused_journeys: Names of Paused Journeys.
        journeys: The saved Journeys; Paused ones get no strips.

    Returns:
        The page's HTML. Paused Searches and Watches get no section, only a name on
        the jump bar's last line.
    """
    live_searches = [s for s in searches if not s.paused]
    live_watches = [w for w in watches or [] if not w.search.paused]
    paused = [
        *(s.name for s in searches if s.paused),
        *(w.name for w in watches or [] if w.search.paused),
        *(paused_journeys or []),
    ]
    ctx = ReportContext(
        repo,
        live_searches,
        repo.look_runs((CATALOG_LABEL, VERIFY_NAME), JOURNEY_PREFIX),
        ports_review or [],
        live_watches,
        paused,
        [j for j in journeys or [] if not j.paused],
    )
    sections = [sec for build in SECTION_BUILDERS for sec in build(ctx)]
    links = "".join(
        f'<a href="#{escape(s.id)}">{escape(s.title)}</a>' for s in sections
    )
    if paused:
        links += f'<span class="paused">Paused: {escape(", ".join(paused))}</span>'
    body = "".join(
        f'<section id="{escape(s.id)}"><h2>{escape(s.title)}</h2>{s.body}</section>'
        for s in sections
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f"<title>Cruise report</title><style>{_CSS}</style></head><body>"
        f"<nav><b>Cruise report</b>{links}</nav><main>{body}</main>"
        f"<script>{_JS}</script></body></html>"
    )


def write_report(  # noqa: PLR0913  (the page's inputs)
    store: Path,
    repo: Repository,
    searches: list[Search],
    ports_review: list[str] | None = None,
    watches: list[Watch] | None = None,
    *,
    paused_journeys: list[str] | None = None,
    journeys: list[SavedJourney] | None = None,
) -> Path:
    """Rebuild `report.html` in the store, overwriting the last one.

    Args:
        store: The store directory.
        repo: The store's database.
        searches: The Searches currently saved.
        ports_review: Ports to check, shown at the top.
        watches: The Watches currently saved.
        paused_journeys: Names of Paused Journeys.
        journeys: The saved Journeys.

    Returns:
        The report's path.
    """
    path = store / REPORT_NAME
    path.write_text(
        build_report(
            repo,
            searches,
            ports_review,
            watches,
            paused_journeys=paused_journeys,
            journeys=journeys,
        ),
        encoding="utf-8",
    )
    return path
