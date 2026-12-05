"""Multi-channel notification engine (Telegram, Discord, Log, Audio) for live BTCUSD algo."""

import logging
import os
import requests

try:
    import winsound
except ImportError:
    winsound = None


class Notifier:
    """Send live trading alerts for signals, TP hits, SL hits, and system events."""

    def __init__(self, cfg: dict, logger: logging.Logger):
        self.logger = logger
        self.tg_token = os.getenv("TELEGRAM_BOT_TOKEN") or cfg.get("telegram_bot_token", "")
        self.tg_chat_id = os.getenv("TELEGRAM_CHAT_ID") or cfg.get("telegram_chat_id", "")
        self.discord_url = os.getenv("DISCORD_WEBHOOK_URL") or cfg.get("discord_webhook_url", "")
        self.sound_alerts = bool(cfg.get("sound_alerts", True))

    def _beep(self, freq: int = 1200, dur_ms: int = 350, count: int = 1) -> None:
        if not self.sound_alerts or winsound is None:
            return
        for _ in range(count):
            try:
                winsound.Beep(freq, dur_ms)
            except Exception:
                break

    def send(self, title: str, body: str, beep_freq: int | None = None, beep_count: int = 1) -> None:
        """Broadcast message to log, optional sound, Telegram, and Discord."""
        full_msg = f"{title}\n{body}".strip()
        self.logger.info(f"\n{'='*72}\n{full_msg}\n{'='*72}")

        if beep_freq:
            self._beep(freq=beep_freq, count=beep_count)

        if self.tg_token and self.tg_chat_id:
            try:
                url = f"https://api.telegram.org/bot{self.tg_token}/sendMessage"
                resp = requests.post(
                    url,
                    json={"chat_id": self.tg_chat_id, "text": full_msg},
                    timeout=10,
                )
                if not resp.ok:
                    self.logger.warning(f"Telegram send failed ({resp.status_code}): {resp.text[:150]}")
            except Exception as exc:
                self.logger.warning(f"Telegram send error: {exc}")

        if self.discord_url:
            try:
                resp = requests.post(
                    self.discord_url,
                    json={"content": f"```text\n{full_msg}\n```"},
                    timeout=10,
                )
                if not resp.ok:
                    self.logger.warning(f"Discord send failed ({resp.status_code}): {resp.text[:150]}")
            except Exception as exc:
                self.logger.warning(f"Discord send error: {exc}")

    def notify_signal(self, symbol: str, sig: dict, plan: dict, mode: str, ticket: int | None = None) -> None:
        mode_tag = f"AUTO ORDER #{ticket}" if ticket else f"SIGNAL ({mode.upper()})"
        title = f"[NEW {symbol} {sig['side']} - {mode_tag}] @ {sig['time_utc']} UTC"
        body = (
            f"Triggers  : {sig['triggers']} | Wick: {sig['wick_pct']}%\n"
            f"Entry     : ${sig['entry_price']:,.2f}\n"
            f"Stop Loss : ${plan['sl']:,.2f} ({plan['sl_pts']:.0f} pts | Risk: ${plan['risk_dollars']:.2f})\n"
            f"Lots      : {plan['total_lots']} total (TP1: {plan['tp1_lots']} | TP2: {plan['tp2_lots']} | TP3: {plan['tp3_lots']})\n"
            f"TP1 (35%) : ${plan['tp1']:,.2f} -> Move SL to ${plan['shield_sl']:,.2f}\n"
            f"TP2 (35%) : ${plan['tp2']:,.2f} -> Lock SL at ${plan['trail_sl']:,.2f}\n"
            f"TP3 (30%) : ${plan['tp3']:,.2f} (12H max hold)"
        )
        self.send(title, body, beep_freq=1400, beep_count=2)

    def notify_tp_hit(self, symbol: str, pos: dict, stage_label: str, hit_price: float, closed_lots: float, banked_pnl: float, new_sl: float) -> None:
        title = f"[{symbol} {pos['side']} - {stage_label} HIT!]"
        body = (
            f"Entry     : ${pos['entry_price']:,.2f} -> Hit: ${hit_price:,.2f}\n"
            f"Closed    : {closed_lots} lots | Banked Profit: +${banked_pnl:,.2f}\n"
            f"Remaining : {pos['remaining_lots']:.4f} lots | New SL: ${new_sl:,.2f}"
        )
        self.send(title, body, beep_freq=1800, beep_count=1)

    def notify_exit(self, symbol: str, pos: dict, exit_reason: str, exit_price: float, pnl_dollars: float, r_mult: float, daily_losses: int) -> None:
        sign = "+" if pnl_dollars >= 0 else "-"
        title = f"[{symbol} {pos['side']} CLOSED - {exit_reason}]"
        body = (
            f"Entry     : ${pos['entry_price']:,.2f} -> Exit: ${exit_price:,.2f}\n"
            f"Net PnL   : {sign}${abs(pnl_dollars):,.2f} ({r_mult:+.2f}R)\n"
            f"Daily Loss Count: {daily_losses}"
        )
        freq = 1900 if pnl_dollars >= 0 else 700
        self.send(title, body, beep_freq=freq, beep_count=2)

    def notify_alert(self, title: str, message: str) -> None:
        self.send(f"[ALERT] {title}", message, beep_freq=900, beep_count=1)
