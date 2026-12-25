# PaperTrial

Start with [Adaptive paper trading](trend/README.md) for live Binance spot and Upstox cash equities, separate ₹5,000 paper wallets, background news checks and private Telegram reports. Read the [validation results](trend/research/README.md) before interpreting any paper profit. The December holdout generated zero qualifying trades. Use only simulated capital.

## Earlier Coinbase and standalone workers

The following commands use separate rules and databases. Do not run a second Telegram poller with the same token.

## Codespaces and Telegram

A 2-core Codespace is enough for testing. [Session limits](https://docs.github.com/en/codespaces/setting-your-user-preferences/setting-your-timeout-period-for-github-codespaces) prevent unattended 24/7 use. Re-run the worker after restart. Keep basket.db in your workspace. Deleting a codespace deletes its local database.

Create a bot via [BotFather](https://t.me/BotFather) with /newbot. Send /start to the new bot privately. In your Codespace, use the following commands. Skip the copy if .env already exists.

~~~bash
git pull --ff-only
python -m pip install -r requirements.txt
umask 077
cp -n .env.example .env
nano .env
python bot.py --chat
nano .env
python basket.py --check
python -u basket.py
~~~

First edit sets TG_TOKEN. Second edit sets TG_CHAT to your own numeric ID from --chat. Save in nano with Ctrl+O, Enter, Ctrl+X. Alternatively set both as repository-scoped [Codespaces secrets](https://github.com/settings/codespaces) and restart the Codespace. Existing environment values override .env. Never commit tokens. Use a dedicated bot with no webhook and only one polling process.

The menu registers automatically. /status shows equity and recent feed activity. /positions lists holdings. /recent lists events. /pause blocks entries and keeps exits running. /resume re-enables entries. /help lists commands. Pause persists in basket.db. Commands older than two minutes cannot change pause state. Alerts are best effort. Telegram works only while the worker runs.

## Earlier shared crypto portfolio

From your existing clone on Windows, run

~~~powershell
git pull
python -m pip install -r requirements.txt
python basket.py --check
python basket.py
~~~

No credentials needed. The check waits for live quotes and 21 consecutive completed one-minute candles per market without touching your account state. If Coinbase omits a minute, the log shows its UTC timestamp. Signals for that pair resume once the window is complete. Use one basket process. Stop with Ctrl+C. Resume from basket.db. To start a fresh trial rename that database while stopped. Settings FEE_BPS and TRIAL_DAYS work as below. Includes optional Telegram alerts and control. AI remains in BTC comparison mode.

BTC, ETH, SOL and DOGE against USD share 5000 points ($60 fixed equivalent). Each minute a close above the previous 20 closes can trigger a 1000-point fractional buy, one per pair. At most 4000 deployed. New entries stop at realized account value of 4750 or less. Signals expire in 30 seconds. Entries require a ticker at least 250 ms after detection, spread up to 0.1% and sufficient displayed ask size.

[Coinbase ticker](https://docs.cdp.coinbase.com/exchange/websocket-feed/channels) sends trade-driven updates that can be batched. Each fresh update checks the bid for a 1% stop, 2% target or 60-minute timeout. A triggered exit waits for sufficient bid size. Quotes older than three seconds are ignored. No guaranteed fill price. Outages, sparse trades and batching can miss crossings. Keep your clock synchronized. Stop and target are gross price moves. Equity estimates deduct both fees. No minimum order, lot rounding, FX, tax or market impact simulation.

On the Ubuntu VM follow the setup below, skip enabling paper if you only want the basket, then run from your clone

~~~bash
sudo install -m 644 basket.py control.py bot.py upstox.py requirements.txt /opt/paper/
sudo -u paper /opt/paper/.venv/bin/python -m pip install -r /opt/paper/requirements.txt
sudo install -m 644 basket.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now basket
sudo journalctl -u basket -f
~~~

## Original BTC comparison and Upstox modes

Two independent simulators. No order endpoints. Python 3.11+ and Git. No keys needed for the BTC baseline.

## Start now on Windows

~~~powershell
git clone https://github.com/Mew-72/PaperTrial.git
cd PaperTrial
Copy-Item .env.example .env
python -m unittest
python -X utf8 bot.py
~~~

Keep the terminal open and computer awake. Ctrl+C stops it. Restart with the same command to resume. Use --once for one cycle (updates the database). Run only one process per database. Edit only .env, one unquoted value per line. Restart after changes. Existing process environment wins.

TRIAL_DAYS=7 counts calendar days from each first valid quote, including downtime. At expiry each worker waits for tradable quotes to close positions and exits. TRIAL_DAYS=0 runs indefinitely. To start fresh, stop the worker and rename its .db file. BTC uses paper.db. NSE uses a file per instrument. No automatic catch-up during outages.

## Add NSE when ready

Set UPSTOX_TOKEN to a [read-only analytics token](https://upstox.com/developer/api-documentation/analytics-token/) and replace the example UPSTOX_INSTRUMENT with your chosen NSE equity instrument key. Start in a second terminal.

~~~powershell
python -X utf8 bot.py --upstox
~~~

Weekdays 09:15 to 15:30 IST, [normal session only](https://upstox.com/developer/api-documentation/get-market-status/). Uses [depth](https://upstox.com/developer/api-documentation/get-full-market-quote/) and [intraday candles](https://upstox.com/developer/api-documentation/v3/get-intra-day-candle-data/). Signals need 31 consecutive closed minutes from 09:46. Positions can carry overnight. A 401 or 403 requires checking token permissions. NSE is rules only with console logs. Live validation pending.

## Optional BTC integrations

Use a virtual environment. Install only the SDKs you need with python -m pip install openai google-genai. Set OPENAI_API_KEY and OPENAI_MODEL to a Responses-compatible model you can access. GEMINI_API_KEY enables the inherited experimental Gemini Decision 2 integration. SDK and account support unverified. Breakouts can send closes to enabled providers up to 12 rounds per UTC day and incur costs. Unavailable votes are logged. Leave blank for baseline.

For Telegram set TG_TOKEN, message your bot privately, run python bot.py --chat before starting the worker and set TG_CHAT to your numeric ID. Use /status /recent /rejected /pause /resume. Pause blocks new entries only. The worker ignores pause and resume requests older than two minutes. A triggered exit waits for enough bid depth even if the price recovers.

## Google Cloud VM for unattended runs

Use an always-on Ubuntu 24.04 VM with persistent disk and outbound HTTPS. VM costs may apply. SSH in, clone as above using GitHub authentication, then from inside the clone run once on a fresh VM.

~~~bash
sudo apt-get update
sudo apt-get install -y python3-venv
sudo useradd --system --home-dir /opt/paper --create-home paper
sudo install -m 644 bot.py upstox.py /opt/paper/
sudo install -m 600 -o paper .env.example /opt/paper/.env
sudo -u paper python3 -m venv /opt/paper/.venv
sudo -u paper nano /opt/paper/.env
sudo install -m 644 paper.service upstox.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now paper
sudo journalctl -u paper -f
~~~

Ctrl+C leaves the service running. For AI install SDKs with sudo -u paper /opt/paper/.venv/bin/python -m pip install openai google-genai. Edit /opt/paper/.env and run sudo systemctl restart paper after changes. When configured, run sudo systemctl enable --now upstox and inspect sudo journalctl -u upstox -f. Services start at boot and retry crashes. Disable completed trials with sudo systemctl disable --now paper or substitute upstox. For updates pull in the clone, repeat the Python file install and restart active services. Keep databases and secrets private.

## Reading results

Each strategy starts with 5000 simulated points. BTC assumes $60 equivalent, NSE uses INR and whole shares. Hold uses full capital, momentum and reversion use up to 1000 points each. A higher share price can prevent fills. Fee assumptions per side are 60 and 15 basis points respectively. No full tax, impact or execution model. Rejected trades are hypothetical and may overlap. A week tests operation and cannot establish profitability.
