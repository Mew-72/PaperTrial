"""Single shared paper account. Run separately from the BTC comparison lab."""
import datetime as dt
import json
import queue
import sqlite3
import sys
import threading
import time

from control import Control
from bot import TOKEN, CHAT, DAYS, FEE, ROOT, fetch, valid_book, valid_closes

PAIRS = ["BTC-USD", "ETH-USD", "SOL-USD", "DOGE-USD"]


def breakout(rows, end):
    prices = {}
    for row in rows:
        stamp = row[0]
        if end - 1200 <= stamp <= end:
            if stamp in prices:
                raise ValueError("Duplicate candle")
            prices[stamp] = float(row[4])
    try:
        closes = [prices[end-i*60] for i in range(20, -1, -1)]
    except KeyError as exc:
        missing = dt.datetime.fromtimestamp(exc.args[0], dt.timezone.utc)
        raise ValueError(f"Missing candle at {missing.isoformat()}") from None
    if not valid_closes(closes):
        raise ValueError("Invalid candle")
    return closes[-1] > max(closes[:-1])


def scans(results):
    previous = 0
    while True:
        end = int(time.time() // 60 - 1) * 60
        if end > previous:
            for symbol in PAIRS:
                try:
                    url = ROOT.replace("BTC-USD", symbol)
                    rows = fetch(url + f"candles?granularity=60&start={end-1260}&end={end+60}")
                    results.put((symbol, end, breakout(rows, end), time.time()))
                except (KeyError, IndexError, ValueError, TypeError, OSError, OverflowError) as exc:
                    print(symbol, "skipped scan", str(exc) if isinstance(exc, ValueError)
                          else type(exc).__name__, flush=True)
            previous = end
        time.sleep(2)


def fresh():
    return dict(cash=5000., positions={}, start=None, bars={}, pending={})


def process(state, symbol, tick, signals, now):
    t, bid, ask, size_b, size_a = tick
    if not (-.5 <= now-t <= 3 and valid_book(bid, ask, size_b, size_a)):
        return []
    if state["start"] is None:
        state["start"] = t
    done = DAYS and t >= state["start"] + DAYS*86400
    events = []
    positions = state["positions"]
    pending = state["pending"]
    if done:
        pending.clear()
    pos = positions.get(symbol)
    if pos:
        change = bid/pos["price"] - 1
        if not pos.get("exit"):
            reason = ("end" if done else "stop" if change <= -.01 else
                      "target" if change >= .02 else "timeout" if t-pos["time"] >= 3600 else None)
            if reason:
                pos["exit"] = reason
                events.append(f"{symbol} triggered {reason}")
        if pos.get("exit") and size_b >= pos["qty"]:
            proceeds = pos["qty"]*bid*(1-pos["fee"])/.012
            state["cash"] += proceeds
            del positions[symbol]
            events.append(f"{symbol} sell {bid} {pos['exit']} net {proceeds-1000:+.2f} pts")
    realized = state["cash"] + 1000*len(positions)
    if state.get("paused"):
        pending.clear()
    if not done and symbol in signals:
        end, breakout, created = signals[symbol]
        if end > state["bars"].get(symbol, 0):
            state["bars"][symbol] = end
            pending.pop(symbol, None)
            if breakout and not state.get('paused') and not pos and 0 <= now-end-60 < 60:
                pending[symbol] = created
    if symbol in pending:
        created = pending[symbol]
        if now-created > 30 or realized <= 4750 or state["cash"] < 1000:
            del pending[symbol]
        elif t >= created+.25 and (ask-bid)/bid <= .001:
            qty = 1000*.012/(ask*(1+FEE))
            if size_a >= qty:
                state["cash"] -= 1000
                positions[symbol] = dict(price=ask, qty=qty, time=t, fee=FEE)
                del pending[symbol]
                events.append(f"{symbol} buy {qty:.9f} @ {ask}")
    if done and not positions:
        events.append(f"Complete {state['cash']:.2f} pts")
    return events


def missing_feeds(last, signals, now):
    return [
        pair for pair in PAIRS
        if pair not in last or now - last[pair] > 15
        or pair not in signals or not 0 <= now - signals[pair][0] - 60 < 60
    ]


def main():
    from websockets.sync.client import connect
    from websockets.exceptions import WebSocketException
    check = "--check" in sys.argv
    if not check:
        db = sqlite3.connect("basket.db")
        db.executescript("CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY,data TEXT);"
                         "CREATE TABLE IF NOT EXISTS events(t REAL,msg TEXT);")
        row = db.execute("SELECT data FROM state").fetchone()
        state = json.loads(row[0]) if row else fresh()
        state["pending"].clear()
    results = queue.Queue()
    threading.Thread(target=scans, args=(results,), daemon=True).start()
    signals, last, bids = {}, {}, {}
    control = None
    if not check:
        db.execute("CREATE TABLE IF NOT EXISTS controls(id INTEGER PRIMARY KEY,paused INTEGER)")
        row = db.execute("SELECT paused FROM controls WHERE id=1").fetchone()
        state["paused"] = bool(row and row[0])
        if TOKEN and CHAT:
            control = Control(state,last,bids)
        elif TOKEN or CHAT or state["paused"]:
            print("Telegram disabled: set both TG_TOKEN and TG_CHAT. Paused:",state["paused"])
    report = time.time()+10
    started = time.time()
    while True:
        try:
            with connect("wss://ws-feed.exchange.coinbase.com", close_timeout=2) as ws:
                ws.send(json.dumps(dict(type="subscribe", product_ids=PAIRS, channels=["ticker"])))
                print("Listening", PAIRS, flush=True)
                while True:
                    msg = json.loads(ws.recv(timeout=15))
                    now = time.time()
                    if msg["type"] == "error":
                        raise ValueError(msg.get("message"))
                    while not results.empty():
                        name, end, flag, created = results.get()
                        signals[name] = (end, flag, created)
                        print(name, end, "breakout" if flag else "wait", flush=True)
                    if check and now-started > 45:
                        missing = ", ".join(missing_feeds(last, signals, now))
                        raise SystemExit(f"Missing fresh quotes or completed candles for {missing}")
                    if msg["type"] != "ticker":
                        continue
                    name = msg["product_id"]
                    t = dt.datetime.fromisoformat(msg["time"]).timestamp()
                    tick = (t, *(float(msg[k]) for k in ("best_bid","best_ask","best_bid_size","best_ask_size")))
                    if name not in PAIRS or t <= last.get(name, 0) or not -.5 <= now-t <= 3:
                        continue
                    if not valid_book(*tick[1:]):
                        continue
                    last[name], bids[name] = t, tick[1]
                    if check:
                        if not missing_feeds(last, signals, now):
                            print("Live quotes and candle scans verified", bids)
                            return
                        continue
                    if control:
                        state["paused"] = control.paused.is_set()
                        if control.reset_pending.is_set():
                            state["pending"].clear()
                            control.reset_pending.clear()
                    initial = state["start"] is None
                    events = process(state, name, tick, signals, now)
                    if control:
                        control.publish(state,last,bids)
                    if initial or events:
                        with db:
                            db.execute("INSERT OR REPLACE INTO state VALUES(1,?)", (json.dumps(state),))
                            db.executemany("INSERT INTO events VALUES(?,?)", [(t,e) for e in events])
                        for event in events:
                            print(event, flush=True)
                            if control:
                                control.messages.put(event)
                        if events and events[-1].startswith("Complete"):
                            if control:
                                control.messages.join()
                            return
                    if now >= report:
                        equity = state["cash"]
                        for pair, p in state["positions"].items():
                            if now-last.get(pair,0) > 15:
                                equity = None
                                break
                            equity += p["qty"]*bids[pair]*(1-p["fee"])/.012
                        print("Cash", round(state["cash"],2), "Open", list(state["positions"]),
                              "Net equity", round(equity,2) if equity is not None else "stale", flush=True)
                        report = now+60
        except (WebSocketException, OSError, ValueError, KeyError, TypeError) as exc:
            if check:
                raise
            print("Reconnecting", exc, flush=True)
            time.sleep(3)


if __name__ == "__main__":
    main()
