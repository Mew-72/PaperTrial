"""Time windows and directional evidence shared by the worker and offline reports."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SLOTS = {"before_open": (9, 5), "mid_session": (12, 30)}
TTL = 6 * 3600
WINDOW = 15 * 60


def due(now):
    local = datetime.fromtimestamp(now, IST)
    for name, (hour, minute) in SLOTS.items():
        start = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if 0 <= now - start.timestamp() < WINDOW:
            return str(local.date()), name
    return None


def equity(symbol):
    return symbol != "CRYPTO" and not symbol.endswith("/USDT")


def equity_window(now):
    """Include overnight and Friday-after-close events in Monday's search."""
    local = datetime.fromtimestamp(now, IST)
    close = local.replace(hour=15, minute=30, second=0, microsecond=0)
    prior = close - timedelta(days=1)
    while prior.weekday() >= 5:
        prior -= timedelta(days=1)
    return int(prior.timestamp()), int(close.timestamp())


def view(risk, danger, support, against, direction):
    # These are ordinal AI opinions, never estimates of expected returns.
    if risk or (danger is not None and danger >= 0.75):
        return "high_risk"
    if against is not None and against >= 0.65:
        return "adverse"
    if (
        direction == "up"
        and support is not None
        and support >= 0.6
        and against is not None
        and against < 0.4
    ):
        return "favorable"
    return "neutral"


def combine(*items):
    """Preserve active vetoes across refreshes and across market and issuer news."""
    order = {"high_risk": 3, "adverse": 2, "favorable": 1, "neutral": 0}
    return max(
        (item for item in items if item),
        key=lambda item: (
            order.get(item.get("bias"), 3 if item.get("veto") else 0),
            item.get("published", 0),
            item.get("request", 0),
        ),
        default=None,
    )
