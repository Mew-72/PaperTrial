"""Read both paper ledgers and decision journals. No network or credentials needed."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from strategies.lab.context import IST, SLOTS, TTL, view

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "runtime"
COMMANDS = (
    "report",
    "positions",
    "why",
    "models",
    "rejected",
    "leaderboard",
    "news",
    "costs",
    "nse",
    "recent",
    "desk",
)


def read(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.5)
    db.row_factory = sqlite3.Row
    return closing(db)


def as_time(t):
    return datetime.fromtimestamp(t, IST).strftime("%d %b %H:%M")


def ledger(root, market):
    if market == "nse":
        with read(root / "nse/opportunities.sqlite") as db:
            return list(
                db.execute("""SELECT id,pair,tag,opened,closed,net,qty,entry,fees,reason
                FROM positions ORDER BY id""")
            )
    with read(root / "paper.sqlite") as db:
        return list(
            db.execute("""SELECT t.id,t.pair,t.enter_tag AS tag,unixepoch(min(order_filled_date)) AS opened,
            unixepoch(close_date) AS closed,close_profit_abs AS net,t.amount AS qty,open_rate AS entry,
            (t.amount*open_rate*fee_open + coalesce(t.amount*close_rate*fee_close,0)) AS fees,exit_reason AS reason
            FROM trades t JOIN orders r ON t.id=r.ft_trade_id
            WHERE ft_order_side='buy' AND filled>0 GROUP BY t.id ORDER BY t.id""")
        )


def explain(row):
    row = dict(row)
    info = json.loads(row["news"])
    final = row.get("order_plan")
    if final and row["last_review"]:
        info = json.loads(row["last_review"])
    text = f"{as_time(row['stamp'])} {row['pair']} {row['tag']} • {row['reason']}\n{row['explanation']}"
    if row["edge"] is not None:
        text += f"\n{row['regime']} | predicted net {row['edge']:+.2f}% | win score {row['win']:.0%}"
        text += f"\nRule {'passed' if row['verified'] else 'blocked'}, wallet {'passed' if row['wallet_ok'] else 'blocked'} ({row['version']})"
    if final or row.get("signal_plan"):
        plan = json.loads(final or row["signal_plan"])
        currency = "USDT" if "/" in row["pair"] else "INR"
        text += f"\n{'Order check' if final else 'Signal plan'} • {currency} {plan['entry']:.8g}, stop {plan['stop']:.8g}, target {plan['target']:.8g}"
        text += f"\nAfter costs • risk {plan['risk']:.4g}, reward {plan['reward']:.4g} {currency} • 1:{plan['ratio']:.3f}"
    text += "\nNews " + info["status"]
    if info.get("url"):
        if info.get("impact"):
            text += f" • {info['scope']} • {info['bias']}\nExpected direction {info['direction']} • {info['impact']}"
        if info.get("danger") is not None:
            text += (
                f" | Gemini risk {info['danger']:.0%}, support {info['support']:.0%}"
            )
        if info.get("against_long") is not None:
            text += f" | against long {info['against_long']:.0%}"
        text += f"\n{info['summary']}\n{info['url']}"
    if row["entry_ask"]:
        text += f"\nShadow high/low {row['mfe']:+.2f}% / {row['mae']:+.2f}%"
        if row["gap"]:
            text += " • data gap"
    return text


def card(base, market, now):
    path = base / "active-net3.json"
    if not path.exists():
        path = ROOT / f"models/{market}.json"
    model = json.loads(path.read_text())
    w = model["wallet"]
    valid = [k for k, v in model["card"].items() if v["pass"]]
    ready = (
        w
        and w["fills"] >= 12
        and w["days"] >= 5
        and w["net_inr"] > 0
        and not w["frozen"]
    )
    live = ready and 0 <= now - model["cutoff"] <= 56 * 86400
    eligible = ", ".join(valid) if valid and live else "none"
    return (
        f"Model {as_time(model['cutoff'])} IST • eligible {eligible}\nWallet check {w.get('fills', 0)} fills, INR {w.get('net_inr', 0):+.2f}"
        + (f" • stress INR {w['stress_inr']:+.2f}" if "stress_inr" in w else "")
    )


def market_report(root, market, cmd, arg, start, end, now):
    stock = market == "nse"
    base = root / "nse" if stock else root
    currency = "INR" if stock else "USDT"
    lines = ["Upstox equities" if stock else "Binance spot"]
    if cmd == "models":
        lines.append(card(base, market, now))
    if not (base / "opportunities.sqlite").is_file():
        return lines + ["Waiting for data or worker disabled."]
    trades = ledger(root, market)
    held = [t for t in trades if not t["closed"]]
    entered = [t for t in trades if t["opened"] and start <= t["opened"] < end]
    closed = [t for t in trades if t["closed"] and start <= t["closed"] < end]
    if cmd in ("report", "nse", "positions", "costs"):
        daily = sum(t["net"] for t in closed)
        total = sum(t["net"] for t in trades if t["closed"])
        rate = (
            1
            if stock
            else float(json.loads((root / "wallet.json").read_text())["inr_per_usdt"])
        )
        lines.append(
            f"{len(entered)}/4 entries • {len(held)} open now • {len(closed)} closed"
        )
        lines.append(
            f"Realized INR {daily * rate:+.2f} today, {total * rate:+.2f} overall"
            + ("" if stock else " at initial FX")
        )
        if cmd in ("positions", "nse"):
            for t in held:
                lines.append(
                    f"#{t['id']} {t['pair']} {t['qty']:g} @ {t['entry']:g} {currency} {t['tag'] or ''}"
                )
        if cmd == "costs":
            lines.append(
                f"Closed round-trip cost estimate {sum(t['fees'] or 0 for t in closed):.4f} {currency}"
            )
            lines.append(
                "Intraday brokerage + levies + 5 bps/side"
                if stock
                else "15 bps/side including slippage allowance"
            )
    with read(base / "opportunities.sqlite") as db:
        scan = db.execute("SELECT * FROM scans ORDER BY stamp DESC LIMIT 1").fetchone()
        if cmd in ("report", "nse", "models"):
            lines.append(
                f"Last scan {as_time(scan['stamp'])} IST • {scan['pairs']} symbols"
                if scan
                else "No scan yet."
            )
            if scan and scan["frozen"]:
                lines.append("Loss pause or freeze was active at last scan.")
            if cmd == "models":
                r = db.execute(
                    "SELECT * FROM reviews ORDER BY stamp DESC LIMIT 1"
                ).fetchone()
                if r:
                    lines.append(f"{r['week']} {r['action']}, {r['samples']} samples")
        joined = " FROM opportunities o JOIN decisions d USING(pair,tag) "
        if cmd in ("why", "recent"):
            clause, values = "", ()
            if arg.isdigit():
                t = next((t for t in trades if t["id"] == int(arg)), None)
                if not t:
                    return lines + ["No matching fill."]
                clause, values = "WHERE pair=? AND tag=?", (t["pair"], t["tag"])
            elif arg:
                clause, values = (
                    "WHERE pair IN (?,?)",
                    (arg.upper(), arg.upper() + "/USDT"),
                )
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='plans'").fetchone():
                joined += " LEFT JOIN plans USING(pair,tag) "
            sql = (
                "SELECT *" + joined + clause + " ORDER BY stamp DESC,edge DESC LIMIT ?"
            )
            for row in db.execute(sql, (*values, 1 if cmd == "why" else 5)):
                fills = [
                    t
                    for t in trades
                    if t["tag"] == row["tag"] and t["pair"] == row["pair"]
                ]
                status = f" • paper fill #{fills[0]['id']}" if fills else ""
                lines.append(
                    (explain(row) + status)
                    if cmd == "why"
                    else f"{as_time(row['stamp'])} {row['pair']} {row['strategy']} {row['reason']}"
                )
            if len(lines) == 1:
                lines.append("No matching Adaptive decisions.")
        if cmd in ("report", "nse", "rejected"):
            reasons = db.execute(
                "SELECT reason,count(*) AS n"
                + joined
                + "WHERE stamp>=? AND stamp<? GROUP BY reason ORDER BY n DESC",
                (start, end),
            ).fetchall()
            lines.append(
                ", ".join(f"{r['reason']} {r['n']}" for r in reasons[:6])
                or "No new signals."
            )
            if reasons:
                missing = db.execute(
                    "SELECT count(*)"
                    + joined
                    + """WHERE stamp>=? AND stamp<?
                    AND json_extract(news,'$.status') IN ('missing_or_stale','gemini_missing')""",
                    (start, end),
                ).fetchone()[0]
                lines.append(
                    f"{missing}/{sum(r['n'] for r in reasons)} missing or stale reviews."
                )
            filled = {(t["pair"], t["tag"]) for t in trades}
            rejected = [
                r["net_usdt"]
                for r in db.execute(
                    "SELECT pair,tag,net_usdt"
                    + joined
                    + "WHERE gap=0 AND exit_at>=? AND exit_at<?",
                    (start, end),
                )
                if (r["pair"], r["tag"]) not in filled
            ]
            lines.append(
                f"Skipped shadows closed: {sum(p > 0 for p in rejected)} wins missed, {sum(p < 0 for p in rejected)} losses avoided."
            )
        if cmd in ("leaderboard", "models"):
            lines.append("Last 35 days • 1:3 shadows, overlapping, mean after costs")
            where = " WHERE version LIKE 'net3-v2-%' AND gap=0 AND features IS NOT NULL AND exit_at>=? AND exit_at<? "
            if cmd == "leaderboard":
                for r in db.execute(
                    "SELECT strategy,count(*),avg(100*net_usdt/stake),avg(net_usdt>0)"
                    + joined
                    + where
                    + "GROUP BY strategy ORDER BY 3 DESC",
                    (now - 35 * 86400, now),
                ):
                    lines.append(f"{r[0]} n={r[1]}, {r[2]:+.2f}%, {r[3]:.0%} wins")
            else:
                for name, condition in (
                    ("All", "1"),
                    ("ML", "screen"),
                    ("Verified ML", "screen AND verified AND wallet_ok"),
                    (
                        "Gemini favorable",
                        "json_extract(news,'$.bias')='favorable'",
                    ),
                    ("News veto", "json_extract(news,'$.veto')=1"),
                    ("ML after veto", "screen AND json_extract(news,'$.veto')=0"),
                ):
                    count, mean = db.execute(
                        "SELECT count(*),avg(100*net_usdt/stake)"
                        + joined
                        + where
                        + " AND "
                        + condition,
                        (now - 35 * 86400, now),
                    ).fetchone()
                    lines.append(
                        f"{name} n={count}" + (f" {mean:+.2f}%" if count else "")
                    )
    return lines


def render(cmd="report", arg="", root=STATE, day=None, now=None):
    now = now or datetime.now(IST)
    day = day or now.date()
    start = int(datetime.combine(day, datetime.min.time(), IST).timestamp())
    lines = [
        f"PaperTrial • {day} IST"
        + (" • entries paused" if (root / "paused").exists() else "")
    ]
    if cmd == "desk":
        return (
            "Paper commands\n"
            + " ".join("/" + s for s in COMMANDS)
            + "\n/why BTC or /why 1 • /pause • /resume\nNative /status and /profit cover Binance only."
        )
    for market in (
        () if cmd == "news" else ("nse",) if cmd == "nse" else ("crypto", "nse")
    ):
        try:
            report = market_report(
                root, market, cmd, arg, start, start + 86400, now.timestamp()
            )
            lines.extend(["", *report])
        except (sqlite3.Error, OSError, KeyError, ValueError):
            lines.append(
                f"{market} • journals or models unavailable. Check worker logs."
            )
    if cmd in ("report", "news", "costs", "models"):
        lines.append("")
        try:
            with read(root / "news.sqlite") as db:
                calls = list(
                    db.execute(
                        "SELECT vendor,status,count(*) FROM requests WHERE day=? GROUP BY vendor,status",
                        (str(day),),
                    )
                )
                lines.append(
                    "API calls " + ", ".join(f"{v} {s} {n}" for v, s, n in calls)
                    if calls
                    else "No AI calls that day."
                )
                last = db.execute(
                    "SELECT max(stamp) FROM requests WHERE vendor='openai' AND status='ok'"
                ).fetchone()[0]
                lines.append(
                    f"Last news search {as_time(last)} IST"
                    if last
                    else "No successful news search."
                )
                if cmd == "news":
                    lines.append(
                        "Scheduled IST • "
                        + " and ".join(f"{h:02d}:{m:02d}" for h, m in SLOTS.values())
                    )
                    if db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='sessions'"
                    ).fetchone():
                        lines.extend(
                            f"{name} • {status}"
                            for name, status in db.execute(
                                "SELECT slot,status FROM sessions WHERE day=? ORDER BY started",
                                (str(day),),
                            )
                        )
                        for r in db.execute("""SELECT n.*,a.direction,a.impact,a.against_long,a.expires
                                FROM news n LEFT JOIN assessments a ON n.id=a.news_id
                                ORDER BY n.id DESC LIMIT 4"""):
                            expires = r["expires"] or r["published"] + TTL
                            bias = view(
                                r["risk"],
                                r["danger"],
                                r["support"],
                                r["against_long"],
                                r["direction"],
                            )
                            status = (
                                bias
                                if r["published"] <= now.timestamp() < expires
                                else "expired"
                            )
                            lines.append(
                                f"{as_time(r['published'])} {r['pair']} • {status} • {r['summary']}\n"
                                f"{r['direction'] or 'unknown'} • {r['impact'] or 'No assessment'}\n{r['url']}"
                            )
        except sqlite3.Error:
            lines.append("News cache unavailable.")
    if day != now.date():
        lines = [s.replace(" today,", " on report date,") for s in lines]
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", nargs="?", default="report", choices=COMMANDS)
    parser.add_argument("argument", nargs="?", default="")
    args = parser.parse_args()
    print(render(args.command, args.argument))
