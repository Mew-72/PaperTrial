# Adaptive paper trading

`bash trend/paper.sh` runs Freqtrade on Binance spot and, with an Upstox token, a second cash-equity simulator. Each uses ₹5,000 of **separate simulated capital**. Running both simulates ₹10,000 in total. There is no transfer between wallets, no leverage and no real order option.

**The current 1:3 models are observing both markets.** No wallet qualified in the latest check. The crypto verification lost ₹254.53 and no stock rule passed. The worker continues to score and follow hypothetical trades. See the [results](research/README.md) for target frequency and limitations.

## Upgrade the paper worker

Stop the running worker with Ctrl+C and back up the **whole** ignored `trend/runtime/` directory while stopped. Keep the same checkout so the wallet, fills and old open trades survive. Run from the repository root.

```bash
git fetch origin
git switch feature/session-news-risk-reward
git pull --ff-only
bash .devcontainer/setup.sh
bash trend/paper.sh --check
bash trend/paper.sh
```

Use `--no-telegram` on both launcher commands to run without Telegram. The check reads the chat configuration, live Binance prices, order book, currency reference or saved wallet, model files and optionally NSE status. It does not send chat messages or make AI calls. The Linux launcher uses a lock. Exit 75 means another worker owns it. A Codespace suspension stops all monitoring, stops, exits and alerts. After restart, the process resumes from the saved ledgers and checks fresh quotes. It cannot reconstruct live fills during downtime.

### Credentials and cost

Use Codespaces secrets or one KEY=value per line in a private, ignored .env. Existing environment variables have priority over the root file and then trend/.env. Restart the worker after changes. Never commit a token or put it in chat.

| Setting | Purpose |
| --- | --- |
| TG_TOKEN, TG_CHAT | Dedicated BotFather token and your positive numeric private chat ID. Message the bot privately with /start. Only one process may poll that token. |
| UPSTOX_TOKEN | Enables read-only NSE data. Supply a fresh token if it expires. Leave unset for Binance alone. No Binance credentials are required. |
| PAPER_NEWS | Defaults to 0. Set to 1 to opt in to potentially billable background calls. |
| OPENAI_API_KEY, OPENAI_MODEL | Enables [Responses web search](https://developers.openai.com/api/docs/guides/tools-web-search) when opted in. The default model is gpt-6.3-astra. Use a model supporting web search and structured output. |
| GEMINI_API_KEY | Enables [Gemini Decision 2](https://ai.google.dev/api/decisions/create-decision) on public news events found by the search. Requires access to that beta model. |

### Two market reviews

With PAPER_NEWS=1 and credentials, the worker starts a combined public news search at **09:05 IST** and **12:30 IST**. NSE symbols participate on weekdays when UPSTOX_TOKEN is configured. Binance follows both windows every day. The news calendar does not exclude exchange holidays. The stock simulator independently checks that NSE is open before trading. Each slot has a 15-minute startup grace period. A persistent reservation prevents duplicate paid searches even after failure or restart. Missed slots are skipped.

- OpenAI looks for earnings, guidance, filings, macro developments and market disruptions. It separates factual summaries from expected direction and a short explanation of the likely price effect. Only cited HTTPS links and dated reports are accepted. NSE searches cover the period since the previous weekday close, including weekend news on Mondays. Stock assessments expire at 15:30 IST. Crypto evidence expires six hours after publication. The two searches leave overnight gaps for crypto.
- Gemini receives public evidence and the applicable holding horizon. It independently scores serious risk, support and grounds to reject a long. The worker keeps private quotes, portfolio data, trading credentials and technical features local. These AI scores are opinions. News can be missed or misinterpreted. A source link cannot establish the truth of a claim.
- A credible high-risk flag, Gemini danger score of at least 0.75 or adverse score of at least 0.65 blocks entry. An active stock or market veto wins over favorable coverage. For an upward assessment, Gemini support of at least 0.60 and adverse score below 0.40 favor a trade only within the same five-basis-point band of predicted net return. A missing review is flagged and leaves the local checks in control. Neither a model API nor a web search runs during order selection.
- Each review can request up to 12 Gemini assessments. The combined limit is **two searches and 24 Gemini requests per IST day**, including failed attempts. These limits count requests. Currency costs depend on provider pricing, tools and tokens. Daily usage, review status, cited evidence, model and prompt version are recorded locally.

## How a trade qualifies

The worker scans completed five-minute candles, with 15-minute, one-hour, four-hour and daily context. It watches [20 Binance pairs](multi.json) and [16 NSE stocks](strategies/lab/india.py) across banking, energy, IT, power, consumer goods, metals, defence and pharma. BTC and Nifty 50 provide context. The previous five crypto rules remain observable. Existing trades retain their earlier exits, including the original daily rule.

1. The [16 short-horizon rules](strategies/lab/rules.py) cover momentum, pullbacks, breakouts, compression, trend, failed lows, rebound, relative strength and opening ranges. Indicators use only completed candles. Gaps, zero-volume crypto bars in the 310-bar lookback, invalid prices, weak depth, a spread above 10 basis points and entries older than 90 seconds are rejected.
2. Two local LightGBM models per market estimate net percentage return and a win score. Candidates need a positive net estimate and a score of at least 0.32. Scores are experimental and uncalibrated. Rules must pass both the rule and constrained-wallet checks in the [verification protocol](research/README.md).
3. The local decision combines the latest available news with the live technical screen, verified strategy, book and wallet limits. New paper positions must offer **at least ₹3 of estimated net upside per ₹1 at risk**. The worker checks each plan at the signal ask and again at the proposed order price and size. Upstox checks the exact whole-share quantity on both sides of the book. Binance confirmation checks fresh spread, depth, price impact and the stake ceiling again. A new veto, model replacement or expired model cancels a pending entry.
4. A background task checks for a new IST week at startup and every 30 minutes. After five recent dates with completed observations it can roll the historical verification window forward with new outcomes. Evidence from the previous, smaller targets is excluded. After 49 days of history the worker can verify from forward observations alone. After 56 days it attempts a refit with at least 300 training examples and both outcomes. A model older than 56 days cannot open trades. Keep the worker running to collect observations.

| Per-wallet setting | Binance | Upstox |
| --- | --- | --- |
| Initial amount | ₹5,000 in paper USDT at initial saved FX | ₹5,000 cash |
| Positions | Four by default, each up to 24.75% of initial capital | Two positions, up to ₹2,100 each, whole shares |
| Scheduled holding time | 3 to 72 hours by rule, earlier stops and targets | Same day, first entry at 09:20 IST, last before 14:40, close from 15:10 |
| Stop and target from entry | −1.5% and +5.8% | −0.6% and +3.4% |
| Cost model | 0.15% each side including 0.05% allowance | Estimated [Upstox charges](https://upstox.com/brokerage-charges/) and 0.05% allowance each side |

**Planned payoff differs from realized profit.** On a ₹2,100 stock position these thresholds model a loss of ₹20.38 at the stop and a gain of ₹63.45 at the target after estimated intraday costs. At the ₹1,237.50 crypto ceiling the estimates are ₹22.25 and ₹67.95. The calculation uses the entry ask, executable exit bids, estimated costs on each leg and measured depth impact at selection. A substandard plan is rejected without widening the target. Slippage, gaps, partial liquidity and time exits can worsen the realized ratio. Positions and shadows from the earlier worker keep their existing exits.

The Binance budget uses a recent CoinGecko USDT/INR reference, with a WazirX ask fallback. The conversion and slot count persist in wallet.json. The optional first-run `--slots 1` limits concurrency to one and keeps the same per-position ceiling. Freqtrade's initial safety stop can display 10% before it applies the tighter custom stop. The NSE worker checks the exchange session, quotes and whole-share depth. If the bid is too small, the NSE worker saves the exit reason and waits for a fresh bid with enough shares, even after a restart or price rebound. If it misses the scheduled exit it retries in an open session and estimates delivery charges for an overnight position. Outages, gaps, polling and liquidity can extend holds and increase losses.

**Each wallet** permits four filled entries per IST day, pauses new entries at ₹100 of realized net daily loss until midnight, and freezes new entries after ₹250 of cumulative realized net loss. These limits remain triggered through a later recovery and restart. They cannot cap losses on existing positions. Scans, shadow trades and exits continue. Taxes on profits, crypto GST, TDS and conversion costs are excluded.

## Telegram and logs

Freqtrade is the only Telegram poller. The private chat receives its Binance notices, NSE paper fills and a combined report for the previous India day from 00:05 IST. When offline, the next startup can catch up the most recent day. Delivery requires network access. Use /desk to see the additional controls. Pause, resume, start and stop commands expire after two minutes.

| Command | What it shows or does |
| --- | --- |
| /report, /positions, /nse | Both ledgers, holdings or the stock account |
| /recent, /why BTC, /why 1 | Recent decisions, expected price impact, net risk and reward, or the rationale for a symbol or fill ID. IDs are local to each wallet. |
| /rejected, /leaderboard, /models | Skipped wins and losses, 35-day shadow averages, model checks and eligibility |
| /news, /costs | Public evidence, usage counts and trading-cost estimates |
| /pause, /resume or /start | Pause both entry paths or resume within the risk limits |
| /health, /status, /balance, /profit, /daily, /monthly | Native Binance controls |
| /stop | Stops Freqtrade including crypto exits and pauses stock entries. Use /pause for monitoring. |

The local commands below use only the Python standard library. They also work after shutdown.

```bash
python3 trend/desk.py report
python3 trend/desk.py why BTC
python3 trend/desk.py models
python3 trend/desk.py leaderboard
python3 trend/report.py --today --recent 10
```

The last command is the detailed Binance journal. Paper fills in `paper.sqlite` and stock positions in `nse/opportunities.sqlite` are authoritative. The two opportunity databases store scans, order books, signals, features, model scores, vetoes, reasons and hypothetical exits. The inherited column `net_usdt` is in the local quote currency, INR in the NSE database. Shadows can overlap and never spend the wallet. They enter at observed asks and sample bids and completed bars for stops, targets and excursions. Screening excludes unpriced or interrupted outcomes from training. A missing or invalid candle or insufficient best-bid quantity during monitoring also marks the shadow as a data gap. Model comparisons are overlapping subsets, so sums are unsuitable as wallet returns or proof that AI helped. The same reporting code powers Telegram and the local desk.

## Earlier MultiSignal experiment

These rules remain as shadow signals and manage legacy positions. The historical MultiSignal worker ranked by volume.

| Rule | Interval | Entry | Exit | Price stop |
| --- | --- | --- | --- | --- |
| Trend | 1 day | QuietBreakout above 20 prior closes and the 100-day average after volatility contracts | Below 10 prior closes | 10% |
| Swing | 4 hours | Recover the 20-bar average above a rising 100-bar average | Lose the 20-bar average or trend, or 72 hours | 5% |
| Momentum | 1 hour | Six-hour gain crosses 2% with a rising price structure and volume above 1.5× normal | Below the 20-bar average, negative momentum or 24 hours | 3% |
| Mean reversion | 15 minutes | Recover the lower two-standard-deviation band above the 100-bar average | Reach the mean, lose the trend or 4 hours | 2% |
| Breakout | 5 minutes | Up candle above the previous 24 highs and 100-bar average on at least twice normal volume | Below 10 prior closes or 2 hours | 1.5% |

### Combined strategy results

Each [Freqtrade run](multi_results.csv) started with 54.19 USDT and four slots. All ended on 30 November 2026. The dates overlap. The freeze blocked further entries after 9, 12 and 11 active India calendar days at baseline, respectively. Stress runs stopped entering even earlier. A smaller final loss in a stress run can result from the earlier freeze.

| Fresh start | Baseline trades | Baseline net | Stress trades | Stress net |
| --- | ---: | ---: | ---: | ---: |
| 1 Dec 2025 | 36 | −5.24% | 16 | −5.12% |
| 1 Sep 2026 | 48 | −5.50% | 16 | −5.18% |
| 1 Nov 2026 | 42 | −5.33% | 12 | −5.01% |

The [independent signal replay](signal_results.csv) tracks all rules for the full year, including overlapping entries that could never fit in the wallet. At baseline, 34,545 completed five-minute breakouts averaged −0.30% per stake. Only the daily rule had a positive mean, +0.58% across 212 completed signals, with a negative median. These results reflect a retrospectively selected watchlist. They cannot predict future profit.

The following research commands are optional. The [Binance archive](https://data.binance.vision/) download is about 114 MiB compressed, including warm-up. The downloader validates the five-minute grid, resamples in UTC and writes to the ignored `data/multi/` directory. A zero-volume bar cannot generate an entry.

```sh
cd trend
source .venv/bin/activate
python multi_history.py
python multi_study.py
python signal_study.py
```

The wallet study checks the symbol list, fees, stakes, entry timestamps, date coverage and daily cap. Both studies use next-open entries and candle lows for stops. Historical candles cannot reproduce live depth checks or order latency. Wallet drawdown uses realized results. The independent replay leaves unresolved trades open at the sample boundary. Use `python multi_study.py --reuse` only for matching archives.

## Earlier four-pair QuietBreakout study

The previous launcher considered BTC, ETH, SOL and DOGE against USDT after the daily UTC close (05:30 India time). An entry needed all three conditions.

- The close exceeds the preceding 20 daily closes and the 100-day simple average.
- Volatility of the previous 14 daily returns is below that of the previous 60.
- Volume is positive and the entry signal is at most five minutes old.

QuietBreakout exits below the preceding 10 closes or on a 10% price stop. The older studies pin their original cost assumptions for reproducibility. Running Freqtrade with only `config.json` uses the four-pair list. The launcher adds `multi.json` and sets the budget and Telegram controls.

### Evidence and limitations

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
