# Small-wallet strategy review, 20 December 2026

**This experiment has no demonstrated monthly edge.** The minimum planned net reward is now three times the planned loss. Neither market passed the latest wallet check. Returning zero by abstaining gives no estimate of how well its next trades will perform.

## Results per ₹5,000 starting wallet

Each cell shows realized profit or loss in INR and the number of filled trades. The development period informed the additional wallet check. The December replay used a model fixed at 00:00 UTC on 1 December. The same dates were used for earlier targets so this comparison is no longer a blind test. The packaged model was fitted **after** that evaluation using data through 19 December.

| Policy | June–November 2026 | 1–19 December 2026 |
| --- | ---: | ---: |
| Binance, all triggers ranked by volume | −305.57 (23) | −250.11 (36) |
| Binance, model scores only | −289.21 (13) | −234.77 (55) |
| Binance, model and per-rule check | −258.65 (32) | 0 (0) |
| Binance, full selector | 0 (0) | 0 (0) |
| NSE, all intraday triggers | −250.32 (40) | −251.82 (32) |
| NSE, model scores only | −117.68 (26) | 0 (0) |
| NSE, full selector | 0 (0) | 0 (0) |
| NSE, delivery cost and longer holds | −265.75 (4) | −399.95 (5) |

The first selector had no extra 14-day wallet check. It lost ₹293.28 on 34 crypto trades in development with the final latched freeze. The freeze stops future purchases. Existing positions can push losses beyond ₹250 or recover after the trigger. A replay with fewer entries and smaller losses at higher costs can simply have stopped buying sooner.

For context, in December BTC/USDT fell 21.03% and Nifty 50 fell 0.86%. In development BTC fell 19.04% and Nifty 50 rose 9.80%. These are gross [price benchmarks](benchmarks.csv). Cash earned zero. Historical models have no access to news, Telegram, real-time depth or actual latency. There is no historical evidence here that a news veto adds value.

### How sensitive was the outcome to the start date?

We also replayed 13 consecutive, non-overlapping two-week windows in development with fresh starting balances. The unfiltered crypto wallet finished positive three times and lost a median ₹133.04. Unfiltered same-day stocks finished positive once and lost a median ₹249.90. The crypto pullback rule made ₹175.26 in December but finished positive in only two of those 13 windows. The stock flush rule made ₹29.19 in December on just nine trades. Picking the December winners after seeing the results would exaggerate their prospects.

### Current paper eligibility

Both wallets are observing. The crypto package dated 20 December passed three individual rule groups (flush, range and support). Their joint 14-day verification closed 34 hypothetical trades across 14 entry days with 10 winners, **−₹254.53 net** and 5.57% realized drawdown. The wallet triggered the loss freeze in simulation. At the higher assumed cost the loss was ₹261.28. This simulation did not debit or freeze an actual paper account. No NSE rule qualified.

The old stop sizes remain. Raising the targets to 5.8% in crypto and 3.4% in stocks yields planned ratios of approximately 1:3.05 and 1:3.11 at baseline before additional depth costs. Each paper entry requires a qualifying net plan. The high-cost stress replay deliberately charges more against the same signals to measure sensitivity. Delivery is a cost comparison outside the intraday paper policy.

### How often did signals reach the target?

[Independent outcomes](outcomes.csv) include overlapping signals before selection. December saw 366 of 5,472 crypto signals (6.69%) and 6 of 899 NSE signals (0.67%) exit at or above their target. Earlier targets on the same dates produced 961 and 81 such outcomes. A profitable timed exit can fall short of the target. These counts do not estimate the win rate of funded positions. The models were retrained with the new exits. No archived AI forecasts were available for this replay.

## Method and limits

- The [Binance spot archive](https://data.binance.vision/) and public candles cover August 2025 through 19 December 2026. [Upstox historical candles](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/) cover regular weekday sessions for 16 cash equities and the Nifty 50. Data checks cover candle order, OHLC bounds, gap-free crypto intervals and matching benchmark timestamps. Exchange revisions, instrument changes and the retrospectively selected watchlists can bias results. No point-in-time listing or corporate-action reconstruction was attempted.
- [Sixteen rules](../strategies/lab/rules.py) produce 153,183 crypto and 22,417 same-day stock opportunities before portfolio limits over the complete history. These are correlated, often simultaneous hypothetical trades. Prior [research on intraday momentum and reversal](https://www.sciencedirect.com/science/article/abs/pii/S1062940822000833) motivates comparing both families. Its results cannot be assumed for this wallet.
- Enter at the open after a signal closes. Stops take precedence if the same bar hits both thresholds. Adverse opening gaps can worsen a stop. Stocks exit by 15:10 IST in the same-day test. Delivery charges are applied to the entire longer-hold comparison. Entries stop three days before crypto evaluation boundaries and six days before the end for delivery. This leaves time for outcomes to settle. The live worker uses quotes and can experience worse fills.
- The development evaluation refits every seven days from 1 June IST. Use up to 112 earlier days for LightGBM training, 35 subsequent days to check rule groups, then 14 days to test them together. Training and validation exclude outcomes not closed before the next boundary. The wallet check excludes signals without time to reach their full scheduled horizon. The holdout runs once without retraining. The paper worker initially rolls the same checks forward using only screened historical outcomes and newly settled 1:3 shadows with uninterrupted monitoring. The initial observations expire from the verification window and never train the weekly refit. The weekly live process and available data can differ from historical candles.
- A rule needs at least 12 model-screened observations on five or more IST dates and positive summed percentage returns after removing its best outcome. The joint wallet must close at least 12 trades across five or more entry dates, make money after baseline costs and avoid the freeze. These are heuristic thresholds. Trades are correlated and multiple testing makes apparent winners likely. Neither model score is a guarantee.
- Each replay reserves the stake until exit, checks available cash, blocks repeated symbols, enforces daily entry limits and applies the two loss controls. Drawdowns use closed trades only. The crypto allowance is [0.10% assumed spot fee](https://www.binance.com/en-IN/fee/trading) plus 0.05% slippage on each side. Stress adds 0.50% each side. Stock estimates include [standard brokerage and statutory charges](https://upstox.com/brokerage-charges/), slippage and a DP charge for delivery. Stress adds 0.10% each side. Fees are estimates. Historical fills omit tick rounding, crypto minimum order changes, market impact, taxes on profits and exchange downtime.
- Forward audit data compares raw local signals, model screens, eligibility checks, Gemini-favorable news, vetoes and post-veto signals. These are overlapping groups. Only the two separate paper ledgers count toward actual simulated returns.

## Reproduce locally

From the trend directory after environment setup, run the following commands. Downloads, raw candles, per-signal results and private credentials stay out of Git. The setup script itself requires no research download. Use authorized data access and set UPSTOX_TOKEN in the environment if required.

```bash
source .venv/bin/activate
export OMP_NUM_THREADS=1
python multi_history.py
python walk_data.py
python nse_history.py
python opportunities.py
python research.py walk
python research.py holdout
python stability.py
python research.py package
```

The last command rewrites the two versioned LightGBM JSON packages for the fixed historical cutoff. The running worker updates private copies in runtime instead. See [weekly wallet results](walk_wallets.csv), [December wallets](holdout_wallets.csv), [development signals](walk_signals.csv), [December signals](holdout_signals.csv), [two-week results](fortnights.csv) and [stability summary](stability.csv). In the signal files, verified_pass counts model and rule approvals before applying wallet limits.
