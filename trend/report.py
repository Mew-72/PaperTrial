"""Read live PaperTrial journals without taking the worker lock or using credentials."""

import argparse
import sqlite3
import time
from collections import Counter, defaultdict, deque
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
STATE = Path(__file__).resolve().parent / "runtime"


def results(db, start):
    # The exchange simulator is authoritative. A selection or a submitted order
    # alone is not a fill. Never add overlapping shadow outcomes to the wallet.
    return db.execute(
        """
        SELECT o.*, t.id AS trade_id, t.close_profit_abs, t.is_open,
               (t.open_rate / o.entry_ask - 1) * 10000 AS ask_drift_bps
        FROM opportunities o
        LEFT JOIN paper.trades t ON t.pair=o.pair AND t.enter_tag=o.tag
          AND EXISTS (SELECT 1 FROM paper.orders r
                      WHERE r.ft_trade_id=t.id AND r.ft_order_side='buy' AND r.filled>0)
        WHERE o.stamp >= ? ORDER BY o.stamp, o.score DESC
    """,
        (start,),
    )


def report(directory, today=False, recent=0):
    now = datetime.now(IST)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start = int(midnight.timestamp()) if today else 0
    with closing(
        sqlite3.connect(
            (directory / "opportunities.sqlite").as_uri() + "?mode=ro", uri=True
        )
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "ATTACH DATABASE ? AS paper",
            ((directory / "paper.sqlite").as_uri() + "?mode=ro",),
        )
        scan = db.execute("SELECT * FROM scans ORDER BY stamp DESC LIMIT 1").fetchone()
        if not scan:
            print("Waiting for the first completed scan.")
            return
        last = datetime.fromtimestamp(scan["stamp"], IST)
        filled = db.execute(
            """
            SELECT COUNT(DISTINCT ft_trade_id) FROM paper.orders
            WHERE ft_order_side='buy' AND filled > 0 AND order_filled_date >= ?
        """,
            (midnight.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),),
        ).fetchone()[0]
        print(
            f"Last candle closed {last:%Y-%m-%d %H:%M} IST | {scan['pairs']} pairs | "
            f"{filled}/4 entries filled today | loss freeze at scan {'on' if scan['frozen'] else 'off'}"
        )
        print("Entries today (IST)" if today else "All journaled entries")
        groups = defaultdict(list)
        reasons = Counter()
        drift = []
        history = deque(maxlen=recent)
        for row in results(db, start):
            if row["trade_id"] is not None:
                reason = "paper_fill"
                net = None if row["is_open"] else row["close_profit_abs"]
                groups["paper", row["strategy"]].append(net)
                drift.append(row["ask_drift_bps"])
            else:
                reason = row["reason"]
                net = row["net_usdt"]
                if reason in ("selected", "submitted"):
                    reason = (
                        "pending" if row["stamp"] + 300 > time.time() else "no_fill"
                    )
                reasons[reason] += 1
                if row["entry_ask"] is not None and reason != "pending":
                    groups["shadow", row["strategy"]].append(net)
            history.append((row, reason, net))
        print("Group   Rule         Open Closed  Win rate   Avg net USDT")
        for (group, name), values in sorted(groups.items()):
            closed = [n for n in values if n is not None]
            count = len(closed)
            win = f"{sum(n > 0 for n in closed) / count:.1%}" if count else "-"
            avg = f"{sum(closed) / count:+.5f}" if count else "-"
            print(
                f"{group:7} {name:11} {len(values) - count:5} {count:6} {win:>9} {avg:>14}"
            )
        print("Without a paper fill", dict(reasons))
        sample = db.execute(
            """
            SELECT COUNT(*), AVG(spread_bps), AVG(buy_impact_bps), AVG(sell_impact_bps)
            FROM books WHERE stamp >= ?
        """,
            (start,),
        ).fetchone()
        if sample[0]:
            metrics = " / ".join("-" if x is None else f"{x:.3f}" for x in sample[1:])
            print(
                f"{sample[0]} books | mean spread / buy impact / sell impact (bps)  {metrics}"
            )
        if drift:
            print(
                f"Mean paper fill vs signal ask (bps)  {sum(drift) / len(drift):+.3f}"
            )
        if history:
            print(
                "Signal (IST)      Pair          Rule        Decision             Net USDT"
            )
            for row, reason, net in reversed(history):
                when = datetime.fromtimestamp(row["stamp"], IST)
                value = "-" if net is None else f"{net:+.5f}"
                print(
                    f"{when:%Y-%m-%d %H:%M}  {row['pair']:13} {row['strategy']:11} {reason:19} {value:>9}"
                )
        print(
            "Shadow trades are independent estimates and can overlap. Only paper fills affect the wallet."
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--today", action="store_true", help="Only signals since midnight IST"
    )
    parser.add_argument(
        "--recent", type=int, default=0, help="Show the last N signal decisions"
    )
    args = parser.parse_args()
    if args.recent < 0:
        parser.error("--recent must be nonnegative")
    try:
        report(STATE, args.today, args.recent)
    except sqlite3.Error as exc:
        raise SystemExit(
            f"Cannot read the two journals. Check that the paper worker has started. {exc}"
        ) from None
