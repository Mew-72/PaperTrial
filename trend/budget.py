"""Shared launch and research sizing for a single paper wallet."""

from decimal import ROUND_DOWN, Decimal


def allocation(wallet, slots):
    if slots not in (1, 4):
        raise ValueError("Use one or four slots")
    # A fixed ceiling prevents reinvesting profits. Keep 1% for entry costs.
    stake = (Decimal(str(wallet)) * Decimal("0.99") / slots).quantize(
        Decimal("0.01"), rounding=ROUND_DOWN
    )
    if stake < 6:
        raise ValueError("Wallet too small for the selected number of slots")
    return {
        "FREQTRADE__DRY_RUN": "true",
        "FREQTRADE__DRY_RUN_WALLET": str(wallet),
        "FREQTRADE__MAX_OPEN_TRADES": str(slots),
        "FREQTRADE__STAKE_AMOUNT": str(stake),
        "FREQTRADE__TRADABLE_BALANCE_RATIO": "0.99",
        "FREQTRADE__AMEND_LAST_STAKE_AMOUNT": "true",
        "FREQTRADE__FORCE_ENTRY_ENABLE": "false",
    }
