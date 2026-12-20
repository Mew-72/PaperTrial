"""Start the INR-budgeted Freqtrade wallet. Never write Telegram credentials to disk."""

import argparse
import json
import os
import re
import sys
import time
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from budget import allocation

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "runtime"
BUDGET = Decimal(5000)
TOKEN_KEYS = ("TG_TOKEN", "FREQTRADE__TELEGRAM__TOKEN", "TELEGRAM_BOT_TOKEN")
CHAT_KEYS = ("TG_CHAT", "FREQTRADE__TELEGRAM__CHAT_ID", "TELEGRAM_CHAT_ID")


EXTRA_KEYS = (
    "UPSTOX_TOKEN",
    "PAPER_NEWS",
    "OPENAI_API_KEY",
    "OPENAI_MODEL",
    "GEMINI_API_KEY",
)


def read_env(path):
    # The repo uses one KEY=value per line. Never execute the contents of .env.
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.strip().removeprefix("export ").partition("=")
            if key.strip() in TOKEN_KEYS + CHAT_KEYS + EXTRA_KEYS:
                values[key.strip()] = value.strip().strip("\"'")
    return values


def telegram_credentials(env, root):
    sources = (env, read_env(root.parent / ".env"), read_env(root / ".env"))

    def first(keys):
        return next(
            (s[k].strip() for s in sources for k in keys if s.get(k, "").strip()), ""
        )

    token, chat = first(TOKEN_KEYS), first(CHAT_KEYS)
    if not token or not chat:
        raise ValueError(
            "Set TG_TOKEN and TG_CHAT in Codespaces or .env, or explicitly use --no-telegram."
        )
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{20,}", token):
        raise ValueError("Invalid Telegram bot token format.")
    if not re.fullmatch(r"[1-9][0-9]*", chat):
        raise ValueError("Use your positive numeric private chat ID for TG_CHAT.")
    return token, chat


def verify_telegram(token, chat):
    # Do not poll, modify webhooks or send test messages. Freqtrade owns updates.
    def call(method, **params):
        try:
            with urlopen(
                f"https://api.telegram.org/bot{token}/{method}",
                data=urlencode(params).encode(),
                timeout=12,
            ) as response:
                reply = json.load(response)
            if reply["ok"]:
                return reply["result"]
        except (OSError, ValueError, KeyError, TypeError):
            pass  # Exceptions can contain the bot token in the URL.
        raise ValueError(
            f"Telegram {method} failed. Check network, bot token and private /start."
        ) from None

    if not call("getMe").get("is_bot"):
        raise ValueError("Telegram could not verify the bot.")
    if call("getWebhookInfo").get("url"):
        raise ValueError("A webhook is active. Use a dedicated Telegram polling bot.")
    target = call("getChat", chat_id=chat)
    if target["type"] != "private" or str(target["id"]) != chat:
        raise ValueError("Telegram did not confirm the intended private chat.")


def native_env(parent, wallet, slots, credentials):
    # Do not inherit live-trading overrides or accept secrets via command arguments.
    env = {
        k: v
        for k, v in parent.items()
        if not k.startswith("FREQTRADE__") and k not in TOKEN_KEYS + CHAT_KEYS
    }
    env.update(allocation(wallet, slots))
    env["FREQTRADE__BOT_NAME"] = "PaperTrial"
    if credentials:
        token, chat = credentials
        env.update(
            FREQTRADE__TELEGRAM__ENABLED="true",
            FREQTRADE__TELEGRAM__TOKEN=token,
            FREQTRADE__TELEGRAM__CHAT_ID=chat,
            FREQTRADE__TELEGRAM__AUTHORIZED_USERS=json.dumps([chat]),
            FREQTRADE__TELEGRAM__KEYBOARD=json.dumps(
                [
                    ["/status", "/balance", "/profit"],
                    ["/daily", "/monthly", "/performance"],
                    ["/health", "/pause", "/start", "/help"],
                ]
            ),
            FREQTRADE__TELEGRAM__NOTIFICATION_SETTINGS__ENTRY_FILL="on",
            FREQTRADE__TELEGRAM__NOTIFICATION_SETTINGS__EXIT_FILL="on",
        )
    return env


def public_json(url):
    with urlopen(url, timeout=15) as response:
        return json.load(response)


def fresh(epoch, max_age):
    return -10 <= time.time() - epoch <= max_age


def rate():
    try:
        data = public_json(
            "https://api.coingecko.com/api/v3/simple/price?ids=tether&vs_currencies=inr&include_last_updated_at=true"
        )["tether"]
        if fresh(data["last_updated_at"], 600) and float(data["inr"]) > 0:
            return str(data["inr"]), "CoinGecko", data["last_updated_at"]
    except (OSError, KeyError, TypeError, ValueError):
        pass
    data = public_json("https://api.wazirx.com/api/v2/tickers")["usdtinr"]
    if not fresh(data["at"], 600):
        raise ValueError("No recent USDT/INR price. Try again later.")
    return str(data["sell"]), "WazirX ask", data["at"]


def wallet_size(quote):
    price = Decimal(quote)
    if not price.is_finite() or price <= 0:
        raise ValueError("Invalid INR rate.")
    return (BUDGET / price).quantize(Decimal("0.01"), rounding=ROUND_DOWN)


def wallet(state, slots, check):
    path = state / "wallet.json"
    if path.exists():
        saved = json.loads(path.read_text())
        if slots is not None and slots != saved["slots"]:
            raise ValueError(
                "Slot count is locked for this wallet. Resume without --slots."
            )
    else:
        if (state / "paper.sqlite").exists():
            raise ValueError(
                "Missing wallet.json for an existing database. Restore it before resuming."
            )
        price, source, timestamp = rate()
        saved = {
            "inr_per_usdt": price,
            "source": source,
            "timestamp": timestamp,
            "slots": slots or 4,
        }
    amount = wallet_size(saved["inr_per_usdt"])
    allocation(amount, saved["slots"])
    if not check and not path.exists():
        with path.open("x") as file:
            json.dump(saved, file)
    print(
        f"Initial paper budget INR {BUDGET} = {amount} USDT at {saved['inr_per_usdt']} INR/USDT ({saved['source']})."
    )
    return amount, saved["slots"]


def check_market(pairs):
    for pair in pairs:
        ticker = public_json(
            "https://api.binance.com/api/v3/ticker/24hr?symbol=" + pair.replace("/", "")
        )
        if (
            not fresh(ticker["closeTime"] / 1000, 120)
            or not float(ticker["lastPrice"]) > 0
        ):
            raise ValueError(f"{pair} missing or stale. No simulated price fallback.")
        print(f"{pair} live last price {ticker['lastPrice']}")


def check_orderbook(pair):
    # A successful ticker request alone cannot verify the worker's sync CCXT path.
    import ccxt

    settings = json.loads((ROOT / "config.json").read_text())["exchange"]["ccxt_config"]
    try:
        book = ccxt.binance(settings).publicGetDepth(
            {"symbol": pair.replace("/", ""), "limit": 10}
        )
        bid, ask = float(book["bids"][0][0]), float(book["asks"][0][0])
        if not 0 < bid <= ask:
            raise ValueError("Crossed or empty order book")
    except (ccxt.BaseError, KeyError, IndexError, ValueError, TypeError):
        raise ValueError(
            f"{pair} public order book unavailable through CCXT."
        ) from None
    print(f"{pair} live bid {bid}, ask {ask}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify the chat and live data without polling or trading",
    )
    parser.add_argument(
        "--no-telegram", action="store_true", help="Explicitly run without chat control"
    )
    parser.add_argument(
        "--slots",
        type=int,
        choices=[1, 4],
        help="Choose on first launch only (default 4)",
    )
    args = parser.parse_args()
    os.chdir(ROOT)
    credentials = None
    if not args.no_telegram:
        credentials = telegram_credentials(os.environ, ROOT)
        verify_telegram(*credentials)
        print(
            "Telegram bot and private chat verified. Only one poller may use this token."
        )
    if args.check:
        pairs = json.loads((ROOT / "multi.json").read_text())["exchange"][
            "pair_whitelist"
        ]
        check_market(pairs)
        check_orderbook(pairs[0])
    else:
        STATE.mkdir(mode=0o700, exist_ok=True)
    amount, slots = wallet(STATE, args.slots, args.check)
    env = native_env(os.environ, amount, slots, credentials)
    for source in (read_env(ROOT.parent / ".env"), read_env(ROOT / ".env")):
        for key in EXTRA_KEYS:
            if source.get(key):
                env.setdefault(key, source[key])
    # The old one-slot setting still limits concurrency. Keep position risk
    # consistent with the 4-slot research regardless of the chosen count.
    if slots == 1:
        env["FREQTRADE__STAKE_AMOUNT"] = allocation(amount, 4)[
            "FREQTRADE__STAKE_AMOUNT"
        ]
    print(
        f"Adaptive: {slots} slot(s), up to {env['FREQTRADE__STAKE_AMOUNT']} USDT each. Paper only."
    )
    print(
        "NSE: separate INR 5000 wallet."
        if env.get("UPSTOX_TOKEN")
        else "NSE disabled (UPSTOX_TOKEN missing)."
    )
    paid = env.get("PAPER_NEWS") == "1" and env.get("OPENAI_API_KEY")
    print(
        "News scheduled for 09:05 and 12:30 IST. Gemini "
        + ("enabled." if env.get("GEMINI_API_KEY") else "disabled.")
        if paid
        else "Paid news off. Local checks continue.",
        flush=True,
    )
    if args.check:
        from strategies.lab.models import Ensemble
        from strategies.lab.selection import MAX_AGE, current_path

        for market, base in (("crypto", STATE), ("nse", STATE / "nse")):
            model = Ensemble.load(current_path(base, market), market, time.time())
            print(
                market,
                "eligible rules:",
                [
                    k
                    for k, v in model.card.items()
                    if v["pass"]
                    and model.ready
                    and time.time() - model.cutoff <= MAX_AGE
                ],
            )
        if env.get("UPSTOX_TOKEN"):
            from strategies.lab.india import get

            print(
                "NSE market status",
                get("v2/market/status/NSE", env["UPSTOX_TOKEN"])["status"],
            )
    else:
        os.execve(sys.executable, [sys.executable, "worker.py"], env)


if __name__ == "__main__":
    try:
        main()
    except HTTPError as exc:
        sys.exit(
            f"Public market API returned HTTP {exc.code}. Check exchange availability in this region."
        )
    except (ValueError, OSError, KeyError, TypeError, ArithmeticError) as exc:
        sys.exit(f"Paper startup stopped: {exc}")
