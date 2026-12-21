"""The SQLite store: runs, Sailings, FastDeal numbers, Price Observations, raw pages.

Schema changes are numbered migrations in `_MIGRATIONS`; `PRAGMA user_version` records
how many have run. Append a migration, never edit one.
"""

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from cruise.backup import BackupError, StoreTooNew, backup_store
from cruise.detail import RESIDENT, STANDARD, DetailPrice, Package, Stop
from cruise.journey import Journey
from cruise.journey_results import decode_journey, encode_journey
from cruise.queries import cabin_for_url
from cruise.ticker import (
    SOLD_OUT_WORDS,
    TickerRow,
    is_settled,
    is_sold_out,
    row_cabin,
)

_MIGRATIONS = [
    """
    CREATE TABLE runs (
        id INTEGER PRIMARY KEY,
        started_at TEXT NOT NULL
    );
    CREATE TABLE sailings (
        id INTEGER PRIMARY KEY,
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        ship_name TEXT NOT NULL,
        line TEXT NOT NULL,
        nights INTEGER NOT NULL,
        start_port_name TEXT NOT NULL,
        end_port_id INTEGER NOT NULL,
        end_port_name TEXT NOT NULL,
        rating REAL,
        first_run INTEGER NOT NULL REFERENCES runs(id),
        last_run INTEGER NOT NULL REFERENCES runs(id),
        UNIQUE (ship_id, start_date, start_port_id)
    );
    CREATE TABLE fastdeal_numbers (
        sailing_id INTEGER NOT NULL REFERENCES sailings(id),
        fastdeal INTEGER NOT NULL,
        first_run INTEGER NOT NULL REFERENCES runs(id),
        last_run INTEGER NOT NULL REFERENCES runs(id),
        PRIMARY KEY (sailing_id, fastdeal)
    );
    CREATE TABLE observations (
        id INTEGER PRIMARY KEY,
        sailing_id INTEGER NOT NULL REFERENCES sailings(id),
        run_id INTEGER NOT NULL REFERENCES runs(id),
        cabin_class TEXT NOT NULL,
        rate_type TEXT NOT NULL,
        member_zip TEXT,
        price INTEGER NOT NULL,
        brochure_price INTEGER,
        discount_pct INTEGER,
        status_tags TEXT NOT NULL
    );
    CREATE INDEX observations_by_sailing ON observations(sailing_id, run_id);
    CREATE TABLE search_hits (
        run_id INTEGER NOT NULL REFERENCES runs(id),
        search_name TEXT NOT NULL,
        sailing_id INTEGER NOT NULL REFERENCES sailings(id),
        PRIMARY KEY (run_id, search_name, sailing_id)
    );
    CREATE TABLE pages (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES runs(id),
        search_name TEXT NOT NULL,
        url TEXT NOT NULL,
        path TEXT NOT NULL
    );
    """,
    # 2: a Search hit remembers its cabin class (so each class is its own series).
    # '' means any class.
    """
    CREATE TABLE search_hits_new (
        run_id INTEGER NOT NULL REFERENCES runs(id),
        search_name TEXT NOT NULL,
        sailing_id INTEGER NOT NULL REFERENCES sailings(id),
        cabin_class TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (run_id, search_name, sailing_id, cabin_class)
    );
    INSERT INTO search_hits_new (run_id, search_name, sailing_id)
        SELECT run_id, search_name, sailing_id FROM search_hits;
    DROP TABLE search_hits;
    ALTER TABLE search_hits_new RENAME TO search_hits;
    """,
    # 3: which port/date ranges of departures were fetched, by run (Journey hops).
    """
    CREATE TABLE hop_fetches (
        run_id INTEGER NOT NULL REFERENCES runs(id),
        port_id INTEGER NOT NULL,
        from_date TEXT NOT NULL,
        to_date TEXT NOT NULL
    );
    """,
    # 4: the site region (`r`) a Sailing was last seen under; NULL when unknown.
    "ALTER TABLE sailings ADD COLUMN region_id INTEGER;",
    # 5: Watch state and the firing log. They hold the Sailing's natural key, not its
    # row id, and no foreign key to sailings: `reparse` rebuilds sailings and these
    # must survive it. A series is a cabin class plus a rate type.
    """
    CREATE TABLE watch_state (
        watch TEXT NOT NULL,
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        cabin_class TEXT NOT NULL,
        rate_type TEXT NOT NULL,
        condition TEXT NOT NULL,
        active INTEGER NOT NULL,
        last_price INTEGER NOT NULL,
        fired_price INTEGER,
        seen_run INTEGER NOT NULL REFERENCES runs(id),
        PRIMARY KEY (watch, ship_id, start_date, start_port_id, cabin_class,
            rate_type, condition)
    );
    CREATE TABLE firings (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES runs(id),
        watch TEXT NOT NULL,
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        cabin_class TEXT NOT NULL,
        rate_type TEXT NOT NULL,
        condition TEXT NOT NULL,
        price INTEGER NOT NULL,
        again INTEGER NOT NULL
    );
    """,
    # 6: a Watch's own price baselines per series (first, lowest and last price it saw),
    # keyed like watch_state (natural key, no foreign key); and whether a Search hit was
    # a Sold Out row (which may have no price, so no observation).
    """
    CREATE TABLE watch_baseline (
        watch TEXT NOT NULL,
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        cabin_class TEXT NOT NULL,
        rate_type TEXT NOT NULL,
        first_price INTEGER NOT NULL,
        low_price INTEGER NOT NULL,
        last_price INTEGER NOT NULL,
        first_run INTEGER NOT NULL REFERENCES runs(id),
        PRIMARY KEY (watch, ship_id, start_date, start_port_id, cabin_class, rate_type)
    );
    ALTER TABLE search_hits ADD COLUMN sold_out INTEGER NOT NULL DEFAULT 0;
    """,
    # 7: what a Sailing's detail pages said, once: the land/sea split and itinerary.
    # Keyed by the natural key with no foreign key (like watch_state), so it survives
    # `reparse`. A row means the Sailing's title was read: never fetched for again.
    """
    CREATE TABLE sailing_details (
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        land_nights INTEGER NOT NULL,
        sea_nights INTEGER NOT NULL,
        kind TEXT NOT NULL,
        itinerary TEXT,
        checked_run INTEGER NOT NULL REFERENCES runs(id),
        PRIMARY KEY (ship_id, start_date, start_port_id)
    );
    """,
    # 8: the filters a Watch last ran with (a hash), to spot a filter change.
    """
    CREATE TABLE query_meta (
        name TEXT PRIMARY KEY,
        filter_hash TEXT NOT NULL
    );
    """,
    # 9: Journey results per run: one snapshot row per Journey shown, as
    # JSON, plus a marker row per saved Journey run (so 'found none' is remembered).
    """
    CREATE TABLE journey_runs (
        run_id INTEGER NOT NULL REFERENCES runs(id),
        name TEXT NOT NULL,
        PRIMARY KEY (run_id, name)
    );
    CREATE TABLE journey_results (
        run_id INTEGER NOT NULL,
        name TEXT NOT NULL,
        rank INTEGER NOT NULL,
        journey TEXT NOT NULL,
        PRIMARY KEY (run_id, name, rank)
    );
    """,
    # 10: the Sailing key gains nights (a live crawl found one ship, date and start port
    # sold as different-length Sailings). Sailings is rebuilt EMPTY with the new unique
    # key, with its dependents (observations, FastDeal numbers, Search hits) cleared:
    # run `cruise reparse` to rebuild them from the kept pages. The natural-key tables
    # (watch_state, firings, watch_baseline, sailing_details) are rebuilt with a nights
    # column, backfilled from the old Sailing's nights; a row whose Sailing is gone drops.
    """
    CREATE TABLE watch_state_old AS SELECT x.*, s.nights AS nights
        FROM watch_state x JOIN sailings s ON s.ship_id = x.ship_id
            AND s.start_date = x.start_date AND s.start_port_id = x.start_port_id;
    CREATE TABLE firings_old AS SELECT x.*, s.nights AS nights
        FROM firings x JOIN sailings s ON s.ship_id = x.ship_id
            AND s.start_date = x.start_date AND s.start_port_id = x.start_port_id;
    CREATE TABLE watch_baseline_old AS SELECT x.*, s.nights AS nights
        FROM watch_baseline x JOIN sailings s ON s.ship_id = x.ship_id
            AND s.start_date = x.start_date AND s.start_port_id = x.start_port_id;
    CREATE TABLE sailing_details_old AS SELECT x.*, s.nights AS nights
        FROM sailing_details x JOIN sailings s ON s.ship_id = x.ship_id
            AND s.start_date = x.start_date AND s.start_port_id = x.start_port_id;
    DROP TABLE watch_state;
    DROP TABLE firings;
    DROP TABLE watch_baseline;
    DROP TABLE sailing_details;
    DELETE FROM search_hits;
    DELETE FROM observations;
    DELETE FROM fastdeal_numbers;
    DROP TABLE sailings;
    CREATE TABLE sailings (
        id INTEGER PRIMARY KEY,
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        nights INTEGER NOT NULL,
        ship_name TEXT NOT NULL,
        line TEXT NOT NULL,
        start_port_name TEXT NOT NULL,
        end_port_id INTEGER NOT NULL,
        end_port_name TEXT NOT NULL,
        rating REAL,
        first_run INTEGER NOT NULL REFERENCES runs(id),
        last_run INTEGER NOT NULL REFERENCES runs(id),
        region_id INTEGER,
        UNIQUE (ship_id, start_date, start_port_id, nights)
    );
    CREATE TABLE watch_state (
        watch TEXT NOT NULL,
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        nights INTEGER NOT NULL,
        cabin_class TEXT NOT NULL,
        rate_type TEXT NOT NULL,
        condition TEXT NOT NULL,
        active INTEGER NOT NULL,
        last_price INTEGER NOT NULL,
        fired_price INTEGER,
        seen_run INTEGER NOT NULL REFERENCES runs(id),
        PRIMARY KEY (watch, ship_id, start_date, start_port_id, nights, cabin_class,
            rate_type, condition)
    );
    INSERT INTO watch_state SELECT watch, ship_id, start_date, start_port_id, nights,
        cabin_class, rate_type, condition, active, last_price, fired_price, seen_run
        FROM watch_state_old;
    CREATE TABLE firings (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES runs(id),
        watch TEXT NOT NULL,
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        nights INTEGER NOT NULL,
        cabin_class TEXT NOT NULL,
        rate_type TEXT NOT NULL,
        condition TEXT NOT NULL,
        price INTEGER NOT NULL,
        again INTEGER NOT NULL
    );
    INSERT INTO firings SELECT id, run_id, watch, ship_id, start_date, start_port_id,
        nights, cabin_class, rate_type, condition, price, again FROM firings_old;
    CREATE TABLE watch_baseline (
        watch TEXT NOT NULL,
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        nights INTEGER NOT NULL,
        cabin_class TEXT NOT NULL,
        rate_type TEXT NOT NULL,
        first_price INTEGER NOT NULL,
        low_price INTEGER NOT NULL,
        last_price INTEGER NOT NULL,
        first_run INTEGER NOT NULL REFERENCES runs(id),
        PRIMARY KEY (watch, ship_id, start_date, start_port_id, nights, cabin_class,
            rate_type)
    );
    INSERT INTO watch_baseline SELECT watch, ship_id, start_date, start_port_id, nights,
        cabin_class, rate_type, first_price, low_price, last_price, first_run
        FROM watch_baseline_old;
    CREATE TABLE sailing_details (
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        nights INTEGER NOT NULL,
        land_nights INTEGER NOT NULL,
        sea_nights INTEGER NOT NULL,
        kind TEXT NOT NULL,
        itinerary TEXT,
        checked_run INTEGER NOT NULL REFERENCES runs(id),
        PRIMARY KEY (ship_id, start_date, start_port_id, nights)
    );
    INSERT INTO sailing_details SELECT ship_id, start_date, start_port_id, nights,
        land_nights, sea_nights, kind, itinerary, checked_run FROM sailing_details_old;
    DROP TABLE watch_state_old;
    DROP TABLE firings_old;
    DROP TABLE watch_baseline_old;
    DROP TABLE sailing_details_old;
    """,
    # 11: one stored Sailing per FastDeal # (a live crawl showed the old key merging
    # different cruise-and-land packages: 44,023 #s on 42,107 keys). `sailings` gains a
    # unique `fastdeal` (the newest # a Sailing carried; `fastdeal_numbers` still holds
    # every # it had). The natural-key tables (watch_state, watch_baseline, firings,
    # sailing_details) are keyed by that # instead: Watch state, baselines, firings and
    # details go to the newest # the old key's Sailing carried (the price a state holds is
    # one deal's, so a sibling # never inherits it as its baseline; a sibling the Watch
    # listed before gets a silent baseline from its own pages when the Watch next runs). `relinks` records which # took over which, so
    # `reparse` can redo it. An upgraded store with Sailings notes that `reparse` is due,
    # to recover the deals the old key dropped from the kept pages.
    """
    PRAGMA foreign_keys = OFF;
    CREATE TABLE sailings_new (
        id INTEGER PRIMARY KEY,
        fastdeal INTEGER NOT NULL UNIQUE,
        ship_id INTEGER NOT NULL,
        start_date TEXT NOT NULL,
        start_port_id INTEGER NOT NULL,
        nights INTEGER NOT NULL,
        ship_name TEXT NOT NULL,
        line TEXT NOT NULL,
        start_port_name TEXT NOT NULL,
        end_port_id INTEGER NOT NULL,
        end_port_name TEXT NOT NULL,
        rating REAL,
        first_run INTEGER NOT NULL REFERENCES runs(id),
        last_run INTEGER NOT NULL REFERENCES runs(id),
        region_id INTEGER
    );
    INSERT INTO sailings_new (id, fastdeal, ship_id, start_date, start_port_id, nights,
        ship_name, line, start_port_name, end_port_id, end_port_name, rating, first_run,
        last_run, region_id)
        SELECT id, CASE WHEN pick = 1 THEN deal ELSE -id END, ship_id, start_date,
            start_port_id, nights, ship_name, line, start_port_name, end_port_id,
            end_port_name, rating, first_run, last_run, region_id
        FROM (SELECT s.*, f.fastdeal AS deal,
                ROW_NUMBER() OVER (PARTITION BY f.fastdeal ORDER BY s.id) AS pick
            FROM sailings s JOIN fastdeal_numbers f ON f.sailing_id = s.id
                AND f.fastdeal = (SELECT g.fastdeal FROM fastdeal_numbers g
                    WHERE g.sailing_id = s.id ORDER BY g.last_run DESC, g.fastdeal DESC
                    LIMIT 1))
        UNION ALL
        SELECT id, -id, ship_id, start_date, start_port_id, nights, ship_name, line,
            start_port_name, end_port_id, end_port_name, rating, first_run, last_run,
            region_id
        FROM sailings WHERE id NOT IN (SELECT sailing_id FROM fastdeal_numbers);
    CREATE TABLE watch_state_new (
        watch TEXT NOT NULL,
        fastdeal INTEGER NOT NULL,
        cabin_class TEXT NOT NULL,
        rate_type TEXT NOT NULL,
        condition TEXT NOT NULL,
        active INTEGER NOT NULL,
        last_price INTEGER NOT NULL,
        fired_price INTEGER,
        seen_run INTEGER NOT NULL REFERENCES runs(id),
        PRIMARY KEY (watch, fastdeal, cabin_class, rate_type, condition)
    );
    INSERT OR IGNORE INTO watch_state_new
        SELECT x.watch, n.fastdeal, x.cabin_class, x.rate_type, x.condition, x.active,
            x.last_price, x.fired_price, x.seen_run
        FROM watch_state x
        JOIN sailings s ON s.ship_id = x.ship_id AND s.start_date = x.start_date
            AND s.start_port_id = x.start_port_id AND s.nights = x.nights
        JOIN sailings_new n ON n.id = s.id AND n.fastdeal > 0;
    CREATE TABLE watch_baseline_new (
        watch TEXT NOT NULL,
        fastdeal INTEGER NOT NULL,
        cabin_class TEXT NOT NULL,
        rate_type TEXT NOT NULL,
        first_price INTEGER NOT NULL,
        low_price INTEGER NOT NULL,
        last_price INTEGER NOT NULL,
        first_run INTEGER NOT NULL REFERENCES runs(id),
        PRIMARY KEY (watch, fastdeal, cabin_class, rate_type)
    );
    INSERT OR IGNORE INTO watch_baseline_new
        SELECT x.watch, n.fastdeal, x.cabin_class, x.rate_type, x.first_price,
            x.low_price, x.last_price, x.first_run
        FROM watch_baseline x
        JOIN sailings s ON s.ship_id = x.ship_id AND s.start_date = x.start_date
            AND s.start_port_id = x.start_port_id AND s.nights = x.nights
        JOIN sailings_new n ON n.id = s.id AND n.fastdeal > 0;
    CREATE TABLE firings_new (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES runs(id),
        watch TEXT NOT NULL,
        fastdeal INTEGER NOT NULL,
        cabin_class TEXT NOT NULL,
        rate_type TEXT NOT NULL,
        condition TEXT NOT NULL,
        price INTEGER NOT NULL,
        again INTEGER NOT NULL
    );
    INSERT INTO firings_new
        SELECT x.id, x.run_id, x.watch, n.fastdeal, x.cabin_class, x.rate_type,
            x.condition, x.price, x.again
        FROM firings x
        JOIN sailings s ON s.ship_id = x.ship_id AND s.start_date = x.start_date
            AND s.start_port_id = x.start_port_id AND s.nights = x.nights
        JOIN sailings_new n ON n.id = s.id;
    CREATE TABLE sailing_details_new (
        fastdeal INTEGER NOT NULL PRIMARY KEY,
        land_nights INTEGER NOT NULL,
        sea_nights INTEGER NOT NULL,
        kind TEXT NOT NULL,
        itinerary TEXT,
        checked_run INTEGER NOT NULL REFERENCES runs(id)
    );
    INSERT OR IGNORE INTO sailing_details_new
        SELECT n.fastdeal, x.land_nights, x.sea_nights, x.kind, x.itinerary,
            x.checked_run
        FROM sailing_details x
        JOIN sailings s ON s.ship_id = x.ship_id AND s.start_date = x.start_date
            AND s.start_port_id = x.start_port_id AND s.nights = x.nights
        JOIN sailings_new n ON n.id = s.id;
    CREATE TABLE relinks (
        run_id INTEGER NOT NULL REFERENCES runs(id),
        old_fastdeal INTEGER NOT NULL,
        new_fastdeal INTEGER NOT NULL
    );
    CREATE TABLE upgrade_notes (name TEXT PRIMARY KEY);
    INSERT INTO upgrade_notes SELECT 'reparse' WHERE EXISTS (SELECT 1 FROM sailings);
    DROP TABLE watch_state;
    DROP TABLE watch_baseline;
    DROP TABLE firings;
    DROP TABLE sailing_details;
    DROP TABLE sailings;
    ALTER TABLE sailings_new RENAME TO sailings;
    ALTER TABLE watch_state_new RENAME TO watch_state;
    ALTER TABLE watch_baseline_new RENAME TO watch_baseline;
    ALTER TABLE firings_new RENAME TO firings;
    ALTER TABLE sailing_details_new RENAME TO sailing_details;
    PRAGMA foreign_keys = ON;
    """,
    # 12: a Sailing's itinerary on its own, so one can be kept without a land/sea split
    # (`catalog itineraries` fetches them for long Sailings; verify's carry over).
    """
    CREATE TABLE itineraries (
        fastdeal INTEGER NOT NULL PRIMARY KEY,
        stops TEXT NOT NULL
    );
    INSERT INTO itineraries SELECT fastdeal, itinerary FROM sailing_details
        WHERE itinerary IS NOT NULL;
    ALTER TABLE sailing_details DROP COLUMN itinerary;
    """,
]

# Every table that keys rows by a saved query's name, and the column: `rename_query`
# rewrites each. A table that stores a query's name must be listed here.
_NAMED = (
    ("search_hits", "search_name"),
    ("pages", "search_name"),
    ("watch_state", "watch"),
    ("watch_baseline", "watch"),
    ("firings", "watch"),
    ("query_meta", "name"),
    ("journey_runs", "name"),
    ("journey_results", "name"),
)


class Missing(NamedTuple):
    """A Sailing that needs its itinerary fetched."""

    sailing_id: int
    fastdeal: int


# Two Sailings are the same route when they only differ in FastDeal # (package, price):
# Journeys keep one of them (`journey_source._cheapest_per_route`), so one itinerary
# serves them all.
_SAME_ROUTE = """t.line = s.line AND t.ship_name = s.ship_name
    AND t.start_date = s.start_date AND t.start_port_id = s.start_port_id
    AND t.end_port_id = s.end_port_id AND t.nights = s.nights"""


def _route_columns(alias: str) -> str:
    """What `_SAME_ROUTE` compares, as the columns of one tuple per Sailing."""
    cols = ("line", "ship_name", "start_date", "start_port_id", "end_port_id", "nights")
    return ", ".join(f"{alias}.{col}" for col in cols)


def _stops(text: str) -> list[Stop]:
    return [Stop(*item) for item in json.loads(text)]


_CHUNK = 400  # ids per query, under SQLite's variable cap
MARKET_FRESH_DAYS = 14  # a Sailing unseen this long before the newest run is not shown

# Which stored price the Journey search reads, for a cabin the search asks for
# (`CABINS`). `cheapest` and `inside` read the default crawl's series, `SEARCH_CABIN`
# (the site's no-`rm` rows, the cheapest class at each Sailing, which verify's settled
# price joins); a row tagged Balcony! and the like is priced for that class, and
# `inside` leaves it out. `oceanview`, `balcony` and `suite` read that class's own
# series (the `rm` crawls). All at a standard or resident rate; the pages a detail page
# links to (singles, packages, `disp N`) are other travellers' prices. The search takes
# a Sailing's latest such observation. Everything that asks "which price counts" goes
# through these.
SEARCH_CABIN = "inside"
CHEAPEST = "cheapest"
CABINS = (CHEAPEST, SEARCH_CABIN, "oceanview", "balcony", "suite")
CLASS_CABINS = (
    "oceanview",
    "balcony",
    "suite",
)  # the classes with a crawl of their own
SEARCH_RATES = (STANDARD, RESIDENT)
_SEARCH_RATES_SQL = "(" + ", ".join(f"'{rate}'" for rate in SEARCH_RATES) + ")"


def search_series(cabin: str) -> str:
    """The stored cabin class a search for `cabin` reads: `cheapest` reads inside's."""
    return SEARCH_CABIN if cabin == CHEAPEST else cabin


def priced_cabin(cabin: str, status_tags: str) -> str | None:
    """The cabin a stored row's price is for in a search for `cabin`; None: not usable.

    `cheapest` takes the row as the site priced it (its tag, else inside); `inside`
    takes only a row with no other class's tag; a class takes its own series' rows.
    """
    if cabin == CHEAPEST:
        return row_cabin(status_tags)
    if cabin == SEARCH_CABIN:
        return SEARCH_CABIN if row_cabin(status_tags) == SEARCH_CABIN else None
    return cabin


class SearchPrice(NamedTuple):
    """The price the Journey search reads for a Sailing.

    Attributes:
        price: Per person.
        resident: Whether it is a Resident Rate.
        sold_out: Whether that observation says Sold Out.
        cabin: The cabin class the price is for.
    """

    price: int
    resident: bool
    sold_out: bool
    cabin: str = SEARCH_CABIN


@dataclass(frozen=True)
class Observation:
    """One Price Observation, as stored.

    Attributes:
        run_id: The run that saw it.
        observed_at: When that run started.
        cabin_class: Cabin class: inside, oceanview, balcony or suite.
        rate_type: standard, age 55+, all included, singles or resident.
        member_zip: The member zip in force, or None.
        price: Per person, double occupancy, USD.
        status_tags: The status cell text as seen.
    """

    run_id: int
    observed_at: datetime
    cabin_class: str
    rate_type: str
    member_zip: str | None
    price: int
    status_tags: str


@dataclass(frozen=True)
class FastDealSeen:
    """A FastDeal number a Sailing has carried, and the runs that bracket it."""

    fastdeal: int
    first_run: int
    last_run: int


@dataclass(frozen=True)
class Match:
    """A Sailing as one run saw it for one Search: what `look` prints.

    Attributes:
        sailing_id: Store id.
        fastdeal: The FastDeal number seen this run.
        start_date: Sailing date.
        nights: Nights.
        line: Cruise line.
        ship_name: Ship.
        start_port_name: Departs from.
        end_port_name: Ends in.
        price: The run's price.
        discount_pct: "You Save" percent, if numeric.
        status_tags: Status cell text.
        cabin_class: The cabin class this series is for ("" when not tracked).
        rate_type: The rate type of the price ("" when unknown).
        package: The Cruisetour split once a detail page was read, else None.
    """

    sailing_id: int
    fastdeal: int | None
    start_date: date
    nights: int
    line: str
    ship_name: str
    start_port_name: str
    end_port_name: str
    price: int
    discount_pct: int | None
    status_tags: str
    cabin_class: str = ""
    rate_type: str = ""
    package: Package | None = None

    @property
    def per_night(self) -> float:
        """Price divided by nights."""
        return self.price / self.nights


@dataclass(frozen=True)
class StoredRow:
    """A Sailing with its latest price seen on one day (what Journeys chain on).

    Attributes:
        sailing_id: Store id.
        start_port_id: Row port id it departs from.
        end_port_id: Row port id it ends in.
        start_date: Sailing date.
        nights: Nights.
        line: Cruise line.
        ship_name: Ship.
        start_port_name: Departs-from label.
        end_port_name: Ends-in label.
        price: The day's latest price.
        status_tags: Status cell text with that price.
        cabin: The cabin class that price is for.
    """

    sailing_id: int
    start_port_id: int
    end_port_id: int
    start_date: date
    nights: int
    line: str
    ship_name: str
    start_port_name: str
    end_port_name: str
    price: int
    status_tags: str
    cabin: str = SEARCH_CABIN


@dataclass(frozen=True)
class WatchState:
    """One condition's state for one Watch + Sailing series.

    Attributes:
        active: Whether the condition held at the last check.
        last_price: The price at the last check.
        fired_price: The price at the last Firing, or None if it never fired.
    """

    active: bool
    last_price: int
    fired_price: int | None


@dataclass(frozen=True)
class Baseline:
    """The prices one Watch has seen for one Sailing series.

    Attributes:
        first_price: The first price the Watch saw.
        low_price: The lowest price the Watch has seen.
        last_price: The price at the Watch's last check.
        first_run: The run of the first sight.
    """

    first_price: int
    low_price: int
    last_price: int
    first_run: int


DROP_PREFIX = "drop_"  # the condition kinds that compare with the last look
EARLIER_DAYS = 30  # how far back a drop looks for the same price


@dataclass(frozen=True)
class EarlierPrice:
    """A price a series had on an earlier day.

    Attributes:
        day: The local day it was last seen.
        price: The price then.
    """

    day: date
    price: int


@dataclass(frozen=True)
class Firing:
    """A Firing, or a still-firing series, with its Sailing.

    Attributes:
        run_id: The run it fired (or was last checked) in.
        at: When that run started.
        watch: The Watch.
        condition: The condition key (see `cruise.watches`).
        sailing_id: Store id.
        start_date: Sailing date.
        nights: Nights.
        line: Cruise line.
        ship_name: Ship.
        cabin_class: The series' cabin class.
        rate_type: The series' rate type.
        price: The price at that moment.
        again: A further drop below the last Firing's price.
        package: The Cruisetour split once a detail page was read, else None.
        fastdeal: The Sailing's FastDeal number.
        end_port_name: Ends in.
        earlier: For a drop, the last time before the rise it fell from that the
            series was at this price or lower; None when it is a new low.
    """

    run_id: int
    at: datetime
    watch: str
    condition: str
    sailing_id: int
    start_date: date
    nights: int
    line: str
    ship_name: str
    cabin_class: str
    rate_type: str
    price: int
    again: bool
    package: Package | None = None
    fastdeal: int = 0
    end_port_name: str = ""
    earlier: EarlierPrice | None = None

    @property
    def per_night(self) -> float:
        """Price divided by nights."""
        return self.price / self.nights

    @property
    def resident(self) -> bool:
        """Whether it is a Resident Rate series (may need residency proof)."""
        return self.rate_type == "resident"


_FIRING_COLUMNS = """
    x.{run}, r.started_at, x.watch, x.condition, s.id, s.start_date, s.nights,
    s.line, s.ship_name, x.cabin_class, x.rate_type, {price}, {again}, s.fastdeal,
    s.end_port_name
"""
_SAILING_JOIN = """
    JOIN sailings s ON s.fastdeal = x.fastdeal
    JOIN runs r ON r.id = x.{run}
"""


def _firings(rows: list[tuple[Any, ...]]) -> list[Firing]:
    found = []
    for run_id, at, watch, cond, sid, day, nights, *rest in rows:
        line, ship, cabin, rate, price, again, deal, end = rest
        found.append(
            Firing(
                run_id,
                datetime.fromisoformat(at),
                watch,
                cond,
                sid,
                date.fromisoformat(day),
                nights,
                line,
                ship,
                cabin,
                rate,
                price,
                bool(again),
                fastdeal=deal,
                end_port_name=end,
            )
        )
    return found


@dataclass(frozen=True)
class PageRecord:
    """A raw page kept in the archive.

    Attributes:
        run_id: The run that fetched it.
        search_name: The Search it was fetched for.
        url: The URL requested.
        path: Where the archive put it, relative to the store dir.
    """

    run_id: int
    search_name: str
    url: str
    path: str


@dataclass(frozen=True)
class PricePoint:
    """A Sailing's cheapest price in one run, as one Search saw it."""

    run_id: int
    price: int
    status_tags: str


@dataclass(frozen=True)
class SailingSeries:
    """A Sailing's price in one class and rate type at each run a Search matched it.

    Attributes:
        sailing_id: Store id.
        start_date: Sailing date.
        nights: Nights.
        line: Cruise line.
        ship_name: Ship.
        start_port_name: Departs from.
        end_port_name: Ends in.
        points: One per run, oldest first.
        package: The Cruisetour split once a detail page was read, else None.
        cabin_class: The series' cabin class.
        rate_type: The series' rate type.
        fastdeal: The Sailing's FastDeal number.
    """

    sailing_id: int
    start_date: date
    nights: int
    line: str
    ship_name: str
    start_port_name: str
    end_port_name: str
    points: list[PricePoint]
    package: Package | None = None
    cabin_class: str = ""
    rate_type: str = ""
    fastdeal: int = 0


@dataclass(frozen=True)
class MarketRow:
    """A Sailing's latest cheapest-class Deal: the Market views' input.

    Attributes:
        region_id: The site region it was seen under, None when unknown.
        start_date: Sailing date.
        nights: Nights.
        price: Latest price per person.
        brochure_price: Brochure price, if known.
        discount_pct: "You Save" percent, if numeric.
        status_tags: Status cell text.
    """

    region_id: int | None
    start_date: date
    nights: int
    price: int
    brochure_price: int | None
    discount_pct: int | None
    status_tags: str


@dataclass(frozen=True)
class ClassSeries:
    """One Sailing's price in one cabin class and rate type, per run it appeared in.

    Attributes:
        sailing_id: Store id.
        start_date: Sailing date.
        nights: Nights.
        line: Cruise line.
        ship_name: Ship.
        region_id: The site region it was seen under, None when unknown.
        cabin_class: Cabin class.
        points: One per run, oldest first.
    """

    sailing_id: int
    start_date: date
    nights: int
    line: str
    ship_name: str
    region_id: int | None
    cabin_class: str
    points: list[PricePoint]


@dataclass(frozen=True)
class StoredJourneys:
    """A saved Journey's results at its latest run.

    Attributes:
        run_id: The run they were stored under.
        when: When that run started.
        journeys: The shown Journeys, best first (empty when none were found).
    """

    run_id: int
    when: datetime
    journeys: list[Journey]


def _market_deal(rows: list[tuple[Any, ...]]) -> tuple[str, MarketRow] | None:
    """A Sailing's Deal from its search-series rows (oldest first), and when it was seen.

    Each row is (sailing id, observation id, run id, rate type, price, brochure,
    discount, status, region id, start date, nights, run start).
    """
    real = [r for r in rows if r[3] == STANDARD and not is_settled(r[7])]
    if not real:
        return None
    last_run = max(r[2] for r in real)
    deal = min(
        (r for r in real if r[2] == last_run),
        key=lambda r: (r[4], r[5] is None and r[6] is None, -r[1]),
    )
    status = deal[7]
    latest = rows[-1]
    if is_sold_out(latest[7]) and latest[2] >= last_run and not is_sold_out(status):
        status = f"{status} {SOLD_OUT_WORDS}".strip()
    market = MarketRow(
        deal[8],
        date.fromisoformat(deal[9]),
        deal[10],
        deal[4],
        deal[5],
        deal[6],
        status,
    )
    return deal[11], market


def _local_now() -> datetime:
    return datetime.now()  # noqa: TID251  (names a backup in the user's own time)


class Repository:
    """Reads and writes the store's SQLite file."""

    def __init__(
        self,
        path: Path,
        *,
        say: Callable[[str], None] = lambda _line: None,
        now: Callable[[], datetime] = _local_now,
    ) -> None:
        """Open (creating and migrating) the database at `path`.

        A store that holds data is copied to `backups/` first, and `say` is told.

        Raises:
            StoreTooNew: The store's version is past this code's; it is left untouched.
            BackupError: The copy failed; the store is left unmigrated.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(_MIGRATIONS):
            self._db.close()
            raise StoreTooNew
        if 0 < version < len(_MIGRATIONS):
            try:
                made = backup_store(path, version, now())
            except BackupError:
                self._db.close()
                raise
            say(f"Backed up the store to {made} before upgrading it.")
        self._db.execute("PRAGMA foreign_keys = ON")
        for number, script in enumerate(_MIGRATIONS[version:], start=version + 1):
            self._migrate(number, script)

    def _migrate(self, number: int, script: str) -> None:
        """Run one migration and its version bump as a single transaction.

        A failure rolls the whole migration back, so the store stays as it was. A
        script that turns foreign keys off (a table rebuild) has them off for the
        transaction, since SQLite ignores that pragma inside one.
        """
        rebuild = "PRAGMA foreign_keys = OFF" in script
        if rebuild:
            self._db.execute("PRAGMA foreign_keys = OFF")
        try:
            self._db.executescript(
                f"BEGIN;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;"
            )
        except sqlite3.Error:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            self._db.close()
            raise
        if rebuild:
            self._db.execute("PRAGMA foreign_keys = ON")

    def ports_seen(self) -> dict[int, str]:
        """Every port id any Sailing starts, ends or calls at, to the site's name for it."""
        rows = self._db.execute(
            "SELECT start_port_id, start_port_name FROM sailings"
            " UNION SELECT end_port_id, end_port_name FROM sailings"
        ).fetchall()
        seen = dict(rows)
        for (text,) in self._db.execute("SELECT stops FROM itineraries"):
            for stop in _stops(text):
                if stop.is_call and stop.port_id is not None:
                    seen.setdefault(stop.port_id, stop.port)
        return seen

    def close(self) -> None:
        """Commit and close."""
        self._db.commit()
        self._db.close()

    def start_run(self, started_at: datetime) -> int:
        """Begin a run; returns its id."""
        cursor = self._db.execute(
            "INSERT INTO runs (started_at) VALUES (?)", (started_at.isoformat(),)
        )
        self._db.commit()
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def record_observation(  # noqa: PLR0913  (a row and the context it was seen in)
        self,
        run_id: int,
        row: TickerRow,
        *,
        cabin_class: str,
        rate_type: str,
        member_zip: str | None,
        region: int | None = None,
    ) -> int:
        """Upsert the row's Sailing and FastDeal number, and add its observation.

        A Sailing is one FastDeal #. A row without a price still registers the Sailing
        but adds no observation.

        Args:
            run_id: The run.
            row: The parsed ticker row.
            cabin_class: Cabin class the price is for.
            rate_type: Rate type the price is for.
            member_zip: Member zip in force, or None.
            region: The site region the page was fetched for, if one leaf region.

        Returns:
            The Sailing's store id.
        """
        self._db.execute(
            """
            INSERT INTO sailings (fastdeal, ship_id, start_date, start_port_id, nights,
                ship_name, line, start_port_name, end_port_id, end_port_name, rating,
                first_run, last_run, region_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (fastdeal) DO UPDATE SET
                ship_id = excluded.ship_id, start_date = excluded.start_date,
                start_port_id = excluded.start_port_id, nights = excluded.nights,
                ship_name = excluded.ship_name, line = excluded.line,
                start_port_name = excluded.start_port_name,
                end_port_id = excluded.end_port_id,
                end_port_name = excluded.end_port_name, rating = excluded.rating,
                last_run = excluded.last_run,
                region_id = COALESCE(excluded.region_id, region_id)
            """,
            (
                row.fastdeal,
                row.ship_id,
                row.start_date.isoformat(),
                row.start_port_id,
                row.nights,
                row.ship_name,
                row.line,
                row.start_port_name,
                row.end_port_id,
                row.end_port_name,
                row.rating,
                run_id,
                run_id,
                region,
            ),
        )
        sailing_id: int = self._db.execute(
            "SELECT id FROM sailings WHERE fastdeal = ?", (row.fastdeal,)
        ).fetchone()[0]
        self._db.execute(
            """
            INSERT INTO fastdeal_numbers (sailing_id, fastdeal, first_run, last_run)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (sailing_id, fastdeal) DO UPDATE SET last_run = excluded.last_run
            """,
            (sailing_id, row.fastdeal, run_id, run_id),
        )
        if row.price is not None:
            self._db.execute(
                """
                INSERT INTO observations (sailing_id, run_id, cabin_class, rate_type,
                    member_zip, price, brochure_price, discount_pct, status_tags)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sailing_id,
                    run_id,
                    cabin_class,
                    rate_type,
                    member_zip,
                    row.price,
                    row.brochure_price,
                    row.discount_pct,
                    row.status,
                ),
            )
        self._db.commit()
        return sailing_id

    def record_hit(
        self,
        run_id: int,
        search_name: str,
        sailing_id: int,
        cabin_class: str = "",
        *,
        sold_out: bool = False,
    ) -> None:
        """Note that `search_name` matched the Sailing in this run.

        Args:
            run_id: The run.
            search_name: The Search.
            sailing_id: The Sailing.
            cabin_class: The class series that matched; "" for any.
            sold_out: Whether the matching row was Sold Out.
        """
        self._db.execute(
            "INSERT OR IGNORE INTO search_hits"
            " (run_id, search_name, sailing_id, cabin_class, sold_out)"
            " VALUES (?, ?, ?, ?, ?)",
            (run_id, search_name, sailing_id, cabin_class, int(sold_out)),
        )
        self._db.commit()

    def record_page(self, run_id: int, search_name: str, url: str, path: str) -> None:
        """Index a raw page the archive kept."""
        self._db.execute(
            "INSERT INTO pages (run_id, search_name, url, path) VALUES (?, ?, ?, ?)",
            (run_id, search_name, url, path),
        )
        self._db.commit()

    def pages(self) -> list[PageRecord]:
        """Every kept page, in run then fetch order."""
        rows = self._db.execute(
            "SELECT run_id, search_name, url, path FROM pages ORDER BY run_id, id"
        )
        return [PageRecord(*row) for row in rows]

    def run_days(self) -> dict[int, date]:
        """The local day each run started on (a page's dates are read against it)."""
        rows = self._db.execute("SELECT id, started_at FROM runs")
        return {
            run_id: datetime.fromisoformat(started).astimezone().date()
            for run_id, started in rows
        }

    def run_member_zips(self) -> dict[int, str | None]:
        """The member zip each run's observations carry (runs with none are absent)."""
        rows = self._db.execute(
            "SELECT run_id, member_zip FROM observations GROUP BY run_id"
        )
        return dict(rows)

    def rows_since(
        self, since: datetime, port_ids: list[int], lo: date, hi: date, cabin_class: str
    ) -> list[StoredRow]:
        """Sailings departing from any of `port_ids` on `lo..hi`, priced by recent runs.

        Each Sailing carries its latest observation in the series a search for
        `cabin_class` reads (`search_series`) from runs started at or after `since` (any
        kind of run); a Sailing with none, or whose latest is not priced for that cabin
        (`priced_cabin`), is left out. Only the rate types the search reads count
        (`SEARCH_RATES`).
        """
        marks = ",".join("?" * len(port_ids))
        scope = f"s.start_port_id IN ({marks}) AND s.start_date BETWEEN ? AND ?"
        return self._priced_rows(
            scope, [*port_ids, lo.isoformat(), hi.isoformat()], since, cabin_class
        )

    def rows_between(
        self, since: datetime, lo: date, hi: date, cabin_class: str
    ) -> list[StoredRow]:
        """Every Sailing departing on `lo..hi` from any Port, priced as `rows_since`."""
        scope = "s.start_date BETWEEN ? AND ?"
        return self._priced_rows(
            scope, [lo.isoformat(), hi.isoformat()], since, cabin_class
        )

    def _priced_rows(
        self, scope: str, params: list[str | int], since: datetime, cabin_class: str
    ) -> list[StoredRow]:
        rows = self._db.execute(
            f"""
            SELECT s.id, s.start_port_id, s.end_port_id, s.start_date, s.nights,
                s.line, s.ship_name, s.start_port_name, s.end_port_name,
                o.price, o.status_tags
            FROM sailings s JOIN observations o ON o.sailing_id = s.id
            WHERE {scope}
              AND o.id = (
                SELECT MAX(o2.id) FROM observations o2
                JOIN runs r2 ON r2.id = o2.run_id
                WHERE o2.sailing_id = s.id AND o2.cabin_class = ?
                  AND o2.rate_type IN {_SEARCH_RATES_SQL}
                  AND datetime(r2.started_at) >= datetime(?))
            ORDER BY s.start_date, s.id
            """,
            (*params, search_series(cabin_class), since.isoformat()),
        )
        found: list[StoredRow] = []
        for sid, sp, ep, d, *rest in rows:
            priced = priced_cabin(cabin_class, rest[-1])
            if priced is not None:
                row = StoredRow(sid, sp, ep, date.fromisoformat(d), *rest)
                found.append(replace(row, cabin=priced))
        return found

    def newest_run_with_page(
        self, search_name: str, cabin: str | None = None
    ) -> datetime | None:
        """When the newest run that kept a page under `search_name` started, if any.

        With `cabin`, only a page that fetched that class counts (by its `rm`; the
        default crawl, with none, is inside, and so is `cheapest`).
        """
        rows = self._db.execute(
            "SELECT r.started_at, p.url FROM pages p JOIN runs r ON r.id = p.run_id"
            " WHERE p.search_name = ? ORDER BY r.id DESC",
            (search_name,),
        )
        for started, url in rows:
            if cabin is None or cabin_for_url(url) == search_series(cabin):
                return datetime.fromisoformat(started)
        return None

    def clear_derived(self) -> None:
        """Drop what is rebuilt from raw pages; runs and page records stay.

        That is Sailings, FastDeal numbers, observations and Search hits.
        """
        for table in ("search_hits", "observations", "fastdeal_numbers", "sailings"):
            self._db.execute(f"DELETE FROM {table}")
        self._db.commit()

    def has_history(self, name: str) -> bool:
        """Whether the store holds anything under a saved query's name."""
        return any(
            self._db.execute(
                f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (name,)
            ).fetchone()
            for table, column in _NAMED
        )

    def rename_query(self, old: str, new: str) -> None:
        """Move all of a query's history to a new name (one transaction)."""
        if self.has_history(new):
            raise ValueError(f"the store already holds history under {new!r}")
        with self._db:
            for table, column in _NAMED:
                self._db.execute(
                    f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (new, old)
                )

    def reset_watch(self, watch: str) -> None:
        """Forget a Watch's state and baselines (not its Firings): a fresh start."""
        with self._db:
            for table in ("watch_state", "watch_baseline"):
                self._db.execute(f"DELETE FROM {table} WHERE watch = ?", (watch,))

    def filter_hash(self, name: str) -> str | None:
        """The filter hash a Watch last ran with, or None."""
        row = self._db.execute(
            "SELECT filter_hash FROM query_meta WHERE name = ?", (name,)
        ).fetchone()
        return None if row is None else str(row[0])

    def put_filter_hash(self, name: str, digest: str) -> None:
        """Remember the filters a Watch ran with."""
        self._db.execute(
            "INSERT OR REPLACE INTO query_meta VALUES (?, ?)", (name, digest)
        )
        self._db.commit()

    def record_detail_price(
        self,
        run_id: int,
        sailing_id: int,
        line: DetailPrice,
        *,
        member_zip: str | None,
        status_tags: str = "",
    ) -> None:
        """Record one detail-page price line as a Price Observation (sold out: none)."""
        if line.price is None:
            return
        self._db.execute(
            """
            INSERT INTO observations (sailing_id, run_id, cabin_class, rate_type,
                member_zip, price, brochure_price, discount_pct, status_tags)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sailing_id,
                run_id,
                line.cabin_class,
                line.rate_type,
                member_zip,
                line.price,
                line.brochure,
                line.savings_pct,
                status_tags,
            ),
        )
        self._db.commit()

    def search_price(
        self, sailing_id: int, cabin: str = CHEAPEST
    ) -> SearchPrice | None:
        """The price a Journey search for `cabin` would read for a Sailing, any run.

        Returns:
            The latest observation in the search's series (`search_series`,
            `SEARCH_RATES`), or None when there is none. Its cabin is the one it is
            priced for (`priced_cabin`; a row `inside` leaves out still reads, as its
            own class, so a verify can mark it Sold Out).
        """
        row = self._db.execute(
            "SELECT price, rate_type, status_tags FROM observations"
            f" WHERE sailing_id = ? AND cabin_class = ? AND rate_type IN {_SEARCH_RATES_SQL}"
            " ORDER BY id DESC LIMIT 1",
            (sailing_id, search_series(cabin)),
        ).fetchone()
        if row is None:
            return None
        priced = priced_cabin(cabin, row[2]) or row_cabin(row[2])
        return SearchPrice(int(row[0]), row[1] == RESIDENT, is_sold_out(row[2]), priced)

    def standard_beside(self, sailing_id: int, cabin: str = CHEAPEST) -> int | None:
        """The lowest standard price stored in the run of the search's price, if any.

        For a resident price a verify settled, that is the standard price its page
        showed beside it, in the class searched (any class for `cheapest`).
        """
        only = "" if cabin == CHEAPEST else " AND cabin_class = ?"
        row = self._db.execute(
            "SELECT MIN(price) FROM observations WHERE sailing_id = ? AND rate_type = ?"
            f"{only} AND run_id = (SELECT run_id FROM observations WHERE sailing_id = ?"
            f" AND cabin_class = ? AND rate_type IN {_SEARCH_RATES_SQL}"
            " ORDER BY id DESC LIMIT 1)",
            (
                sailing_id,
                STANDARD,
                *(() if cabin == CHEAPEST else (cabin,)),
                sailing_id,
                search_series(cabin),
            ),
        ).fetchone()
        return None if row is None or row[0] is None else int(row[0])

    def newest_priced(
        self, sailing_ids: list[int], cabin: str = CHEAPEST
    ) -> dict[int, datetime]:
        """When each Sailing's price for a search for `cabin` was stored, any run.

        A Sailing with no such observation is absent. Other classes and rate types do
        not count: they are not the price the search reads.
        """
        newest: dict[int, datetime] = {}
        for at in range(0, len(sailing_ids), _CHUNK):
            ids = sailing_ids[at : at + _CHUNK]
            marks = ",".join("?" * len(ids))
            rows = self._db.execute(
                f"""
                SELECT o.sailing_id, r.started_at FROM observations o
                    JOIN runs r ON r.id = o.run_id
                WHERE o.sailing_id IN ({marks}) AND o.cabin_class = ?
                    AND o.rate_type IN {_SEARCH_RATES_SQL}
                """,
                (*ids, search_series(cabin)),
            )
            for sailing_id, started in rows:
                seen = datetime.fromisoformat(started)
                if sailing_id not in newest or seen > newest[sailing_id]:
                    newest[sailing_id] = seen
        return newest

    def latest_fastdeal(self, sailing_id: int) -> int | None:
        """The FastDeal number the Sailing has now (its newest), None if unknown.

        A store upgraded from before one-Sailing-per-deal and not yet reparsed can hold a
        Sailing with no number: a placeholder below zero.
        """
        row = self._db.execute(
            "SELECT fastdeal FROM sailings WHERE id = ?", (sailing_id,)
        ).fetchone()
        return None if row is None or row[0] < 0 else int(row[0])

    def sailing_for_fastdeal(self, fastdeal: int) -> int | None:
        """The Sailing a FastDeal number belongs to (now or once), or None."""
        row = (
            self._db.execute(
                "SELECT id FROM sailings WHERE fastdeal = ?", (fastdeal,)
            ).fetchone()
            or self._db.execute(
                "SELECT sailing_id FROM fastdeal_numbers WHERE fastdeal = ?"
                " ORDER BY last_run DESC LIMIT 1",
                (fastdeal,),
            ).fetchone()
        )
        return None if row is None else int(row[0])

    def needs_reparse(self) -> bool:
        """Whether the store was upgraded to key Sailings by FastDeal # and not reparsed."""
        return (
            self._db.execute(
                "SELECT 1 FROM upgrade_notes WHERE name = 'reparse'"
            ).fetchone()
            is not None
        )

    def reparsed(self) -> None:
        """Note that a reparse finished: the upgrade note goes away."""
        self._db.execute("DELETE FROM upgrade_notes WHERE name = 'reparse'")
        self._db.commit()

    def relink_renumbered(
        self, run_id: int, *, regions: tuple[int, ...] | None, first: date, last: date
    ) -> int:
        """After a finished catalog run, let a new FastDeal # take over a renumbered Sailing.

        An old Sailing is a candidate when the run did not see it though its scope
        (`regions`, None for all, and the start dates `first..last`) covers it. A
        Sailing first seen in this run is a candidate too. Ship, start date, both Ports
        and nights group them; a group with exactly one of each is one Sailing that was
        renumbered: the new # takes over the old Sailing, with its history, Watch
        state and details. Only when no other deal is stored on that route (an earlier
        one, or one the run listed too): then the new # might be a package of its own.
        Anything else stays as it is.

        Args:
            run_id: The catalog run that finished.
            regions: The leaf regions the crawl covered, or None for every region.
            first: The first start date the crawl covered.
            last: The last start date the crawl covered.

        Returns:
            How many Sailings were re-linked; 0 while a `reparse` is due, since the
            upgraded store lacks deals the kept pages still hold.
        """
        if self.needs_reparse():
            return 0
        scope = (
            ""
            if regions is None
            else (f" AND region_id IN ({','.join('?' * len(regions))})")
        )
        extra = () if regions is None else regions
        group = "ship_id, start_date, start_port_id, end_port_id, nights"
        old: dict[tuple[Any, ...], list[int]] = {}
        for sid, *key in self._db.execute(
            f"SELECT id, {group} FROM sailings WHERE last_run < ?"
            f" AND start_date BETWEEN ? AND ?{scope}",
            (run_id, first.isoformat(), last.isoformat(), *extra),
        ):
            old.setdefault(tuple(key), []).append(sid)
        new: dict[tuple[Any, ...], list[int]] = {}
        for sid, *key in self._db.execute(
            f"SELECT id, {group} FROM sailings WHERE first_run = ?", (run_id,)
        ):
            new.setdefault(tuple(key), []).append(sid)
        crowd: dict[tuple[Any, ...], int] = {
            tuple(key): int(n)
            for *key, n in self._db.execute(
                f"SELECT {group}, COUNT(*) FROM sailings GROUP BY {group}"
            )
        }
        linked = 0
        for key, olds in old.items():
            news = new.get(key, [])
            # only these two deals on the route: another one means the new # may be a
            # package of its own, not this Sailing renumbered
            if (
                len(olds) == 1
                and len(news) == 1
                and crowd[key] == len(olds) + len(news)
            ):
                self._relink(olds[0], news[0], run_id, rekey=True)
                linked += 1
        self._db.commit()
        return linked

    def replay_relinks(self, run_id: int) -> None:
        """Redo a run's re-links on freshly rebuilt Sailings (`reparse`)."""
        rows = self._db.execute(
            "SELECT old_fastdeal, new_fastdeal FROM relinks WHERE run_id = ?", (run_id,)
        ).fetchall()
        for old_deal, new_deal in rows:
            old = self._db.execute(
                "SELECT id FROM sailings WHERE fastdeal = ?", (old_deal,)
            ).fetchone()
            new = self._db.execute(
                "SELECT id FROM sailings WHERE fastdeal = ?", (new_deal,)
            ).fetchone()
            if old is not None and new is not None:
                self._relink(old[0], new[0], run_id, rekey=False)
        self._db.commit()

    def _relink(self, old_id: int, new_id: int, run_id: int, *, rekey: bool) -> None:
        """Fold Sailing `new_id` into `old_id`, which takes over its FastDeal #."""
        old_deal, new_deal = self._deal(old_id), self._deal(new_id)
        for table in ("observations", "fastdeal_numbers"):
            self._db.execute(
                f"UPDATE {table} SET sailing_id = ? WHERE sailing_id = ?",
                (old_id, new_id),
            )
        self._db.execute(
            "UPDATE OR IGNORE search_hits SET sailing_id = ? WHERE sailing_id = ?",
            (old_id, new_id),
        )
        self._db.execute("DELETE FROM search_hits WHERE sailing_id = ?", (new_id,))
        fresh = self._db.execute(
            "SELECT ship_name, line, start_port_name, end_port_name, rating, last_run,"
            " region_id FROM sailings WHERE id = ?",
            (new_id,),
        ).fetchone()
        self._db.execute("DELETE FROM sailings WHERE id = ?", (new_id,))
        self._db.execute(
            "UPDATE sailings SET fastdeal = ?, ship_name = ?, line = ?,"
            " start_port_name = ?, end_port_name = ?, rating = ?, last_run = ?,"
            " region_id = COALESCE(?, region_id) WHERE id = ?",
            (new_deal, *fresh, old_id),
        )
        if rekey:
            for table in (
                "watch_state",
                "watch_baseline",
                "firings",
                "sailing_details",
                "itineraries",
            ):
                self._db.execute(
                    f"UPDATE OR IGNORE {table} SET fastdeal = ? WHERE fastdeal = ?",
                    (new_deal, old_deal),
                )
            self._db.execute(
                "INSERT INTO relinks (run_id, old_fastdeal, new_fastdeal)"
                " VALUES (?, ?, ?)",
                (run_id, old_deal, new_deal),
            )

    def save_package(self, run_id: int, sailing_id: int, package: Package) -> None:
        """Store the Sailing's land/sea split. The first one stays: never overwritten."""
        self._db.execute(
            """
            INSERT OR IGNORE INTO sailing_details
                (fastdeal, land_nights, sea_nights, kind, checked_run)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                self._deal(sailing_id),
                package.land_nights,
                package.sea_nights,
                package.kind,
                run_id,
            ),
        )
        self._db.commit()

    def save_itinerary(self, sailing_id: int, stops: list[Stop]) -> None:
        """Store the itinerary of a Sailing; a later one replaces it."""
        text = json.dumps(
            [[s.day, s.port, s.port_id, s.arrive, s.depart] for s in stops]
        )
        self._db.execute(
            "INSERT OR REPLACE INTO itineraries (fastdeal, stops) VALUES (?, ?)",
            (self._deal(sailing_id), text),
        )
        self._db.commit()

    def itinerary(self, sailing_id: int) -> list[Stop] | None:
        """The itinerary stored for this very Sailing, or None when never fetched."""
        row = self._db.execute(
            "SELECT stops FROM itineraries WHERE fastdeal = ?",
            (self._deal(sailing_id),),
        ).fetchone()
        return None if row is None else _stops(row[0])

    def itineraries(self, sailing_ids: list[int]) -> dict[int, list[Stop]]:
        """The itinerary of each of these Sailings: its own, else a same-route sibling's.

        The few stored itineraries are read once and matched to the Sailings' routes
        here, so a long list costs one scan, not one per chunk of ids.
        """
        if not sailing_ids:
            return {}
        by_route: dict[tuple[object, ...], list[Stop]] = {}
        own: dict[int, list[Stop]] = {}
        for sid, *route, text in self._db.execute(
            f"""
            SELECT t.id, {_route_columns("t")}, i.stops
            FROM itineraries i JOIN sailings t ON t.fastdeal = i.fastdeal
            ORDER BY t.id
            """
        ):
            stops = _stops(text)
            by_route[tuple(route)] = stops  # the newest sibling stands for the route
            own[sid] = stops
        found: dict[int, list[Stop]] = {}
        for at in range(0, len(sailing_ids), _CHUNK):
            ids = sailing_ids[at : at + _CHUNK]
            marks = ",".join("?" * len(ids))
            for sid, *route in self._db.execute(
                f"SELECT s.id, {_route_columns('s')} FROM sailings s WHERE s.id IN ({marks})",
                ids,
            ):
                served = own[sid] if sid in own else by_route.get(tuple(route))
                if served is not None:
                    found[sid] = served
        return found

    def sailings_lacking_itinerary(
        self, *, min_nights: int, today: date, fresh_days: int = MARKET_FRESH_DAYS
    ) -> list[Missing]:
        """One Sailing per route that is long, upcoming, seen lately and has no itinerary.

        Only Sailings of at least `min_nights` that depart on or after `today` and were
        last seen within `fresh_days` of the newest run (the others are gone from the
        site) count, soonest first. A route where any FastDeal # has an itinerary is
        done; otherwise its oldest stored Sailing stands for it.
        """
        rows = self._db.execute(
            f"""
            SELECT s.id, s.fastdeal, s.line, s.ship_name, s.start_date,
                s.start_port_id, s.end_port_id, s.nights, EXISTS (
                SELECT 1 FROM sailings t JOIN itineraries i ON i.fastdeal = t.fastdeal
                WHERE {_SAME_ROUTE}) AS done
            FROM sailings s JOIN runs r ON r.id = s.last_run
            WHERE s.nights >= ? AND s.start_date >= ? AND s.fastdeal > 0
              AND datetime(r.started_at) >=
                  datetime((SELECT MAX(started_at) FROM runs), ?)
            ORDER BY s.start_date, s.id
            """,
            (min_nights, today.isoformat(), f"-{fresh_days} days"),
        ).fetchall()
        # Every FastDeal # of one route is in the rows; the first of each stands for it.
        routes: dict[tuple[object, ...], Missing | None] = {}
        for sailing_id, deal, *key_parts, done in rows:
            key = tuple(key_parts)
            if done:
                routes[key] = None
            elif key not in routes:
                routes[key] = Missing(sailing_id, deal)
        return [m for m in routes.values() if m is not None]

    def packages(self, sailing_ids: list[int]) -> dict[int, Package]:
        """The land/sea split of each Sailing whose detail page was read."""
        if not sailing_ids:
            return {}
        marks = ",".join("?" * len(sailing_ids))
        rows = self._db.execute(
            f"""
            SELECT s.id, d.land_nights, d.sea_nights, d.kind
            FROM sailings s JOIN sailing_details d ON d.fastdeal = s.fastdeal
            WHERE s.id IN ({marks})
            """,
            sailing_ids,
        )
        return {sid: Package(land, sea, kind) for sid, land, sea, kind in rows}

    def _with_packages[T: (Match, SailingSeries, Firing)](
        self, items: list[T]
    ) -> list[T]:
        known = self.packages(sorted({i.sailing_id for i in items}))
        return [
            replace(i, package=known[i.sailing_id]) if i.sailing_id in known else i
            for i in items
        ]

    def _deal(self, sailing_id: int) -> int:
        """The FastDeal # that Watch state, Firings and details are stored under."""
        row = self._db.execute(
            "SELECT fastdeal FROM sailings WHERE id = ?", (sailing_id,)
        ).fetchone()
        return int(row[0])

    def watch_state(
        self,
        watch: str,
        sailing_id: int,
        cabin_class: str,
        rate_type: str,
        condition: str,
    ) -> WatchState | None:
        """The state of a Watch + Sailing + series + condition, or None if unseen."""
        row = self._db.execute(
            "SELECT active, last_price, fired_price FROM watch_state"
            " WHERE watch = ? AND fastdeal = ?"
            " AND cabin_class = ? AND rate_type = ? AND condition = ?",
            (watch, self._deal(sailing_id), cabin_class, rate_type, condition),
        ).fetchone()
        return None if row is None else WatchState(bool(row[0]), row[1], row[2])

    def watch_baseline(
        self, watch: str, sailing_id: int, cabin_class: str, rate_type: str
    ) -> Baseline | None:
        """What a Watch has seen of a series so far, or None if it never has."""
        row = self._db.execute(
            "SELECT first_price, low_price, last_price, first_run FROM watch_baseline"
            " WHERE watch = ? AND fastdeal = ? AND cabin_class = ? AND rate_type = ?",
            (watch, self._deal(sailing_id), cabin_class, rate_type),
        ).fetchone()
        return None if row is None else Baseline(*row)

    def put_watch_baseline(  # noqa: PLR0913  (the series key and the price)
        self,
        watch: str,
        sailing_id: int,
        cabin_class: str,
        rate_type: str,
        *,
        run_id: int,
        price: int,
    ) -> None:
        """Note the price a Watch saw: sets the first sight, lowers the low, moves last."""
        self._db.execute(
            "INSERT INTO watch_baseline VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT DO UPDATE SET last_price = excluded.last_price,"
            " low_price = MIN(low_price, excluded.low_price)",
            (
                watch,
                self._deal(sailing_id),
                cabin_class,
                rate_type,
                price,
                price,
                price,
                run_id,
            ),
        )
        self._db.commit()

    def watch_has_seen(
        self, watch: str, before_run: int, sailing_id: int | None = None
    ) -> bool:
        """Whether a Watch saw anything (or one Sailing) in a run before `before_run`."""
        sql = "SELECT 1 FROM watch_baseline WHERE watch = ? AND first_run < ?"
        args: tuple[object, ...] = (watch, before_run)
        if sailing_id is not None:
            sql += " AND fastdeal = ?"
            args = (*args, self._deal(sailing_id))
        return self._db.execute(sql + " LIMIT 1", args).fetchone() is not None

    def earlier_hit_runs(
        self, watch: str, sailing_id: int, before_run: int
    ) -> list[int]:
        """The runs before `before_run` whose pages this Watch's Search listed the deal in."""
        rows = self._db.execute(
            "SELECT DISTINCT run_id FROM search_hits WHERE search_name = ?"
            " AND sailing_id = ? AND run_id < ? ORDER BY run_id",
            (watch, sailing_id, before_run),
        )
        return [int(run) for (run,) in rows]

    def lapse_unseen_watch_state(self, watch: str, run_id: int) -> None:
        """A Sailing the Watch did not test in `run_id` stops being true (can re-fire).

        Only a Sailing with no series tested at all: a Sailing still matching keeps the
        state of series that happened not to show.
        """
        self._db.execute(
            "UPDATE watch_state SET active = 0"
            " WHERE watch = ?1 AND active = 1 AND seen_run < ?2 AND NOT EXISTS ("
            " SELECT 1 FROM watch_state y WHERE y.watch = watch_state.watch"
            " AND y.fastdeal = watch_state.fastdeal AND y.seen_run = ?2)",
            (watch, run_id),
        )
        self._db.commit()

    def sold_out_hits(self, run_id: int, search_name: str) -> list[tuple[int, str]]:
        """Sold Out hits of a Search with no price this run: (Sailing id, cabin class).

        A Sold Out row can have no price, so it leaves no observation and `matches`
        cannot show it; Watches still need to know it is Sold Out.
        """
        rows = self._db.execute(
            "SELECT h.sailing_id, h.cabin_class FROM search_hits h"
            " WHERE h.run_id = ? AND h.search_name = ? AND h.sold_out = 1"
            " AND NOT EXISTS (SELECT 1 FROM observations o WHERE o.run_id = h.run_id"
            " AND o.sailing_id = h.sailing_id"
            " AND (h.cabin_class = '' OR o.cabin_class = h.cabin_class))"
            " ORDER BY h.sailing_id, h.cabin_class",
            (run_id, search_name),
        )
        return [(sid, cabin) for sid, cabin in rows]

    def put_watch_state(  # noqa: PLR0913  (the series key and the state)
        self,
        watch: str,
        sailing_id: int,
        cabin_class: str,
        rate_type: str,
        condition: str,
        *,
        active: bool,
        last_price: int,
        fired_price: int | None,
        seen_run: int,
    ) -> None:
        """Set a series' state for a condition."""
        self._db.execute(
            "INSERT OR REPLACE INTO watch_state VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                watch,
                self._deal(sailing_id),
                cabin_class,
                rate_type,
                condition,
                int(active),
                last_price,
                fired_price,
                seen_run,
            ),
        )
        self._db.commit()

    def record_firing(  # noqa: PLR0913, PLR0917  (the series key and the Firing)
        self,
        run_id: int,
        watch: str,
        sailing_id: int,
        cabin_class: str,
        rate_type: str,
        condition: str,
        *,
        price: int,
        again: bool,
    ) -> None:
        """Append a Firing to the log."""
        self._db.execute(
            "INSERT INTO firings (run_id, watch, fastdeal,"
            " cabin_class, rate_type, condition, price, again)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                watch,
                self._deal(sailing_id),
                cabin_class,
                rate_type,
                condition,
                price,
                int(again),
            ),
        )
        self._db.commit()

    def firings(
        self, *, run_id: int | None = None, watch: str | None = None
    ) -> list[Firing]:
        """The firing log, oldest first; optionally one run's or one Watch's."""
        sql = (
            f"SELECT {_FIRING_COLUMNS.format(run='run_id', price='x.price', again='x.again')}"
            f" FROM firings x {_SAILING_JOIN.format(run='run_id')}"
            " WHERE (?1 IS NULL OR x.run_id = ?1) AND (?2 IS NULL OR x.watch = ?2)"
            " ORDER BY x.id"
        )
        found = _firings(self._db.execute(sql, (run_id, watch)).fetchall())
        return self._with_packages(
            [
                replace(f, earlier=self._earlier_price(f))
                if f.condition.startswith(DROP_PREFIX)
                else f
                for f in found
            ]
        )

    def _earlier_price(self, firing: Firing) -> EarlierPrice | None:
        """When a drop's series last had that price or lower, before it rose.

        Walks back from the Firing: past any run already at the new price (the same
        drop, seen by a crawl first), past the dearer runs it fell from, to the price
        before them. Looks back `EARLIER_DAYS`; Sold Out prices do not count.
        """
        oldest = firing.at - timedelta(days=EARLIER_DAYS)
        runs: dict[int, EarlierPrice] = {}
        for o in self.observations(firing.sailing_id):
            if (
                o.run_id < firing.run_id
                and o.observed_at >= oldest
                and (o.cabin_class, o.rate_type)
                == (firing.cabin_class, firing.rate_type)
                and not is_sold_out(o.status_tags)
            ):
                seen = runs.get(o.run_id)
                if seen is None or o.price < seen.price:
                    runs[o.run_id] = EarlierPrice(
                        o.observed_at.astimezone().date(), o.price
                    )
        rose = False
        for seen in reversed(runs.values()):
            if seen.price > firing.price:
                rose = True
            elif rose:
                return seen
        return None

    def still_firing(self, run_id: int) -> list[Firing]:
        """Series whose condition held in this run without firing in it."""
        sql = (
            f"SELECT {_FIRING_COLUMNS.format(run='seen_run', price='x.last_price', again='0')}"
            f" FROM watch_state x {_SAILING_JOIN.format(run='seen_run')}"
            " WHERE x.active = 1 AND x.seen_run = ? AND NOT EXISTS ("
            " SELECT 1 FROM firings f WHERE f.run_id = x.seen_run AND f.watch = x.watch"
            " AND f.fastdeal = x.fastdeal AND f.cabin_class = x.cabin_class"
            " AND f.rate_type = x.rate_type AND f.condition = x.condition)"
            " ORDER BY x.watch, x.last_price"
        )
        found = _firings(self._db.execute(sql, (run_id,)).fetchall())
        return self._with_packages(found)

    def observations(self, sailing_id: int) -> list[Observation]:
        """A Sailing's Price Observations, oldest first."""
        rows = self._db.execute(
            """
            SELECT o.run_id, r.started_at, o.cabin_class, o.rate_type, o.member_zip,
                o.price, o.status_tags
            FROM observations o JOIN runs r ON r.id = o.run_id
            WHERE o.sailing_id = ? ORDER BY o.run_id, o.id
            """,
            (sailing_id,),
        )
        return [
            Observation(
                run_id, datetime.fromisoformat(at), cabin, rate, zip_code, price, tags
            )
            for run_id, at, cabin, rate, zip_code, price, tags in rows
        ]

    def fastdeal_numbers(self, sailing_id: int) -> list[FastDealSeen]:
        """The FastDeal numbers a Sailing has carried."""
        rows = self._db.execute(
            "SELECT fastdeal, first_run, last_run FROM fastdeal_numbers"
            " WHERE sailing_id = ? ORDER BY first_run, fastdeal",
            (sailing_id,),
        )
        return [FastDealSeen(*row) for row in rows]

    def matches(self, run_id: int, search_name: str) -> list[Match]:
        """The Sailings a Search matched in a run, cheapest first.

        Uses each Sailing's lowest observation of that run.
        """
        rows = self._db.execute(
            """
            SELECT s.id,
                (SELECT MAX(f.fastdeal) FROM fastdeal_numbers f
                 WHERE f.sailing_id = s.id AND f.first_run <= ?),
                s.start_date, s.nights, s.line, s.ship_name, s.start_port_name,
                s.end_port_name, MIN(o.price), o.discount_pct, o.status_tags,
                h.cabin_class, o.rate_type
            FROM search_hits h
            JOIN sailings s ON s.id = h.sailing_id
            JOIN observations o ON o.sailing_id = s.id AND o.run_id = h.run_id
                AND (h.cabin_class = '' OR o.cabin_class = h.cabin_class)
            WHERE h.run_id = ? AND h.search_name = ?
            GROUP BY s.id, h.cabin_class
            ORDER BY MIN(o.price), MIN(o.price) * 1.0 / s.nights, s.id
            """,
            (run_id, run_id, search_name),
        )
        found = [
            Match(sid, fd, date.fromisoformat(day), *rest)
            for sid, fd, day, *rest in rows
        ]
        return self._with_packages(found)

    def save_journeys(self, run_id: int, name: str, journeys: list[Journey]) -> None:
        """Store a saved Journey's shown results (best first) under a run."""
        self._db.execute(
            "INSERT OR REPLACE INTO journey_runs (run_id, name) VALUES (?, ?)",
            (run_id, name),
        )
        self._db.execute(
            "DELETE FROM journey_results WHERE run_id = ? AND name = ?", (run_id, name)
        )
        self._db.executemany(
            "INSERT INTO journey_results (run_id, name, rank, journey)"
            " VALUES (?, ?, ?, ?)",
            [
                (run_id, name, rank, encode_journey(journey))
                for rank, journey in enumerate(journeys, start=1)
            ],
        )
        self._db.commit()

    def latest_journeys(self, name: str) -> StoredJourneys | None:
        """What a saved Journey showed at its latest run; None if it never ran."""
        head = self._db.execute(
            "SELECT j.run_id, r.started_at FROM journey_runs j"
            " JOIN runs r ON r.id = j.run_id WHERE j.name = ?"
            " ORDER BY j.run_id DESC LIMIT 1",
            (name,),
        ).fetchone()
        if head is None:
            return None
        rows = self._db.execute(
            "SELECT journey FROM journey_results WHERE run_id = ? AND name = ?"
            " ORDER BY rank",
            (head[0], name),
        )
        return StoredJourneys(
            head[0],
            datetime.fromisoformat(head[1]),
            [decode_journey(text) for (text,) in rows],
        )

    def runs(self) -> list[tuple[int, datetime]]:
        """Every run's id and start time, oldest first."""
        rows = self._db.execute("SELECT id, started_at FROM runs ORDER BY id")
        return [(run_id, datetime.fromisoformat(at)) for run_id, at in rows]

    def look_runs(
        self, not_look: Sequence[str], not_look_prefix: str
    ) -> list[tuple[int, datetime]]:
        """Runs a `look` made, oldest first: not catalog, verify or Journey runs.

        A run is a look when it has a Search hit, or a kept page that is not named in
        `not_look` and does not start with `not_look_prefix`.
        """
        rows = self._db.execute(
            """
            SELECT r.id, r.started_at FROM runs r
            WHERE EXISTS (SELECT 1 FROM search_hits h WHERE h.run_id = r.id)
               OR EXISTS (SELECT 1 FROM pages p WHERE p.run_id = r.id
                  AND p.search_name NOT IN (SELECT value FROM json_each(?))
                  AND substr(p.search_name, 1, ?) <> ?)
            ORDER BY r.id
            """,
            (json.dumps(list(not_look)), len(not_look_prefix), not_look_prefix),
        )
        return [(run_id, datetime.fromisoformat(at)) for run_id, at in rows]

    def search_history(self, search_name: str) -> list[SailingSeries]:
        """Every series a Search matched, with its cheapest price in each run.

        A series is one Sailing in one cabin class and rate type: a resident price
        is its own series, never mixed with standard, and each class its own.
        """
        rows = self._db.execute(
            """
            SELECT s.id, s.start_date, s.nights, s.line, s.ship_name,
                s.start_port_name, s.end_port_name, o.cabin_class, o.rate_type,
                h.run_id, MIN(o.price), o.status_tags, s.fastdeal
            FROM search_hits h
            JOIN sailings s ON s.id = h.sailing_id
            JOIN observations o ON o.sailing_id = h.sailing_id
                AND o.run_id = h.run_id
                AND (h.cabin_class = '' OR o.cabin_class = h.cabin_class)
            WHERE h.search_name = ?
            GROUP BY s.id, o.cabin_class, o.rate_type, h.run_id
            ORDER BY s.id, o.cabin_class, o.rate_type, h.run_id
            """,
            (search_name,),
        )
        grouped: dict[tuple[int, str, str], SailingSeries] = {}
        for sid, day, nights, line, ship, start, end, cabin, rate, *point in rows:
            deal = point.pop()
            key = (sid, cabin, rate)
            if key not in grouped:
                grouped[key] = SailingSeries(
                    sid,
                    date.fromisoformat(day),
                    nights,
                    line,
                    ship,
                    start,
                    end,
                    [],
                    cabin_class=cabin,
                    rate_type=rate,
                    fastdeal=deal,
                )
            grouped[key].points.append(PricePoint(*point))
        return self._with_packages(list(grouped.values()))

    def market_rows(
        self, cabin_class: str, *, fresh_days: int = MARKET_FRESH_DAYS
    ) -> list[MarketRow]:
        """Each Sailing's latest standard-rate observation in a cabin class.

        Resident and other rate types are not the Deal the market compares, and a
        Sailing not seen within `fresh_days` of the newest run that saw this class is
        gone from the site (or stopped being fetched), so it is left out. A crawl of
        another class never makes a Sailing look gone in this one. A price verify settled is not a
        row the site showed in that class (it may be another class's price), so it
        never is the Deal; only its Sold Out counts. Within a run the lowest price is
        the Deal; of equal prices the row with brochure and discount, then the newest.
        A Sailing whose newest observation in the search's series says Sold Out, from
        the Deal's run or later, carries the Sold Out tag.
        """
        rows = self._db.execute(
            f"""
            SELECT o.sailing_id, o.id, o.run_id, o.rate_type, o.price, o.brochure_price,
                o.discount_pct, o.status_tags, s.region_id, s.start_date, s.nights,
                r.started_at
            FROM sailings s JOIN observations o ON o.sailing_id = s.id
                AND o.cabin_class = ? AND o.rate_type IN {_SEARCH_RATES_SQL}
            JOIN runs r ON r.id = o.run_id
            ORDER BY s.id, o.id
            """,
            (cabin_class,),
        )
        by_sailing: dict[int, list[tuple[Any, ...]]] = {}
        for row in rows:
            by_sailing.setdefault(row[0], []).append(row)
        newest = self._db.execute(
            "SELECT MAX(r.started_at) FROM runs r WHERE EXISTS (SELECT 1 FROM"
            " observations o WHERE o.run_id = r.id AND o.cabin_class = ?)",
            (cabin_class,),
        ).fetchone()[0]
        if newest is None:
            return []
        out: list[MarketRow] = []
        for rows_of in by_sailing.values():
            deal = _market_deal(rows_of)
            if deal is None:
                continue
            started, market = deal
            age = datetime.fromisoformat(newest) - datetime.fromisoformat(started)
            if age.total_seconds() <= fresh_days * 86400:
                out.append(market)
        return out

    def class_series(self, seen_in_run: int) -> list[ClassSeries]:
        """Per cabin class and rate type, the history of Sailings seen in a run."""
        rows = self._db.execute(
            """
            SELECT s.id, s.start_date, s.nights, s.line, s.ship_name, s.region_id,
                o.cabin_class, o.rate_type, o.run_id, MIN(o.price), o.status_tags
            FROM sailings s JOIN observations o ON o.sailing_id = s.id
            WHERE EXISTS (SELECT 1 FROM observations x WHERE x.sailing_id = s.id
                AND x.run_id = ? AND x.cabin_class = o.cabin_class
                AND x.rate_type = o.rate_type)
            GROUP BY s.id, o.cabin_class, o.rate_type, o.run_id
            ORDER BY s.id, o.cabin_class, o.rate_type, o.run_id
            """,
            (seen_in_run,),
        )
        grouped: dict[tuple[int, str, str], ClassSeries] = {}
        for sid, day, nights, line, ship, rid, cabin, rate, run, price, tags in rows:
            key = (sid, cabin, rate)
            if key not in grouped:
                grouped[key] = ClassSeries(
                    sid, date.fromisoformat(day), nights, line, ship, rid, cabin, []
                )
            grouped[key].points.append(PricePoint(run, price, tags))
        return list(grouped.values())
