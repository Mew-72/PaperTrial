"""Dry-run opportunity journal. Never place orders or change the Freqtrade DB."""

import logging
import math
import sqlite3
import time
from contextlib import closing
from typing import NamedTuple

from freqtrade.exceptions import FreqtradeException

if __package__:
    from .lab.selection import mark, position_size
    from .portfolio import RULES, exit_reason, rank
else:
    from lab.selection import mark, position_size
    from portfolio import RULES, exit_reason, rank

log = logging.getLogger(__name__)


class Quote(NamedTuple):
    observed: float
    bid: float
    ask: float
    spread_bps: float
    buy_impact_bps: float | None
    sell_impact_bps: float | None


def impact(levels, quantity, side):
    """Depth-weighted price movement from the best quote in basis points."""
    if not 0 < quantity < math.inf:
        return None
    left = quantity
    value = 0
    for price, size, *_ in levels:
        if not (
            math.isfinite(price) and price > 0 and math.isfinite(size) and size > 0
        ):
            raise ValueError("Invalid depth")
        take = min(left, size)
        value += take * price
        left -= take
        if left <= 0:
            return max(0.0, side * (value / quantity / levels[0][0] - 1) * 10000)
    return None


def quote(book, stake, *, whole=False, quantity=None, now=None):
    bids, asks = book["bids"], book["asks"]
    bid, ask = bids[0][0], asks[0][0]
    if not 0 < bid < ask < math.inf or not 0 < stake < math.inf:
        raise ValueError("Invalid order book")
    now = time.time() if now is None else now
    stamp = book.get("timestamp")
    if stamp is not None:
        # CCXT supplies milliseconds when available. Upstox depth uses seconds.
        stamp = float(stamp)
        if stamp > 1e11:
            stamp /= 1000
        if not -1 <= now - stamp <= (10 if whole else 20):
            raise ValueError("Stale book")
    if quantity is None:
        quantity = int(stake / ask) if whole else stake / ask
    # Selling the same units we bought must fit the bids as well.
    return Quote(
        now,
        bid,
        ask,
        20000 * (ask - bid) / (ask + bid),
        impact(asks, quantity, 1),
        impact(bids, quantity, -1),
    )


class Journal:
    def __init__(self, directory, selector=None):
        self.selector = selector
        self.market = selector.market if selector else "crypto"
        directory.mkdir(exist_ok=True, mode=0o700)
        self.path = directory / "opportunities.sqlite"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS scans (
                    stamp INTEGER PRIMARY KEY, pairs INTEGER, signals INTEGER,
                    used INTEGER, frozen INTEGER);
                CREATE TABLE IF NOT EXISTS books (
                    stamp INTEGER, pair TEXT, stake REAL, observed REAL, bid REAL, ask REAL,
                    spread_bps REAL, buy_impact_bps REAL, sell_impact_bps REAL,
                    PRIMARY KEY(stamp, pair));
                CREATE TABLE IF NOT EXISTS opportunities (
                    stamp INTEGER, pair TEXT, tag TEXT, strategy TEXT, score REAL, reason TEXT,
                    stake REAL, fee REAL, entry_at REAL, entry_ask REAL,
                    exit_at REAL, exit_price REAL, exit_reason TEXT, net_usdt REAL,
                    PRIMARY KEY(pair, tag));
                CREATE INDEX IF NOT EXISTS active ON opportunities(exit_at, entry_ask);
            """)

    def scan(
        self, stamp, rows, signals, risk, orderbook, stake, fee, restrictions=None
    ):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            if db.execute("SELECT 1 FROM scans WHERE stamp=?", (stamp,)).fetchone():
                return set()  # Never re-submit an old batch on restart.
            active = db.execute(
                "SELECT * FROM opportunities WHERE exit_at IS NULL AND entry_ask IS NOT NULL"
            ).fetchall()
            # One rotating liquidity sample even on a quiet scan, plus all active
            # shadow positions and new candidates. No network I/O in a write transaction.
            sample = sorted(rows)[stamp // 300 % len(rows)]
            pairs = {sample} | {s.pair for s in signals} | {o["pair"] for o in active}
            books = {}
            bid_sizes = {}
            blocked = dict(restrictions or {})
            for pair in sorted(pairs):
                try:
                    book = orderbook(pair, 10)
                    q = books[pair] = quote(book, stake, whole=self.market == "nse")
                    bid_sizes[pair] = book["bids"][0][1]
                except (
                    FreqtradeException,
                    OSError,
                    KeyError,
                    TypeError,
                    ValueError,
                    IndexError,
                    OverflowError,
                ):
                    log.warning("No usable order book for %s", pair)
                    blocked[pair] = "book_unavailable"
                    continue
                if self.market == "nse" and q.ask > stake:
                    blocked[pair] = "share_too_large"
                elif q.buy_impact_bps is None or q.sell_impact_bps is None:
                    blocked[pair] = "insufficient_depth"
                elif q.spread_bps > 10:
                    blocked[pair] = "wide_spread"

            db.execute(
                "INSERT INTO scans VALUES (?, ?, ?, ?, ?)",
                (stamp, len(rows), len(signals), risk[1], int(bool(risk[3]))),
            )
            db.executemany(
                "INSERT INTO books VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (stamp, pair, position_size(self.market, stake, q), *q)
                    for pair, q in books.items()
                ],
            )
            for o in active:
                if o["pair"] in books:
                    if o["strategy"] in RULES:
                        self._mark(db, o, rows.get(o["pair"]), books[o["pair"]], stamp)
                    else:
                        mark(
                            db,
                            o,
                            rows.get(o["pair"]),
                            books[o["pair"]],
                            stamp,
                            self.market,
                            bid_sizes[o["pair"]],
                        )

            decisions = (
                self.selector.choose(
                    db, stamp, rows, signals, risk, blocked, books, stake, fee
                )
                if self.selector
                else rank(signals, *risk, blocked)
            )
            for s, reason in decisions.items():
                q = books.get(s.pair)
                amount = position_size(self.market, stake, q)
                if not amount or reason in (
                    "stale_data",
                    "session_closed",
                    "insufficient_depth",
                    "book_unavailable",
                ):
                    q = None
                db.execute(
                    """
                    INSERT INTO opportunities
                    (stamp, pair, tag, strategy, score, reason, stake, fee, entry_at, entry_ask)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        s.stamp,
                        s.pair,
                        s.tag,
                        s.name,
                        s.score,
                        reason,
                        amount,
                        fee,
                        q.observed if q else None,
                        q.ask if q else None,
                    ),
                )
            return {
                (s.pair, s.tag) for s, why in decisions.items() if why == "selected"
            }

    @staticmethod
    def _mark(db, o, row, q, stamp):
        name = o["strategy"]
        stop = o["entry_ask"] * (1 - RULES[name][1])
        price = q.bid
        age = (q.observed - o["entry_at"]) / 60
        reason = exit_reason(name, row, age)
        # Never attribute a low preceding the entry quote to the shadow trade.
        full_bar = row is not None and o["entry_at"] <= stamp - 300
        if q.bid <= stop or (full_bar and row["low"] <= stop):
            price, reason = min(stop, q.bid), "price_stop"
        if not reason:
            return
        net = o["stake"] * (price / o["entry_ask"] * (1 - o["fee"]) - (1 + o["fee"]))
        db.execute(
            """
            UPDATE opportunities SET exit_at=?, exit_price=?, exit_reason=?, net_usdt=?
            WHERE pair=? AND tag=?
        """,
            (q.observed, price, reason, net, o["pair"], o["tag"]),
        )

    def claim(self, pair, tag, reason):
        with closing(sqlite3.connect(self.path)) as db, db:
            return (
                db.execute(
                    """
                UPDATE opportunities SET reason=?
                WHERE pair=? AND tag=? AND reason='selected'
            """,
                    (reason, pair, tag),
                ).rowcount
                == 1
            )
