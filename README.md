# PaperTrial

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

For Telegram set TG_TOKEN, message your bot privately, run python bot.py --chat before starting the worker and set TG_CHAT to your numeric ID. Use /status /recent /rejected /pause /resume. Pause blocks new entries only.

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
