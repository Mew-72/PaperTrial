"""Closed-candle rules shared by the Freqtrade worker and historical runs."""

from dataclasses import dataclass
from datetime import timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
DAILY_LIMIT = 4
BAR = timedelta(minutes=5)
# Minutes in a candle, price stop, maximum holding time in minutes (0 = no timer).
RULES = {
    "trend": (1440, 0.10, 0),
    "swing": (240, 0.05, 3 * 1440),
    "momentum": (60, 0.03, 1440),
    "reversion": (15, 0.02, 240),
    "breakout": (5, 0.015, 120),
}
INTERVALS = dict(zip(RULES, ("1d", "4h", "1h", "15m", "5m"), strict=True))


def signals(name, frame):
    """A positive score is an entry. Rank by volume relative to the prior 20 bars."""
    close, volume = frame.close, frame.volume
    mean = close.rolling(20).mean()
    trend = close.rolling(100).mean()
    relative = volume / volume.shift().rolling(20).mean().replace(0, float("nan"))
    if name == "trend":  # QuietBreakout
        returns = close.pct_change(fill_method=None)
        quiet = returns.rolling(14).std().shift() < returns.rolling(60).std().shift()
        enter = quiet & (close > close.shift().rolling(20).max()) & (close > trend)
        leave = close < close.shift().rolling(10).min()
    elif name == "swing":
        # Recover the 20-bar mean in a rising four-hour trend.
        enter = (
            (close.shift() <= mean.shift())
            & (close > mean)
            & (mean > trend)
            & (trend > trend.shift(5))
        )
        leave = (close < mean) | (mean <= trend)
    elif name == "momentum":
        move = close.pct_change(6, fill_method=None)
        enter = (
            (move > 0.02)
            & (move.shift() <= 0.02)
            & (close > mean)
            & (mean > trend)
            & (relative > 1.5)
        )
        leave = (close < mean) | (move < 0)
    elif name == "reversion":
        lower = mean - 2 * close.rolling(20).std()
        enter = (close.shift() < lower.shift()) & (close >= lower) & (close > trend)
        leave = (close >= mean) | (close < trend)
    elif name == "breakout":
        ceiling = frame.high.shift().rolling(24).max()
        enter = (
            (close > ceiling) & (close > trend) & (relative >= 2) & (close > frame.open)
        )
        leave = close < close.shift().rolling(10).min()
    else:
        raise ValueError(name)
    score = relative.where(enter & ~leave & (volume > 0), 0).fillna(0)
    return score, leave


def indicators(base, get_frame):
    # All timestamps denote candle OPEN. Index by close to avoid using unfinished
    # informative candles. Only exit states can carry over to the next 5m close.
    target = base.date + BAR
    for name, tf in INTERVALS.items():
        frame = base if tf == "5m" else get_frame(tf)
        if frame.empty:
            base[name] = 0.0
            base["exit_" + name] = False
            continue
        score, leave = signals(name, frame)
        duration = timedelta(minutes=RULES[name][0])
        score.index = leave.index = frame.date + duration
        base[name] = score.reindex(target, fill_value=0).to_numpy()
        base["exit_" + name] = leave.reindex(
            target, method="ffill", tolerance=duration - BAR, fill_value=False
        ).to_numpy()
    return base


@dataclass(frozen=True)
class Signal:
    pair: str
    name: str
    stamp: int  # UTC close time, seconds
    score: float

    @property
    def tag(self):
        return f"{self.name}@{self.stamp}"


def day_start(now):
    return now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0)


def daily_used(trades, now):
    # Include already closed trades. Reserve a place for an unfilled entry until
    # Freqtrade cancels it. A prior-day holding never consumes today's allowance.
    start = day_start(now)
    count = 0
    for trade in trades:
        filled = trade.date_entry_fill_utc
        if filled is not None:
            count += start <= filled < start + timedelta(days=1)
        elif trade.is_open:
            count += 1
    return count


def rank(signals, held, used, slots, frozen, unavailable):
    """Make one deterministic cross-pair decision per signal batch."""
    decisions = {}
    chosen = set()
    for s in sorted(
        signals, key=lambda s: (-s.score, s.pair, list(RULES).index(s.name))
    ):
        if s.pair in unavailable:
            reason = unavailable[s.pair]
        elif frozen:
            reason = "loss_freeze"
        elif used >= DAILY_LIMIT:
            reason = "daily_limit"
        elif s.pair in held:
            reason = "already_open"
        elif s.pair in chosen:
            reason = "same_pair"
        elif len(held) >= slots:
            reason = "wallet_full"
        elif len(chosen) >= min(DAILY_LIMIT - used, slots - len(held)):
            reason = "lower_rank"
        else:
            reason = "selected"
            chosen.add(s.pair)
        decisions[s] = reason
    return decisions


def exit_reason(name, row, age_minutes):
    if row is not None and row["exit_" + name]:
        return name + "_exit"
    maximum = RULES[name][2]
    if maximum and age_minutes >= maximum:
        return "time_limit"
    return None
