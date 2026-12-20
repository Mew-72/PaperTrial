"""One long-only, five-timeframe Freqtrade wallet. The journal runs only in dry-run."""

import logging
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from freqtrade.enums import RunMode
from freqtrade.persistence import Trade

if __package__:
    from .Channel import Channel
    from .journal import Journal
    from .portfolio import (
        DAILY_LIMIT,
        INTERVALS,
        RULES,
        Signal,
        daily_used,
        day_start,
        exit_reason,
        indicators,
        rank,
    )
else:  # Freqtrade imports individual strategy files at top level.
    from Channel import Channel
    from journal import Journal
    from portfolio import (
        DAILY_LIMIT,
        INTERVALS,
        RULES,
        Signal,
        daily_used,
        day_start,
        exit_reason,
        indicators,
        rank,
    )

log = logging.getLogger(__name__)


class MultiSignal(Channel):
    timeframe = "5m"
    startup_candle_count = 110
    stoploss = -0.10
    use_custom_stoploss = True

    def bot_start(self, **kwargs):
        super().bot_start(**kwargs)
        self.scheduled = defaultdict(list)
        self.allowed = set()
        self.last_scan = None
        self.waiting_since = {}
        self.journal = None
        if self.config["runmode"] == RunMode.DRY_RUN:
            self.journal = Journal(Path(self.config["user_data_dir"]) / "runtime")

    def informative_pairs(self):
        return [
            (pair, tf)
            for pair in self.dp.current_whitelist()
            for tf in INTERVALS.values()
            if tf != self.timeframe
        ]

    def populate_indicators(self, dataframe, metadata):
        return indicators(
            dataframe,
            lambda tf: self.dp.get_pair_dataframe(pair=metadata["pair"], timeframe=tf),
        )

    def populate_entry_trend(self, dataframe, metadata):
        # Freqtrade permits one entry per pair. The journal sees all five scores.
        scores = dataframe[list(RULES)]
        mask = scores.max(axis=1) > 0
        dataframe["enter_long"] = mask.astype(int)
        winners = scores[mask].idxmax(axis=1)
        stamps = dataframe.loc[mask, "date"].dt.as_unit("s").astype("int64") + 300
        dataframe["enter_tag"] = winners + "@" + stamps.astype(str)
        if self.journal is None:
            # Offline only. The simulator consults exactly one close timestamp at a time.
            for index, name in winners.items():
                stamp = int(stamps.at[index])
                self.scheduled[stamp].append(
                    Signal(metadata["pair"], name, stamp, scores.at[index, name])
                )
        return dataframe

    def populate_exit_trend(self, dataframe, metadata):
        # custom_exit applies the exit rule belonging to the filled entry.
        dataframe["exit_long"] = 0
        return dataframe

    def _risk(self, now):
        opened = Trade.get_trades_proxy(is_open=True)
        closed = Trade.get_trades_proxy(
            close_date=day_start(now).astimezone(UTC) - timedelta(microseconds=1)
        )
        used = daily_used([*opened, *closed], now)
        frozen = (
            Trade.get_total_closed_profit() <= -0.05 * self.config["dry_run_wallet"]
        )
        return (
            {trade.pair for trade in opened},
            used,
            self.config["max_open_trades"],
            frozen,
        )

    def _signals(self, stamp, rows):
        return [
            Signal(pair, name, stamp, float(row[name]))
            for pair, row in rows.items()
            for name in RULES
            if row[name] > 0
        ]

    def analyze(self, pairs):
        # Freqtrade calls analysis even when paused or out of slots, before trying
        # entries in whitelist order. Publish only a fully recorded batch.
        super().analyze(pairs)
        now = datetime.now(UTC)
        stamp = int(now.timestamp()) // 300 * 300
        if self.last_scan == stamp:
            return
        self.allowed = set()
        try:
            rows = {}
            for pair in pairs:
                df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
                if not df.empty and int(df.date.iloc[-1].timestamp()) + 300 == stamp:
                    rows[pair] = df.iloc[-1]
            if len(rows) != len(pairs):
                # The initial fetch can straddle a candle close. Give the next
                # refresh a chance even on a slow start, without delaying exits.
                since = self.waiting_since.setdefault(stamp, now)
                if not rows or (now - since).total_seconds() < 60:
                    return
                log.warning(
                    "Missing fresh candles for %s", sorted(set(pairs) - rows.keys())
                )
            self.waiting_since.clear()
            signals = self._signals(stamp, rows)
            self.allowed = self.journal.scan(
                stamp,
                rows,
                signals,
                self._risk(now),
                self.dp.orderbook,
                float(self.config["stake_amount"]),
                self.config["fee"],
            )
            self.last_scan = stamp
            log.info(
                "Scanned %d/%d pairs, %d signals, %d selected",
                len(rows),
                len(pairs),
                len(signals),
                len(self.allowed),
            )
        except Exception:
            # Keep Freqtrade's independent exit and stop handling operational.
            log.exception("Cannot complete opportunity scan. Blocking entries.")

    def get_entry_signal(self, pair, timeframe, dataframe):
        signal, tag = super().get_entry_signal(pair, timeframe, dataframe)
        return (signal, tag) if (pair, tag) in self.allowed else (None, None)

    def confirm_trade_entry(self, pair, **kwargs):
        # Freqtrade defaults to True on callback errors, so fail closed here.
        try:
            now = kwargs["current_time"]
            tag = kwargs["entry_tag"]
            stamp = int(now.timestamp()) // 300 * 300
            if (
                not tag
                or tag.partition("@")[2] != str(stamp)
                or kwargs["side"] != "long"
            ):
                return False
            held, used, slots, frozen = self._risk(now)
            if self.journal is None:
                choices = rank(
                    self.scheduled.get(stamp, ()), held, used, slots, frozen, {}
                )
                return super().confirm_trade_entry(pair, **kwargs) and any(
                    (s.pair, s.tag) == (pair, tag) and reason == "selected"
                    for s, reason in choices.items()
                )
            if (pair, tag) not in self.allowed:
                return False
            self.allowed.remove((pair, tag))
            reason = "submitted"
            if used >= DAILY_LIMIT:
                reason = "daily_limit"
            elif frozen:
                reason = frozen if isinstance(frozen, str) else "loss_freeze"
            elif pair in held or len(held) >= slots:
                reason = "wallet_full"
            elif not super().confirm_trade_entry(pair, **kwargs):
                reason = "stake_or_risk"
            return self.journal.claim(pair, tag, reason) and reason == "submitted"
        except Exception:
            log.exception("Cannot verify daily allowance or signal. Skipping entry.")
            return False

    @staticmethod
    def _name(trade):
        # Existing untagged QuietBreakout positions retain their daily exit.
        return (trade.enter_tag or "trend").partition("@")[0]

    def custom_stoploss(self, pair, trade, current_rate, after_fill, **kwargs):
        stop = trade.open_rate * (1 - RULES[self._name(trade)][1])
        return 1 - stop / current_rate if current_rate > stop else None

    def custom_exit(self, pair, trade, current_time, **kwargs):
        name = self._name(trade)
        df, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        row = None if df.empty else df.iloc[-1]
        age = (current_time - trade.open_date_utc).total_seconds() / 60
        return exit_reason(name, row, age)
