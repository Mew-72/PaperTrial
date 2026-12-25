"""Add private commands to the pinned Freqtrade Telegram poller."""

import asyncio
import logging
import sqlite3
from contextlib import suppress
from datetime import datetime, timedelta

from freqtrade.rpc.telegram import Telegram, authorized_only
from telegram.error import TelegramError
from telegram.ext import CommandHandler

from desk import COMMANDS, IST, STATE, ledger, render

log = logging.getLogger(__name__)


async def digest(root, now, send):
    # Mark delivered only after Telegram acknowledges. A failed send retries.
    if now.hour == 0 and now.minute < 5:
        return
    path = root / "last-report"
    report_day = now.date() - timedelta(days=1)
    if path.exists() and path.read_text() >= str(report_day):
        return
    # Installations created today have no prior day to summarize.
    if not path.exists() and not any(
        datetime.fromtimestamp(p.stat().st_mtime, IST).date() <= report_day
        for p in [root / "wallet.json", root / "nse/opportunities.sqlite"]
        if p.exists()
    ):
        path.write_text(str(report_day))
        return
    report = await asyncio.to_thread(render, "report", "", root, report_day, now)
    await send(report)
    path.write_text(str(report_day))


class DeskTelegram(Telegram):
    def _init_keyboard(self):
        super()._init_keyboard()
        self._keyboard.extend(
            [["/report", "/why", "/recent"], ["/models", "/nse", "/desk"]]
        )

    def _init_telegram_app(self):
        app = super()._init_telegram_app()
        app.add_handler(CommandHandler(list(COMMANDS), self._desk))
        app.add_handler(CommandHandler("resume", self._start))
        return app

    @authorized_only
    async def _desk(self, update, context):
        cmd = update.message.text.split()[0].split("@")[0].removeprefix("/").lower()
        arg = context.args[0] if context.args else ""
        text = await asyncio.to_thread(render, cmd, arg)
        await self._send_msg(text[:3900], parse_mode=None)

    async def _fresh_command(self, update):
        sent = update.effective_message.date
        if sent and abs((datetime.now(IST) - sent).total_seconds()) <= 120:
            return True
        await self._send_msg("Expired command. Send it again.", parse_mode=None)
        return False

    @authorized_only
    async def _pause(self, update, context):
        if not await self._fresh_command(update):
            return
        (STATE / "paused").touch()
        self._rpc._rpc_pause()
        await self._send_msg(
            "Both paper wallets paused for entries. Exits and observations continue. /resume to restart.",
            parse_mode=None,
        )

    @authorized_only
    async def _start(self, update, context):
        if not await self._fresh_command(update):
            return
        self._rpc._rpc_start()
        (STATE / "paused").unlink(missing_ok=True)
        await self._send_msg(
            "Paper entries resumed, subject to risk limits and eligibility.",
            parse_mode=None,
        )

    @authorized_only
    async def _stop(self, update, context):
        if not await self._fresh_command(update):
            return
        (STATE / "paused").touch()
        self._rpc._rpc_stop()
        await self._send_msg(
            "Freqtrade stopped, including crypto exits. Stock entries paused. Use /start to resume.",
            parse_mode=None,
        )

    async def _notify(self, text):
        await self._app.bot.send_message(
            chat_id=self._config["telegram"]["chat_id"],
            text=text[:3900],
            parse_mode=None,
            disable_web_page_preview=True,
        )

    async def _schedule(self):
        since = datetime.now(IST).timestamp()
        while True:
            await asyncio.sleep(20)
            if not self._app.running:
                continue
            now = datetime.now(IST)
            try:
                await digest(STATE, now, self._notify)
            except (TelegramError, OSError, ValueError, sqlite3.Error) as exc:
                log.warning("Daily digest unavailable (%s)", type(exc).__name__)
            try:
                if (STATE / "nse/opportunities.sqlite").exists():
                    events = []
                    for row in await asyncio.to_thread(ledger, STATE, "nse"):
                        label = f"NSE paper #{row['id']} {row['pair']} × {row['qty']}"
                        if since < row["opened"] <= now.timestamp():
                            events.append(
                                (
                                    row["opened"],
                                    f"{label} bought at INR {row['entry']:.2f} • {row['tag']}",
                                )
                            )
                        if row["closed"] and since < row["closed"] <= now.timestamp():
                            events.append(
                                (
                                    row["closed"],
                                    f"{label} closed • {row['reason']} • INR {row['net']:+.2f}",
                                )
                            )
                    if events:
                        await self._notify("\n".join(msg for _, msg in sorted(events)))
                    since = now.timestamp()
            except (TelegramError, OSError, ValueError, sqlite3.Error) as exc:
                log.warning("Paper notification unavailable (%s)", type(exc).__name__)

    async def _startup_telegram(self):
        notifier = asyncio.create_task(self._schedule())
        try:
            await super()._startup_telegram()
        finally:
            notifier.cancel()
            with suppress(asyncio.CancelledError):
                await notifier
