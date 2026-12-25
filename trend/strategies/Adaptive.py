"""Real-time Binance spot paper wallet. Research uses the dated walk-forward runner."""

import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from freqtrade.enums import RunMode, SignalDirection
from freqtrade.persistence import Trade

if __package__:
    from .journal import quote
    from .lab.rules import CRYPTO_FEE, RULES, STOP, WARMUP, clean, enrich
    from .lab.selection import Selector, exit_check, loss_state
    from .MultiSignal import MultiSignal
    from .portfolio import Signal, day_start
else:
    from journal import quote
    from lab.rules import CRYPTO_FEE, RULES, STOP, WARMUP, clean, enrich
    from lab.selection import Selector, exit_check, loss_state
    from MultiSignal import MultiSignal
    from portfolio import Signal, day_start

log = logging.getLogger(__name__)


class Adaptive(MultiSignal):
    startup_candle_count = WARMUP + 10

    def bot_start(self, **kwargs):
        if (
            self.config.get("runmode") != RunMode.DRY_RUN
            or self.config.get("trading_mode", "spot") != "spot"
        ):
            raise ValueError(
                "Adaptive requires Binance spot dry-run. Use research.py for dated evaluations."
            )
        super().bot_start(**kwargs)
        self.journal.selector = Selector(
            Path(self.config["user_data_dir"]) / "runtime", "crypto"
        )

        with closing(sqlite3.connect(self.journal.path)) as db:
            self.previous_targets = set(
                db.execute("""SELECT pair,tag FROM decisions JOIN opportunities USING(pair,tag)
                    WHERE version LIKE 'short-v1-%' AND reason='submitted'""")
            )

    def populate_indicators(self, dataframe, metadata):
        frame = super().populate_indicators(dataframe, metadata)
        ref = self.dp.get_pair_dataframe(pair="BTC/USDT", timeframe=self.timeframe)
        frame["data_ok"] = bool(
            clean(frame, "crypto")
            and clean(ref, "crypto")
            and ref.date.iloc[-1] == frame.date.iloc[-1]
        )
        return enrich(frame, ref, "crypto")

    def populate_entry_trend(self, dataframe, metadata):
        dataframe["enter_long"] = dataframe[list(RULES)].any(axis=1).astype(int)
        return dataframe

    def _signals(self, stamp, rows):
        legacy = super()._signals(stamp, rows)
        return legacy + [
            Signal(pair, name, stamp, float(row.vol))
            for pair, row in rows.items()
            for name in RULES
            if row[name]
        ]

    def get_entry_signal(self, pair, timeframe, dataframe):
        row, dt = self.get_latest_candle(pair, timeframe, dataframe)
        if row is not None and row.get("data_ok", False):
            stamp = int(dt.timestamp()) + 300
            for symbol, tag in self.allowed:
                name, _, close = tag.partition("@")
                if (
                    pair == symbol
                    and close == str(stamp)
                    and name in RULES
                    and row[name]
                ):
                    return SignalDirection.LONG, tag
        return None, None

    def _risk(self, now):
        held, used, slots, frozen = super()._risk(now)
        profits = sorted(
            (trade.close_date_utc.timestamp(), trade.close_profit_abs)
            for trade in Trade.get_trades_proxy(is_open=False)
            if trade.close_date_utc
        )
        why = loss_state(
            profits, day_start(now).timestamp(), self.config["dry_run_wallet"] / 5000
        )
        return held, used, slots, why or frozen

    def _order_check(self, pair, tag, amount, rate, now):
        stamp = int(tag.partition("@")[2])
        if not 0 <= now - stamp <= 90:
            return "stale_data"
        try:
            book = self.dp.orderbook(pair, 10)
            now = max(now, time.time())
            q = quote(book, amount * rate, quantity=amount, now=now)
        except Exception as exc:
            log.warning("Final book unavailable for %s (%s)", pair, type(exc).__name__)
            return "book_unavailable"
        if now - stamp > 90:
            return "stale_data"
        if q.spread_bps > 10:
            return "wide_spread"
        if q.buy_impact_bps is None or q.sell_impact_bps is None:
            return "insufficient_depth"
        # A market order can cost more than Freqtrade's earlier top-of-book rate.
        entry = max(rate, q.ask)
        if (
            amount * entry * (1 + q.buy_impact_bps / 10000)
            > float(self.config["stake_amount"]) + 1e-8
        ):
            return "stake_or_risk"
        with closing(sqlite3.connect(self.journal.path)) as db, db:
            return self.journal.selector.recheck(
                db,
                pair,
                tag,
                int(now),
                entry,
                amount * entry,
                self.config.get("fee", CRYPTO_FEE),
                impact_bps=q.buy_impact_bps + q.sell_impact_bps,
            )

    def confirm_trade_entry(self, pair, **kwargs):
        try:
            tag = kwargs["entry_tag"]
            if (pair, tag) not in self.allowed:
                return False
            reason = self._order_check(
                pair,
                tag,
                kwargs["amount"],
                kwargs["rate"],
                kwargs["current_time"].timestamp(),
            )
            if reason:
                self.journal.claim(pair, tag, reason)
                self.allowed.discard((pair, tag))
                return False
            return super().confirm_trade_entry(pair, **kwargs)
        except Exception:
            log.exception("Final entry check failed")
            return False

    def custom_stoploss(self, pair, trade, current_rate, after_fill, **kwargs):
        if self._name(trade) not in RULES:
            return super().custom_stoploss(
                pair, trade, current_rate, after_fill, **kwargs
            )
        stop = trade.open_rate * (1 - STOP["crypto"])
        return max(0.00001, 1 - stop / current_rate)

    def custom_exit(self, pair, trade, current_time, current_rate, **kwargs):
        name = self._name(trade)
        if name not in RULES:
            return super().custom_exit(pair, trade, current_time, **kwargs)
        return exit_check(
            "crypto",
            name,
            trade.open_rate,
            current_rate,
            (current_time - trade.open_date_utc).total_seconds(),
            current_time.timestamp(),
            legacy=(pair, trade.enter_tag) in self.previous_targets,
        )
