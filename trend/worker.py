"""One local process. Freqtrade owns both the crypto orders and Telegram poller."""

import json
import os
import threading
from pathlib import Path

from freqtrade.main import main

from strategies.lab.india import NSE
from strategies.lab.intel import news_loop
from strategies.lab.nse import run_nse
from strategies.lab.selection import review_loop

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "runtime"


def run():
    if os.environ.get("FREQTRADE__DRY_RUN") != "true":
        raise SystemExit("Start with paper.sh in dry-run mode")
    if os.environ.get("FREQTRADE__TELEGRAM__ENABLED") == "true":
        from freqtrade.rpc import telegram

        from desk_telegram import DeskTelegram

        # RPCManager imports Telegram on demand. No changes to site-packages.
        telegram.Telegram = DeskTelegram
    stop = threading.Event()
    jobs = [(review_loop, (STATE,))]
    symbols = json.loads((ROOT / "multi.json").read_text())["exchange"][
        "pair_whitelist"
    ]
    token = os.environ.get("UPSTOX_TOKEN")
    if token:
        jobs.append((run_nse, (STATE, token)))
        symbols.extend(NSE)
    if os.environ.get("PAPER_NEWS") == "1" and os.environ.get("OPENAI_API_KEY"):
        jobs.append((news_loop, (STATE, symbols)))
    threads = [
        threading.Thread(target=fn, args=(*args, stop), daemon=True, name=fn.__name__)
        for fn, args in jobs
    ]
    try:
        for t in threads:
            t.start()
        main(
            [
                "trade",
                "--dry-run",
                "--userdir",
                ".",
                "-c",
                "config.json",
                "-c",
                "multi.json",
                "--strategy",
                "Adaptive",
                "--db-url",
                "sqlite:///runtime/paper.sqlite",
            ]
        )
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=2)


if __name__ == "__main__":
    run()
