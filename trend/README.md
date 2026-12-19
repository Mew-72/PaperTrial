# Daily spot trend experiment

This paper bot tests whether holding breakouts for weeks can cover PaperTrial's trading costs. It runs separately from the Coinbase basket and uses public Binance USDT spot prices. The two exchanges can give different signals and fills.

## GitHub Codespaces

Create a 2-core Codespace on the branch containing this directory. The Python 3.12 dev container installs both sets of requirements in `trend/.venv` and runs the repository and strategy tests. It leaves trading stopped. From the repository root, start the smaller paper wallet with

```sh
bash trend/paper.sh
```

Look for the dry-run notice and a `RUNNING` heartbeat. If the Binance API is unavailable in the Codespace region, the offline tests can still pass but the worker needs working market access. Stop with Ctrl-C. Codespaces can suspend when idle, so this is for supervised testing. Restart with the same command to reuse `trend/small.sqlite`. Deleting the Codespace deletes its local wallet history.

To rerun setup after a dependency change, use `bash .devcontainer/setup.sh` with the worker stopped.

## Run a paper wallet outside Codespaces

Use Python 3.12 in a separate environment. Run these commands from this directory. No exchange credentials are needed. The machine must be able to access the Binance public API.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest test_trend
freqtrade trade --userdir . -c config.json --strategy SmallChannel --db-url sqlite:///small.sqlite
```

Use Ctrl-C to stop. Repeat the same command to resume. To compare with the larger trades, use a separate process with `--strategy Channel --db-url sqlite:///channel.sqlite`. Keep one process per database. Both strategies require dry run. No Telegram token or existing PaperTrial account state is used.

The first eligible entry is normally just after midnight UTC. A quiet week is possible. Running continuously matters because stops depend on the worker and the market feed. Track simulated fills and missed signals going forward before drawing conclusions from the historical results.

## Rules

- Start with 60 USDT, equivalent to 5,000 points at PaperTrial's fixed conversion. No borrowing, shorting or compounding. Trade BTC, ETH, SOL and DOGE, with at most one position per coin.
- A completed daily close must exceed the preceding 55 closes and its 100-day simple moving average. Exit below the preceding 20 closes. Signals use completed bars. Backtests fill at the following open. In paper mode new entry signals expire after five minutes.
- Channel allocates 12 USDT with a 15% price stop. SmallChannel uses 6 USDT and a 10% stop, skipping markets whose minimum exceeds that stake. The smaller variant was designed after inspecting the first results.
- Block new entries when cumulative realized P&L is at or below −5% of starting capital. Open positions can still exit and restore eligibility. This is **not a cap on losses**. Simultaneous positions, gaps, fees and delays can push losses beyond 5%.
- Hold buys all four coins at 12 USDT each at the first available fill, leaving roughly 20% cash. SmallChannel has roughly half this maximum exposure. Uninvested cash earns zero. Each wallet is independent.

## Reproduce the comparison

```sh
python history.py
python evaluate.py
```

The downloader validates 2,282 daily UTC bars per asset from September 2020 through November 2026, including indicator warm-up. The evaluator runs Freqtrade with fresh 60 USDT wallets and writes [results.csv](results.csv). Run one evaluation at a time. Freqtrade fetches current exchange rules, so minimums, rounding and future results may change. The date ranges include the last listed bar. Open positions are liquidated by the backtester at the end.

The baseline charges 0.65% on each fill, combining the repository's 0.60% fee assumption and 0.05% estimated slippage. The stress test charges 1% per fill. Actual spreads, order book depth, intraday execution, taxes and exchange outages are not modeled. Daily drawdown includes unrealized losses and estimated liquidation costs at daily closes. Intraday drawdown can be worse.

## Results

Cumulative net returns from separate starts, with no interest on cash.

| Period | Channel | SmallChannel | Hold |
| --- | ---: | ---: | ---: |
| Jan 2021 – Dec 2023 | +355.64% | +175.84% | +1,424.15% |
| Jan 2024 – Nov 2026 | +49.57% | +21.30% | −14.22% |
| Same later period at 1% per side | +43.73% | +18.24% | −14.73% |

In the later baseline period Channel won 14 of 41 trades. One DOGE trade earned 23.94 USDT out of 29.74 USDT total profit. Daily maximum drawdowns were 25.70% for Channel, 15.47% for SmallChannel and 65.31% for Hold. The early period includes extraordinary SOL and DOGE appreciation. Selecting these four coins retrospectively introduces survivor bias.

Freqtrade's lookahead analysis reported no biased entries or exits in a 15-trade Channel sample. This checks signal timing under the tool's modified wallet and sizing assumptions. It cannot establish future profitability.

```sh
freqtrade lookahead-analysis --userdir . -c config.json -s Channel --timerange 20240101-20261130 --minimum-trade-amount 5 --targeted-trade-amount 15
```

### Starting date sensitivity

Each row below summarizes nine 12-month windows starting every six months from December 2021 through December 2025. They overlap and share market events. These are retrospective comparisons, not nine independent trials.

| Wallet | Positive windows | Median net return | Dec 2025 – Nov 2026 |
| --- | ---: | ---: | ---: |
| Channel | 3/9 | −6.47% | −7.96% |
| SmallChannel | 4/9 | −3.59% | −3.59% |
| Hold | 4/9 | −13.02% | −34.58% |
| Cash | 0/9 | 0% | 0% |

Neither strategy consistently beat cash. Keep this as a paper experiment. For a forward test, freeze the rules and record the start date before observing new returns. Compare against cash and the same four-coin basket over the full period, including any time with entries frozen.
