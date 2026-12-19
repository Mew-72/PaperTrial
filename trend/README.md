# PaperTrial with Freqtrade

The launcher runs **QuietBreakout** with live Binance spot data and simulated money. It uses a separate account from the Coinbase worker. No exchange key is needed. The monthly target is an evaluation criterion. The bot can lose money or hold cash for months.

## Start in a Codespace

Use the branch containing this directory. The Python 3.12 dev container runs setup and tests on creation. For an existing Codespace, stop the old worker, update the branch, then run these commands from the repository root.

```sh
bash .devcontainer/setup.sh
bash trend/paper.sh --check
bash trend/paper.sh
```

The launcher uses Bash and Linux `flock`. A second launch in the same checkout exits with code 75 while the first process holds the lock. Stopping the worker or suspending the Codespace interrupts stop monitoring. Use Ctrl-C for a clean shutdown and the same command to resume. Codespaces can suspend when idle.

### Native Telegram controls

1. Set `TG_TOKEN` and `TG_CHAT` in Codespaces secrets or in an ignored `.env`. Use one `KEY=value` per line. The launcher reads the environment first, then the repository root, then `trend/.env`. It also accepts `FREQTRADE__TELEGRAM__TOKEN` and `FREQTRADE__TELEGRAM__CHAT_ID`. Restart the Codespace if newly configured secrets aren't visible. Keep tokens out of Git and chat.
2. Send `/start` privately to the bot. Use your positive numeric chat ID. Stop any other poller using that token, including the original basket worker, or use a separate token. An active webhook blocks launch.
3. Run `--check` before starting. It validates the bot, private chat, market tickers and budget without consuming updates, sending a message or opening a position. A successful check cannot detect a competing poller. A Binance restriction in the host region may prevent market access.
4. Look for the dry-run notice and a `RUNNING` heartbeat. The [native Telegram integration](https://www.freqtrade.io/en/stable/telegram-usage/) sends startup and order notices, including fills. The launcher restricts commands to the configured private chat and user. Use `--no-telegram` explicitly for an isolated test.

| Command | Action |
| --- | --- |
| `/health` | Check the worker heartbeat |
| `/status`, `/balance` | Inspect open trades and simulated balances |
| `/profit`, `/daily`, `/monthly`, `/performance` | Review results in the current database |
| `/pause`, `/start` | Pause new entries while managing exits, or resume trading |
| `/help` | Show the installed version's commands |

### One ₹5,000 wallet

On first launch the bot converts ₹5,000 to simulated USDT using a recent CoinGecko Tether/INR reference price, with the WazirX USDT/INR ask as fallback. It rejects quotes older than ten minutes. This is a paper conversion, with no INR purchase or ongoing FX revaluation. The rate and slot count persist in `trend/runtime/wallet.json`. Keep it with `trend/runtime/paper.sqlite` across restarts. Deleting a Codespace can erase both. Earlier `small.sqlite` and `basket.db` histories stay separate.

- Default **four slots**. Each can use up to 24.75% of the initial wallet. At ₹92.26 per USDT, the wallet starts at 54.19 USDT and each order is capped at 13.41 USDT.
- Optional **one slot**. Use `bash trend/paper.sh --slots 1` on the first launch only. This allows up to 99% in a single position. Concentrated losses can be substantially larger.
- The bot reserves 1% for costs, rounds stake ceilings down and can reduce the last order to fit available cash. Telegram may show the tradable 99% separately from the total balance. Profits do not increase the stake ceiling. Unused slots stay in cash. No shorting, leverage or forced entries.
- The bot blocks new entries at a cumulative realized loss of 5% of the initial wallet. A loss of about ₹250 can therefore leave the bot monitoring without buying. Exits stay active. If no trades remain open, this freeze persists on restart. It cannot cap losses from open positions, gaps or fees.

### When it trades

QuietBreakout considers BTC, ETH, SOL and DOGE against USDT after the daily UTC close (05:30 India time). An entry needs all three conditions.

- The close exceeds the preceding 20 daily closes and the 100-day simple average.
- Volatility of the previous 14 daily returns is below that of the previous 60.
- Volume is positive and the entry signal is at most five minutes old.

It exits below the preceding 10 closes or on a 10% price stop. Prices and order book quotes are live. Orders and fills are simulated. No day-one trade is forced. Use the launcher to apply the budget and Telegram settings. Running Freqtrade directly with only `config.json` uses the older research defaults.

## Evidence and limitations

The [comparison](study.csv) uses the same 54.19 USDT starting balance per independent run. We selected QuietBreakout after comparing eight rules and two allocations. These historical results include selection bias. The four chosen coins also reflect survivor bias.

| Four-slot QuietBreakout | Net return | Max daily drawdown | Months ≥5% | Months ≥10% |
| --- | ---: | ---: | ---: | ---: |
| Jan 2024 through Nov 2026 | +86.82% | 26.48% | 5/35 | 3/35 |
| Fresh start Dec 2025 through Nov 2026 | +0.94% | 9.37% | 1/12 | 1/12 |
| Same fresh start at 1% per fill | −5.34% | 5.48% | 0/12 | 0/12 |
| Same fresh start on XRP, LTC, ADA and LINK | −6.14% | 6.14% | 0/12 | 0/12 |

In the longer run only 9 of 35 months were positive. One DOGE trade produced 26.87 of the 47.05 USDT gain. Across nine overlapping one-year starts six months apart, the four-slot strategy finished positive three times. The one-slot version lost 11.06% in the latest full year. **The results do not support a 5% monthly floor.** Keep the candidate paper-only and record forward performance without changing settings mid-trial.

[Monthly returns](monthly.csv) include inactive months. They mark open positions to estimated liquidation value at each UTC month end. Telegram's realized-profit summaries can differ. Returns are in USDT with a fixed reference conversion. Fees and estimated slippage total 0.65% per fill. Taxes, live spreads, latency, exchange outages, currency conversion costs and historical changes to minimum orders are outside the model.

### Reproduce the study

Run setup first. From the repository root, use one evaluation at a time.

```sh
cd trend
source .venv/bin/activate
python history.py
python history.py --timeframe 4h
python history.py --other
python study.py
```

The evaluator runs Freqtrade on daily and four-hour bars. It logs each comparison in `backtest_results/research/`. Use `python study.py --reuse` only if the input data, code and settings match those archives. The study contains 83 strategy results across 28 runs, including passive controls. Periods overlap. Do not add their returns. Each starts with a new wallet. Backtests enter on the following bar and force liquidation at the final bar. Daily marked drawdown can miss intraday losses.

- Daily candidates include Channel, a 3% moving-average band, a 20/90 crossover, momentum relative to BTC, a pullback recovery and QuietBreakout. FastChannel and FastDip apply the channel and pullback rules to four-hour candles.
- `1d` and `4h` identify the signal interval. `high` and `low` test costs of 1% and 0.15% per fill. `detail` uses four-hour candles inside daily trades. `other` changes the four assets. Hold takes four equal stakes. Cash earns 0%. The `above_5` and `above_10` columns count months meeting or exceeding the target.
- Freqtrade found no biased entry or exit in the 50-signal QuietBreakout sample. The BTC indicator comparison showed no variation across tested warm-up lengths. These checks address calculation timing, not return reliability.

```sh
freqtrade lookahead-analysis --userdir . -c config.json -s QuietBreakout --timerange 20240101-20261130 --minimum-trade-amount 10 --targeted-trade-amount 50
freqtrade recursive-analysis --userdir . -c config.json -s QuietBreakout --timerange 20210101-20261130 -p BTC/USDT --startup-candle 100 150 300 500
```

### Research inputs

[Liu and Tsyvinski](https://www.nber.org/papers/w24877) studied cryptocurrency momentum. [Grayscale](https://research.grayscale.com/reports/the-trend-is-your-friend-managing-bitcoins-volatility-with-momentum-signals) discusses moving averages. A [QuantConnect forum discussion](https://www.quantconnect.com/forum/discussion/10039/dual-momentum-with-out-days/) considers momentum filters and repeated reversals. Reddit discussions on [fees](https://www.reddit.com/r/algotrading/comments/12y09zh/) and [overfitting](https://www.reddit.com/r/algotrading/comments/1j187b3/) informed the cost and robustness checks. Performance figures here come from the repository's simulations.

## Earlier 60 USDT experiment

- Start with 60 USDT, equivalent to 5,000 points at PaperTrial's fixed conversion. No borrowing, shorting or compounding. Trade BTC, ETH, SOL and DOGE, with at most one position per coin.
- A completed daily close must exceed the preceding 55 closes and its 100-day simple moving average. Exit below the preceding 20 closes. Signals use completed bars. Backtests fill at the following open. In paper mode new entry signals expire after five minutes.
- Channel allocates 12 USDT with a 15% price stop. SmallChannel uses 6 USDT and a 10% stop, skipping markets whose minimum exceeds that stake. The smaller variant was designed after inspecting the first results.
- Block new entries when cumulative realized P&L is at or below −5% of starting capital. Open positions can still exit and restore eligibility. This is **not a cap on losses**. Simultaneous positions, gaps, fees and delays can push losses beyond 5%.
- Hold buys all four coins at 12 USDT each at the first available fill, leaving roughly 20% cash. SmallChannel has roughly half this maximum exposure. Uninvested cash earns zero. Each wallet is independent.

### Reproducing the earlier comparison

```sh
python history.py
python evaluate.py
```

The downloader validates 2,282 daily UTC bars per asset from September 2020 through November 2026, including indicator warm-up. The evaluator runs Freqtrade with fresh 60 USDT wallets and writes [results.csv](results.csv). Run one evaluation at a time. Freqtrade fetches current exchange rules, so minimums, rounding and future results may change. The date ranges include the last listed bar. Open positions are liquidated by the backtester at the end.

The baseline charges 0.65% on each fill, combining the repository's 0.60% fee assumption and 0.05% estimated slippage. The stress test charges 1% per fill. Actual spreads, order book depth, intraday execution, taxes and exchange outages are not modeled. Daily drawdown includes unrealized losses and estimated liquidation costs at daily closes. Intraday drawdown can be worse.

### Earlier results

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
