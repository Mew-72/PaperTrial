"""Private chat control for basket.py. Network I/O stays off the quote loop."""
import json
import queue
import sqlite3
import threading
import time
import bot

MENU = dict(status="Balance and feed health", positions="Open paper trades",
            recent="Last ten events", pause="Block new entries",
            resume="Allow new entries", help="Show commands")


def command(update, state, last, bids, recent):
    message = update.get("message", {})
    chat = message.get("chat", {})
    if chat.get("type") != "private" or str(chat.get("id")) != bot.CHAT:
        return None
    cmd = message.get("text", "").split("@")[0].strip()
    if cmd in ("/pause", "/resume"):
        if abs(time.time()-message.get("date", 0)) > 120:
            return "Expired command. Send again."
        state["paused"] = cmd == "/pause"
        state["pending"].clear()
        return "Entries paused. Exits active." if state["paused"] else "Entries enabled."
    if cmd == "/recent":
        return recent() or "No events yet."
    if cmd == "/positions":
        return "\n".join(f"{k} {p['qty']:.9f} @ {p['price']} USD"
                         for k,p in state["positions"].items()) or "No open positions."
    if cmd == "/status":
        now = time.time()
        equity = state["cash"]
        for k,p in state["positions"].items():
            if now-last.get(k,0)>15:
                equity = None
                break
            equity += p["qty"]*bids[k]*(1-p["fee"])/.012
        value = "stale" if equity is None else f"{equity:.2f} pts ({equity-5000:+.2f})"
        feeds = sum(now-t<=15 for t in last.values())
        mode = "paused" if state.get("paused") else "enabled"
        return (f"PAPER | Entries {mode} | {feeds}/4 fresh (15s)\n"
                f"Cash {state['cash']:.2f} | Equity {value}\nOpen {len(state['positions'])}")
    return "\n".join(f"/{k} - {v}" for k,v in MENU.items())


class Control:
    def __init__(self, state, last, bids):
        self.messages = queue.Queue()
        self.publish(state,last,bids)
        self.paused = threading.Event()
        if state.get("paused"):
            self.paused.set()
        self.reset_pending = threading.Event()
        self.messages.put("PaperTrial basket online. /status /help")
        threading.Thread(target=self.run, daemon=True).start()

    def publish(self, state, last, bids):
        self.snapshot = (dict(state,positions=state["positions"].copy(),pending={}),
                         last.copy(), bids.copy())

    def run(self):
        db = sqlite3.connect("basket.db")
        offset = 0
        def recent():
            rows = db.execute("SELECT datetime(t,'unixepoch'),msg FROM events ORDER BY rowid DESC LIMIT 10")
            return "\n".join(f"{t} UTC {msg}" for t,msg in rows)
        try:
            bot.tg("setMyCommands", commands=json.dumps(
                [dict(command=k,description=v) for k,v in MENU.items()]))
        except Exception:
            print("Telegram menu unavailable",flush=True)
        while True:
            try:
                while not self.messages.empty():
                    bot.send(self.messages.get())
                    self.messages.task_done()
                for update in bot.tg("getUpdates",offset=offset,timeout=2):
                    state,last,bids = self.snapshot
                    local = dict(state,paused=self.paused.is_set(),pending={})
                    reply = command(update,local,last,bids,recent)
                    if reply:
                        if local["paused"] != self.paused.is_set():
                            with db:
                                db.execute("INSERT OR REPLACE INTO controls VALUES(1,?)",
                                           (int(local["paused"]),))
                            self.reset_pending.set()
                            if local["paused"]:
                                self.paused.set()
                            else:
                                self.paused.clear()
                        bot.send(reply)
                    offset = update["update_id"]+1
            except Exception as exc:
                print("Telegram polling unavailable",type(exc).__name__,flush=True)
                time.sleep(5)
