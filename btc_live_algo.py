"""
Production-Ready Live MT5 BTCUSD Algo & Multi-Event Notification Engine
Supports:
  - --mode signal : Tracks signals + live TP1/TP2/TP3/SL/Soft-Shield/Time exits & notifies all events
  - --mode auto   : Live MT5 order execution + partial closes + SL trailing + circuit breaker + notifications
  - --once        : Single closed-bar + open-position check and exit
  - --loop        : Continuous 15s polling monitor for VPS deployment
  - --all-days    : Trade Mon-Sat (default is Saturday-only; Sunday is always blocked)
"""

import argparse
import csv
from datetime import datetime, timezone
import json
import logging
import math
import os
from pathlib import Path
import time
import MetaTrader5 as mt5
import numpy as np
import pandas as pd

from gann_core import (
    compute_gann_swing_trend,
    eleven_percent_distances,
    planetary_price_magnets,
    square_of_9_nearest_distances,
)
from notifier import Notifier

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "btc_algo_state.json"
SIGNALS_CSV = BASE_DIR / "live_btc_signals.csv"
TRADES_CSV = BASE_DIR / "live_btc_closed_trades.csv"
LOG_FILE = BASE_DIR / "live_btc_algo.log"

DEFAULT_CONFIG = {
    "symbol": "BTCUSD",
    "mode": "signal",
    "saturday_only": True,
    "session_start_utc": 7,
    "session_end_utc": 20,
    "server_utc_offset": "auto",
    "risk_dollars": 50.0,
    "sl_pts": 400.0,
    "tp1_pts": 600.0,
    "tp2_pts": 1200.0,
    "tp3_pts": 2800.0,
    "shield_pts": 25.0,
    "trail_lock_pts": 100.0,
    "max_hold_hours": 12.0,
    "max_spread_pts": 100.0,
    "max_daily_losses": 2,
    "cooldown_minutes": 60,
    "level_tolerance_pts": 55.0,
    "wick_min_pct": 0.25,
    "magic_number": 20261205,
    "poll_interval_sec": 15,
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "discord_webhook_url": "",
    "sound_alerts": True,
}


def load_config(config_path: str | None = None) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    candidates = []
    if config_path:
        candidates.append(Path(config_path))
    else:
        candidates.extend([BASE_DIR / "config.local.json", BASE_DIR / "config.json"])
    for p in candidates:
        if p.exists():
            with open(p, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
            cfg.update(user_cfg)
            break
    return cfg


def save_config(cfg: dict, target_path: Path | None = None) -> Path:
    out_path = target_path or (BASE_DIR / "config.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    return out_path


def run_cli_setup(cfg: dict, logger: logging.Logger) -> dict:
    """Interactive CLI wizard to save notification credentials and trading settings to config.json."""
    print("\n" + "=" * 72)
    print("  BTC LIVE ALGO — CLI NOTIFICATION & TRADING SETUP")
    print("=" * 72)
    print("Press ENTER to keep the current/default value shown in [brackets].\n")

    sym = input(f"MT5 Symbol [{cfg['symbol']}]: ").strip()
    if sym:
        cfg["symbol"] = sym

    risk_in = input(f"Fixed Risk per Trade USD [{cfg['risk_dollars']}]: ").strip()
    if risk_in:
        cfg["risk_dollars"] = float(risk_in)

    mode_in = input(f"Mode (signal / auto) [{cfg['mode']}]: ").strip().lower()
    if mode_in in ("signal", "auto"):
        cfg["mode"] = mode_in

    sat_default = "y" if cfg["saturday_only"] else "n"
    sat_in = input(f"Saturday Only? (y = Sat only, n = Mon-Sat) [{sat_default}]: ").strip().lower()
    if sat_in in ("y", "yes"):
        cfg["saturday_only"] = True
    elif sat_in in ("n", "no"):
        cfg["saturday_only"] = False

    tg_tok = input(f"Telegram Bot Token [{'SET' if cfg.get('telegram_bot_token') else 'empty'}]: ").strip()
    if tg_tok:
        cfg["telegram_bot_token"] = tg_tok

    tg_chat = input(f"Telegram Chat ID [{cfg.get('telegram_chat_id') or 'empty'}]: ").strip()
    if tg_chat:
        cfg["telegram_chat_id"] = tg_chat

    disc = input(f"Discord Webhook URL [{'SET' if cfg.get('discord_webhook_url') else 'empty'}]: ").strip()
    if disc:
        cfg["discord_webhook_url"] = disc

    saved_path = save_config(cfg)
    print(f"\nSaved configuration to: {saved_path}")

    test_in = input("Send a test notification right now? (y/n) [y]: ").strip().lower()
    if test_in in ("", "y", "yes"):
        notifier = Notifier(cfg, logger)
        notifier.notify_alert("Test Notification Connected", f"Symbol={cfg['symbol']} | Mode={cfg['mode'].upper()} | Risk=${cfg['risk_dollars']:.2f}")
    return cfg


def setup_logger() -> logging.Logger:
    logger = logging.getLogger("btc_live_algo")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


def round_lots_to_step(raw_lots: float, step: float = 0.01, vmin: float = 0.01, vmax: float = 100.0) -> float:
    """Round raw lot size down to broker volume_step and clamp to [vmin, vmax]."""
    if step <= 0:
        step = 0.01
    steps = math.floor((raw_lots + 1e-12) / step)
    rounded = round(steps * step, 8)
    return max(vmin, min(vmax, rounded))


def compute_dollars_per_point(tick_value: float, tick_size: float, contract_size: float) -> float:
    """Return USD PnL per 1.0 price point move per 1.0 lot."""
    if tick_value > 0 and tick_size > 0:
        return float(tick_value) / float(tick_size)
    return max(float(contract_size), 1e-9)


def compute_trade_plan(
    side: str,
    entry_price: float,
    cfg: dict,
    dollars_per_point: float = 1.0,
    vol_step: float = 0.01,
    vol_min: float = 0.01,
    vol_max: float = 100.0,
) -> dict:
    """Compute exact SL, TP1/TP2/TP3, Soft Shield, Trail Lock, and broker-rounded lot splits."""
    risk_dollars = float(cfg["risk_dollars"])
    sl_pts = float(cfg["sl_pts"])
    tp1_pts = float(cfg["tp1_pts"])
    tp2_pts = float(cfg["tp2_pts"])
    tp3_pts = float(cfg["tp3_pts"])
    shield_pts = float(cfg["shield_pts"])
    trail_pts = float(cfg["trail_lock_pts"])

    raw_lots = risk_dollars / (sl_pts * max(dollars_per_point, 1e-9))
    total_lots = round_lots_to_step(raw_lots, step=vol_step, vmin=vol_min, vmax=vol_max)
    tp1_lots = round_lots_to_step(total_lots * 0.35, step=vol_step, vmin=vol_min, vmax=total_lots)
    tp2_lots = round_lots_to_step(total_lots * 0.35, step=vol_step, vmin=vol_min, vmax=total_lots)
    tp3_lots = round(max(0.0, total_lots - tp1_lots - tp2_lots), 8)

    if side == "BUY":
        sl = entry_price - sl_pts
        tp1 = entry_price + tp1_pts
        tp2 = entry_price + tp2_pts
        tp3 = entry_price + tp3_pts
        shield_sl = entry_price - shield_pts
        trail_sl = entry_price + trail_pts
    else:
        sl = entry_price + sl_pts
        tp1 = entry_price - tp1_pts
        tp2 = entry_price - tp2_pts
        tp3 = entry_price - tp3_pts
        shield_sl = entry_price + shield_pts
        trail_sl = entry_price - trail_pts

    return {
        "risk_dollars": risk_dollars,
        "sl_pts": sl_pts,
        "dollars_per_point": dollars_per_point,
        "total_lots": total_lots,
        "tp1_lots": tp1_lots,
        "tp2_lots": tp2_lots,
        "tp3_lots": tp3_lots,
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "tp3": round(tp3, 2),
        "shield_sl": round(shield_sl, 2),
        "trail_sl": round(trail_sl, 2),
    }


def evaluate_btc_signal(
    closed_bar: dict,
    h1_ema50: float,
    h1_swing: int,
    d1_high_10: float,
    d1_low_10: float,
    cfg: dict,
) -> dict | None:
    """Evaluate a strictly closed M15 candle against Gann Sq9 + 11% + Astro rules."""
    dt = pd.Timestamp(closed_bar["DateTime"]).to_pydatetime()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)

    dow = dt.weekday()  # Mon=0 .. Sat=5, Sun=6
    if cfg.get("saturday_only", True) and dow != 5:
        return None
    if not cfg.get("saturday_only", True) and dow == 6:
        return None
    if dt.hour < int(cfg["session_start_utc"]) or dt.hour > int(cfg["session_end_utc"]):
        return None

    o = float(closed_bar["Open"])
    h = float(closed_bar["High"])
    l = float(closed_bar["Low"])
    c = float(closed_bar["Close"])
    rng = max(h - l, 1e-6)
    lower_wick_pct = (min(o, c) - l) / rng
    upper_wick_pct = (h - max(o, c)) / rng

    is_bull_trend = c > h1_ema50 and h1_swing == 1
    is_bear_trend = c < h1_ema50 and h1_swing == -1
    if not is_bull_trend and not is_bear_trend:
        return None

    tol_pts = float(cfg["level_tolerance_pts"])
    wick_min = float(cfg["wick_min_pct"])

    sq9_l = float(square_of_9_nearest_distances(np.array([l]), step_deg=90.0)[0])
    sq9_h = float(square_of_9_nearest_distances(np.array([h]), step_deg=90.0)[0])

    p11_lh, p11_ll = eleven_percent_distances(np.array([l]), np.array([d1_high_10]), np.array([d1_low_10]))
    p11_hh, p11_hl = eleven_percent_distances(np.array([h]), np.array([d1_high_10]), np.array([d1_low_10]))
    p11_buy = float(min(p11_lh[0], p11_ll[0]))
    p11_sell = float(min(p11_hh[0], p11_hl[0]))

    magnets = planetary_price_magnets(dt, c)
    astro_l = min(abs(l - magnets[k]) for k in ("Sun", "Moon", "Mars"))
    astro_h = min(abs(h - magnets[k]) for k in ("Sun", "Moon", "Mars"))

    if is_bull_trend and c > o and lower_wick_pct >= wick_min:
        triggers = []
        if sq9_l <= tol_pts:
            triggers.append(f"Sq9_90({sq9_l:.1f})")
        if p11_buy <= tol_pts:
            triggers.append(f"11Pct({p11_buy:.1f})")
        if astro_l <= tol_pts:
            triggers.append(f"Astro({astro_l:.1f})")
        if triggers:
            return {
                "time_utc": dt.strftime("%Y-%m-%d %H:%M:%S"),
                "side": "BUY",
                "entry_price": c,
                "wick_pct": round(lower_wick_pct * 100.0, 1),
                "triggers": "+".join(triggers),
                "h1_ema50": round(h1_ema50, 2),
                "h1_swing": h1_swing,
            }

    if is_bear_trend and c < o and upper_wick_pct >= wick_min:
        triggers = []
        if sq9_h <= tol_pts:
            triggers.append(f"Sq9_90({sq9_h:.1f})")
        if p11_sell <= tol_pts:
            triggers.append(f"11Pct({p11_sell:.1f})")
        if astro_h <= tol_pts:
            triggers.append(f"Astro({astro_h:.1f})")
        if triggers:
            return {
                "time_utc": dt.strftime("%Y-%m-%d %H:%M:%S"),
                "side": "SELL",
                "entry_price": c,
                "wick_pct": round(upper_wick_pct * 100.0, 1),
                "triggers": "+".join(triggers),
                "h1_ema50": round(h1_ema50, 2),
                "h1_swing": h1_swing,
            }
    return None


def evaluate_position_step(pos: dict, exit_px: float, now_utc: datetime, cfg: dict) -> list[dict]:
    """Pure state-machine transition for an open position (TP1, TP2, TP3, SL, Time Exit).
    Returns a list of event dicts so both signal-mode and auto-mode stay 100% consistent.
    """
    events = []
    side = pos["side"]
    dpp = float(pos.get("dollars_per_point", 1.0))

    # 1. Check Stop Loss / Soft Shield / Trail Stop first (pessimistic priority)
    sl_hit = (exit_px <= pos["curr_sl"]) if side == "BUY" else (exit_px >= pos["curr_sl"])
    if sl_hit:
        leg_pnl = (
            ((pos["curr_sl"] - pos["entry_price"]) if side == "BUY" else (pos["entry_price"] - pos["curr_sl"]))
            * pos["remaining_lots"]
            * dpp
        )
        total_pnl = round(pos["banked_pnl"] + leg_pnl, 2)
        reason = (
            "Full Stop Loss (-1.0R)" if pos["stage"] == 0
            else ("Soft Shield Stop (TP1 Banked)" if pos["stage"] == 1 else "Trailing Lock Stop (TP1+TP2)")
        )
        events.append({
            "type": "CLOSE",
            "reason": reason,
            "price": pos["curr_sl"],
            "close_lots": pos["remaining_lots"],
            "total_pnl": total_pnl,
            "r_mult": round(total_pnl / max(pos["risk_dollars"], 1e-9), 2),
        })
        return events

    # 2. Check TP1
    if pos["stage"] == 0:
        tp1_hit = (exit_px >= pos["tp1"]) if side == "BUY" else (exit_px <= pos["tp1"])
        if tp1_hit:
            c_lots = min(pos["tp1_lots"], pos["remaining_lots"])
            leg_pnl = ((pos["tp1"] - pos["entry_price"]) if side == "BUY" else (pos["entry_price"] - pos["tp1"])) * c_lots * dpp
            pos["banked_pnl"] = round(pos["banked_pnl"] + leg_pnl, 2)
            pos["remaining_lots"] = round(max(0.0, pos["remaining_lots"] - c_lots), 8)
            pos["curr_sl"] = pos["shield_sl"]
            pos["stage"] = 1
            events.append({
                "type": "TP1",
                "label": "TP1 (+600 pts)",
                "price": pos["tp1"],
                "close_lots": c_lots,
                "banked_pnl": pos["banked_pnl"],
                "new_sl": pos["curr_sl"],
            })

    # 3. Check TP2
    if pos["stage"] == 1 and pos["remaining_lots"] > 0:
        tp2_hit = (exit_px >= pos["tp2"]) if side == "BUY" else (exit_px <= pos["tp2"])
        if tp2_hit:
            c_lots = min(pos["tp2_lots"], pos["remaining_lots"])
            leg_pnl = ((pos["tp2"] - pos["entry_price"]) if side == "BUY" else (pos["entry_price"] - pos["tp2"])) * c_lots * dpp
            pos["banked_pnl"] = round(pos["banked_pnl"] + leg_pnl, 2)
            pos["remaining_lots"] = round(max(0.0, pos["remaining_lots"] - c_lots), 8)
            pos["curr_sl"] = pos["trail_sl"]
            pos["stage"] = 2
            events.append({
                "type": "TP2",
                "label": "TP2 (+1,200 pts)",
                "price": pos["tp2"],
                "close_lots": c_lots,
                "banked_pnl": pos["banked_pnl"],
                "new_sl": pos["curr_sl"],
            })

    # 4. Check TP3 Full Runner
    if pos["stage"] == 2 and pos["remaining_lots"] > 0:
        tp3_hit = (exit_px >= pos["tp3"]) if side == "BUY" else (exit_px <= pos["tp3"])
        if tp3_hit:
            leg_pnl = ((pos["tp3"] - pos["entry_price"]) if side == "BUY" else (pos["entry_price"] - pos["tp3"])) * pos["remaining_lots"] * dpp
            total_pnl = round(pos["banked_pnl"] + leg_pnl, 2)
            events.append({
                "type": "CLOSE",
                "reason": "TP3 Full Runner Hit (+2,800 pts)",
                "price": pos["tp3"],
                "close_lots": pos["remaining_lots"],
                "total_pnl": total_pnl,
                "r_mult": round(total_pnl / max(pos["risk_dollars"], 1e-9), 2),
            })
            return events

    # 5. Check 12-Hour Time Horizon Exit
    opened_dt = pd.Timestamp(pos["opened_at_utc"]).to_pydatetime()
    if opened_dt.tzinfo is None:
        opened_dt = opened_dt.replace(tzinfo=timezone.utc)
    if (now_utc - opened_dt).total_seconds() >= float(cfg["max_hold_hours"]) * 3600.0:
        leg_pnl = ((exit_px - pos["entry_price"]) if side == "BUY" else (pos["entry_price"] - exit_px)) * pos["remaining_lots"] * dpp
        total_pnl = round(pos["banked_pnl"] + leg_pnl, 2)
        events.append({
            "type": "CLOSE",
            "reason": f"Time Horizon Exit ({cfg['max_hold_hours']:.0f}H)",
            "price": exit_px,
            "close_lots": pos["remaining_lots"],
            "total_pnl": total_pnl,
            "r_mult": round(total_pnl / max(pos["risk_dollars"], 1e-9), 2),
        })
    return events


def get_filling_mode(sym_info) -> int:
    if sym_info.filling_mode & 1:
        return mt5.ORDER_FILLING_FOK
    if sym_info.filling_mode & 2:
        return mt5.ORDER_FILLING_IOC
    return mt5.ORDER_FILLING_RETURN


def send_mt5_open_order(symbol: str, side: str, lots: float, sl: float, magic: int, sym_info, logger: logging.Logger) -> tuple[int | None, float | None]:
    tick = mt5.symbol_info_tick(symbol)
    if tick is None or float(tick.bid) <= 0 or float(tick.ask) <= 0:
        logger.error(f"Cannot open {symbol}: invalid tick {tick}")
        return None, None
    order_type = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
    price = tick.ask if side == "BUY" else tick.bid
    vol = round_lots_to_step(lots, sym_info.volume_step, sym_info.volume_min, sym_info.volume_max)
    dev_pts = max(50, int(round(25.0 / max(float(sym_info.point), 1e-6))))
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": float(vol),
        "type": order_type,
        "price": float(price),
        "sl": float(round(sl, sym_info.digits)),
        "deviation": dev_pts,
        "magic": int(magic),
        "comment": "BTC_Gann_Live",
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": get_filling_mode(sym_info),
    }
    res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        logger.error(f"MT5 order_send OPEN failed: {res}")
        return None, None

    # Resolve true position ticket (works on both Hedging and Netting accounts)
    pos_ticket = int(res.order)
    if getattr(res, "deal", 0):
        deals = mt5.history_deals_get(ticket=int(res.deal))
        if deals and getattr(deals[0], "position_id", 0):
            pos_ticket = int(deals[0].position_id)
    else:
        open_pos = mt5.positions_get(symbol=symbol)
        if open_pos:
            matching = [p for p in open_pos if int(p.magic) == int(magic)]
            if matching:
                pos_ticket = int(matching[-1].ticket)
    return pos_ticket, float(res.price)


def send_mt5_close_partial(symbol: str, ticket: int, side: str, close_lots: float, magic: int, sym_info, logger: logging.Logger) -> bool:
    if close_lots < float(sym_info.volume_min):
        return True
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        return False
    vol = round_lots_to_step(close_lots, sym_info.volume_step, sym_info.volume_min, sym_info.volume_max)
    close_type = mt5.ORDER_TYPE_SELL if side == "BUY" else mt5.ORDER_TYPE_BUY
    price = tick.bid if side == "BUY" else tick.ask
    dev_pts = max(50, int(round(25.0 / max(float(sym_info.point), 1e-6))))
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": float(vol),
        "type": close_type,
        "position": int(ticket),
        "price": float(price),
        "deviation": dev_pts,
        "magic": int(magic),
        "comment": "BTC_Gann_Partial",
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": get_filling_mode(sym_info),
    }
    res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        logger.error(f"MT5 partial/close failed for #{ticket}: {res}")
        return False
    return True


def try_modify_mt5_sl(symbol: str, ticket: int, new_sl: float, curr_price: float, sym_info, logger: logging.Logger) -> bool:
    min_stop_dist = float(sym_info.trade_stops_level) * float(sym_info.point)
    if abs(curr_price - new_sl) < min_stop_dist:
        logger.info(f"Skipping broker SL modify on #{ticket}: |{curr_price:.2f} - {new_sl:.2f}| < stops_level ({min_stop_dist:.2f}); software guard active.")
        return False
    req = {
        "action": mt5.TRADE_ACTION_SLTP,
        "symbol": symbol,
        "position": int(ticket),
        "sl": float(round(new_sl, sym_info.digits)),
    }
    res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        logger.warning(f"MT5 SL modify warning on #{ticket}: {res}")
        return False
    return True


def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                st = json.load(f)
            st.setdefault("open_positions", [])
            st.setdefault("daily_date", None)
            st.setdefault("daily_losses", 0)
            st.setdefault("circuit_notified", False)
            return st
        except Exception:
            pass
    return {
        "last_checked_bar": None,
        "last_signal_bar": None,
        "daily_date": None,
        "daily_losses": 0,
        "circuit_notified": False,
        "open_positions": [],
    }


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def append_csv(path: Path, record: dict) -> None:
    exists = path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(record.keys()))
        if not exists:
            writer.writeheader()
        writer.writerow(record)


def ensure_mt5_connected(logger: logging.Logger) -> bool:
    ti = mt5.terminal_info()
    if ti is not None and ti.connected:
        return True
    login = os.getenv("MT5_LOGIN")
    password = os.getenv("MT5_PASSWORD")
    server = os.getenv("MT5_SERVER")
    ok = mt5.initialize(login=int(login), password=password, server=server) if (login and password and server) else mt5.initialize()
    if not ok:
        logger.error(f"MT5 initialize failed: {mt5.last_error()}")
        return False
    ti = mt5.terminal_info()
    if ti is None or not ti.connected:
        logger.error("MT5 terminal initialized but not connected to broker server.")
        return False
    return True


def fetch_market_snapshot(symbol: str, cfg: dict):
    if not mt5.symbol_select(symbol, True):
        raise RuntimeError(f"Cannot select symbol {symbol} in MT5")
    sym_info = mt5.symbol_info(symbol)
    tick = mt5.symbol_info_tick(symbol)
    m15_all = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_M15, 0, 25)
    h1_rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_H1, 1, 120)
    d1_rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_D1, 1, 15)

    if sym_info is None or tick is None or m15_all is None or h1_rates is None or d1_rates is None:
        raise RuntimeError(f"Failed fetching MT5 rates for {symbol}: {mt5.last_error()}")
    if len(m15_all) < 5 or len(h1_rates) < 60 or len(d1_rates) < 11:
        raise RuntimeError(f"Insufficient MT5 history bars for {symbol}")

    m15_df = pd.DataFrame(m15_all).sort_values("time").drop_duplicates("time").reset_index(drop=True)
    h1_df = pd.DataFrame(h1_rates).sort_values("time").drop_duplicates("time").reset_index(drop=True)
    d1_df = pd.DataFrame(d1_rates).sort_values("time").drop_duplicates("time").reset_index(drop=True)

    utc_now = datetime.now(timezone.utc)
    forming_ts = float(m15_df["time"].iloc[-1])
    if cfg.get("server_utc_offset", "auto") == "auto":
        offset_hrs = round((forming_ts - utc_now.timestamp()) / 3600.0)
    else:
        offset_hrs = int(cfg["server_utc_offset"])
    offset_sec = offset_hrs * 3600

    m15_closed = m15_df.iloc[:-1].copy()
    m15_closed["DateTime"] = pd.to_datetime(m15_closed["time"] - offset_sec, unit="s", utc=True)
    m15_closed = m15_closed.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close"})

    h1_df["DateTime"] = pd.to_datetime(h1_df["time"] - offset_sec, unit="s", utc=True)
    h1_df = h1_df.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close"})
    h1_df["EMA50"] = h1_df["Close"].ewm(span=50, adjust=False).mean()
    h1_df["Swing"] = compute_gann_swing_trend(h1_df, swing_bars=3)

    forming_close = float(m15_df["close"].iloc[-1])
    tick_stale = float(tick.time) < (forming_ts - 900.0)
    feed_stale = abs((forming_ts - offset_sec) - utc_now.timestamp()) > 1800.0

    return {
        "utc_now": utc_now,
        "closed_bar": m15_closed.iloc[-1].to_dict(),
        "forming_close": forming_close,
        "tick_stale": tick_stale,
        "feed_stale": feed_stale,
        "server_offset_hrs": offset_hrs,
        "h1_ema50": float(h1_df["EMA50"].iloc[-1]),
        "h1_swing": int(h1_df["Swing"].iloc[-1]),
        "d1_high_10": float(d1_df.tail(10)["high"].max()),
        "d1_low_10": float(d1_df.tail(10)["low"].min()),
        "tick": tick,
        "sym_info": sym_info,
    }


def manage_open_positions(snap: dict, state: dict, cfg: dict, notifier: Notifier, logger: logging.Logger) -> None:
    symbol = cfg["symbol"]
    mode = cfg["mode"]
    sym_info = snap["sym_info"]
    tick = snap["tick"]
    now_utc = snap["utc_now"]
    remaining_positions = []

    for pos in state["open_positions"]:
        # In auto mode, check if broker already closed the ticket (e.g. SL hit)
        if mode == "auto" and pos.get("ticket"):
            live_pos = mt5.positions_get(ticket=int(pos["ticket"]))
            if not live_pos:
                deals = mt5.history_deals_get(position=int(pos["ticket"]))
                realized = sum(float(d.profit) for d in deals) if deals else 0.0
                close_px = float(deals[-1].price) if deals else pos["curr_sl"]
                r_mult = round(realized / max(pos["risk_dollars"], 1e-9), 2)
                if realized < 0:
                    state["daily_losses"] += 1
                notifier.notify_exit(symbol, pos, "Broker SL / Position Closed", close_px, realized, r_mult, state["daily_losses"])
                append_csv(TRADES_CSV, {"closed_utc": now_utc.strftime("%Y-%m-%d %H:%M:%S"), **pos, "exit_price": close_px, "reason": "Broker Closed", "pnl": realized, "r_mult": r_mult})
                continue

        exit_px = (
            snap["forming_close"] if snap["tick_stale"]
            else (float(tick.bid) if pos["side"] == "BUY" else float(tick.ask))
        )
        events = evaluate_position_step(pos, exit_px, now_utc, cfg)
        closed_now = False
        for ev in events:
            if ev["type"] in ("TP1", "TP2"):
                if mode == "auto" and pos.get("ticket"):
                    send_mt5_close_partial(symbol, pos["ticket"], pos["side"], ev["close_lots"], cfg["magic_number"], sym_info, logger)
                    try_modify_mt5_sl(symbol, pos["ticket"], ev["new_sl"], exit_px, sym_info, logger)
                notifier.notify_tp_hit(symbol, pos, ev["label"], ev["price"], ev["close_lots"], ev["banked_pnl"], ev["new_sl"])
            elif ev["type"] == "CLOSE":
                if mode == "auto" and pos.get("ticket"):
                    send_mt5_close_partial(symbol, pos["ticket"], pos["side"], ev["close_lots"], cfg["magic_number"], sym_info, logger)
                if ev["total_pnl"] < 0:
                    state["daily_losses"] += 1
                notifier.notify_exit(symbol, pos, ev["reason"], ev["price"], ev["total_pnl"], ev["r_mult"], state["daily_losses"])
                append_csv(TRADES_CSV, {"closed_utc": now_utc.strftime("%Y-%m-%d %H:%M:%S"), **pos, "exit_price": ev["price"], "reason": ev["reason"], "pnl": ev["total_pnl"], "r_mult": ev["r_mult"]})
                closed_now = True
                break
        if not closed_now:
            remaining_positions.append(pos)

    state["open_positions"] = remaining_positions


def run_cycle(cfg: dict, notifier: Notifier, logger: logging.Logger, force_log: bool = False) -> None:
    if not ensure_mt5_connected(logger):
        return
    symbol = cfg["symbol"]
    snap = fetch_market_snapshot(symbol, cfg)
    state = load_state()

    utc_date_str = snap["utc_now"].strftime("%Y-%m-%d")
    if state.get("daily_date") != utc_date_str:
        state["daily_date"] = utc_date_str
        state["daily_losses"] = 0
        state["circuit_notified"] = False

    # 1. Always manage open positions every poll cycle (for instant SL/TP notifications)
    manage_open_positions(snap, state, cfg, notifier, logger)

    # 2. Evaluate newly closed M15 candle
    bar = snap["closed_bar"]
    bar_ts = pd.Timestamp(bar["DateTime"]).strftime("%Y-%m-%d %H:%M:%S")
    is_new_bar = state.get("last_checked_bar") != bar_ts
    if not is_new_bar and not force_log:
        save_state(state)
        return

    if snap["feed_stale"]:
        notifier.notify_alert("Stale Candle Feed", f"{symbol} latest bar ({bar_ts} UTC) lags real UTC by >30m.")

    if state["daily_losses"] >= int(cfg["max_daily_losses"]):
        if not state["circuit_notified"]:
            notifier.notify_alert("Daily Circuit Breaker", f"{state['daily_losses']} losses today ({utc_date_str}). Trading paused until 00:00 UTC.")
            state["circuit_notified"] = True
        state["last_checked_bar"] = bar_ts
        save_state(state)
        return

    in_cooldown = False
    if state.get("last_signal_bar"):
        elapsed_sec = (pd.Timestamp(bar_ts) - pd.Timestamp(state["last_signal_bar"])).total_seconds()
        in_cooldown = elapsed_sec < int(cfg["cooldown_minutes"]) * 60

    sig = None if in_cooldown else evaluate_btc_signal(
        closed_bar=bar,
        h1_ema50=snap["h1_ema50"],
        h1_swing=snap["h1_swing"],
        d1_high_10=snap["d1_high_10"],
        d1_low_10=snap["d1_low_10"],
        cfg=cfg,
    )

    tick = snap["tick"]
    sym = snap["sym_info"]
    bias = (
        "BUY" if (bar["Close"] > snap["h1_ema50"] and snap["h1_swing"] == 1)
        else ("SELL" if (bar["Close"] < snap["h1_ema50"] and snap["h1_swing"] == -1) else "NEUTRAL")
    )
    live_px = f"Forming=${snap['forming_close']:,.2f}(StaleTick)" if snap["tick_stale"] else f"Bid/Ask=${tick.bid:,.2f}/${tick.ask:,.2f}"
    logger.info(
        f"[{symbol}] Bar={bar_ts} UTC (Srv UTC{snap['server_offset_hrs']:+d}) | Close=${bar['Close']:,.2f} | {live_px} "
        f"| H1_EMA50=${snap['h1_ema50']:,.2f} | Swing={snap['h1_swing']:+d} | Bias={bias} | OpenPos={len(state['open_positions'])} | DailyLoss={state['daily_losses']}"
    )

    if sig is not None:
        spread_pts = 0.0 if snap["tick_stale"] else float(tick.ask - tick.bid)
        if cfg["mode"] == "auto" and snap["tick_stale"]:
            notifier.notify_alert("Stale Tick Blocked Auto Order", f"{symbol} {sig['side']} signal fired, but MT5 tick is stale. Open {symbol} chart in MT5!")
        elif spread_pts > float(cfg["max_spread_pts"]):
            notifier.notify_alert("Spread Guard Blocked Entry", f"{symbol} {sig['side']} skipped: spread=${spread_pts:.2f} > max ${cfg['max_spread_pts']:.2f}")
        else:
            dpp = compute_dollars_per_point(sym.trade_tick_value, sym.trade_tick_size, sym.trade_contract_size)
            plan = compute_trade_plan(sig["side"], sig["entry_price"], cfg, dpp, sym.volume_step, sym.volume_min, sym.volume_max)
            ticket = None
            if cfg["mode"] == "auto":
                ticket, fill_px = send_mt5_open_order(symbol, sig["side"], plan["total_lots"], plan["sl"], cfg["magic_number"], sym, logger)
                if ticket is None:
                    notifier.notify_alert("MT5 Order Failed", f"Failed to execute {sig['side']} {plan['total_lots']} lots on {symbol}.")
                else:
                    plan = compute_trade_plan(sig["side"], fill_px, cfg, dpp, sym.volume_step, sym.volume_min, sym.volume_max)
                    sig["entry_price"] = fill_px
            if cfg["mode"] == "signal" or ticket is not None:
                notifier.notify_signal(symbol, sig, plan, cfg["mode"], ticket=ticket)
                append_csv(SIGNALS_CSV, {**sig, **plan, "ticket": ticket or "SIGNAL", "mode": cfg["mode"]})
                state["last_signal_bar"] = bar_ts
                state["open_positions"].append({
                    "ticket": ticket,
                    "opened_at_utc": snap["utc_now"].strftime("%Y-%m-%d %H:%M:%S"),
                    "side": sig["side"],
                    "entry_price": sig["entry_price"],
                    "curr_sl": plan["sl"],
                    "tp1": plan["tp1"],
                    "tp2": plan["tp2"],
                    "tp3": plan["tp3"],
                    "shield_sl": plan["shield_sl"],
                    "trail_sl": plan["trail_sl"],
                    "tp1_lots": plan["tp1_lots"],
                    "tp2_lots": plan["tp2_lots"],
                    "remaining_lots": plan["total_lots"],
                    "dollars_per_point": dpp,
                    "risk_dollars": plan["risk_dollars"],
                    "banked_pnl": 0.0,
                    "stage": 0,
                })

    state["last_checked_bar"] = bar_ts
    save_state(state)


def main():
    parser = argparse.ArgumentParser(description="Live MT5 BTCUSD Signal & Auto-Execution Algo")
    parser.add_argument("--config", default=None, help="Optional path to config.json")
    parser.add_argument("--setup", action="store_true", help="Interactive CLI wizard to set Telegram/Discord & trading config")
    parser.add_argument("--tg-token", default=None, help="Save Telegram Bot Token to config.json")
    parser.add_argument("--tg-chat-id", default=None, help="Save Telegram Chat ID to config.json")
    parser.add_argument("--discord-webhook", default=None, help="Save Discord Webhook URL to config.json")
    parser.add_argument("--test-notify", action="store_true", help="Send a test notification and exit")
    parser.add_argument("--mode", choices=["signal", "auto"], default=None)
    parser.add_argument("--risk", type=float, default=None)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--all-days", action="store_true", help="Allow Mon-Sat (default Saturday-only)")
    args = parser.parse_args()

    logger = setup_logger()
    cfg = load_config(args.config)

    if args.tg_token or args.tg_chat_id or args.discord_webhook:
        if args.tg_token:
            cfg["telegram_bot_token"] = args.tg_token
        if args.tg_chat_id:
            cfg["telegram_chat_id"] = args.tg_chat_id
        if args.discord_webhook:
            cfg["discord_webhook_url"] = args.discord_webhook
        saved = save_config(cfg, Path(args.config) if args.config else None)
        logger.info(f"Updated notification credentials in {saved}")

    if args.setup:
        cfg = run_cli_setup(cfg, logger)
        if not args.once and not args.loop:
            return

    if args.test_notify:
        Notifier(cfg, logger).notify_alert("Test Notification Connected", f"Symbol={cfg['symbol']} | Risk=${cfg['risk_dollars']:.2f}")
        return

    if args.mode:
        cfg["mode"] = args.mode
    if args.risk is not None:
        cfg["risk_dollars"] = args.risk
    if args.all_days:
        cfg["saturday_only"] = False

    notifier = Notifier(cfg, logger)
    notifier.notify_alert(
        "BTC Live Algo Started",
        f"Symbol: {cfg['symbol']} | Mode: {cfg['mode'].upper()} | Days: {'Saturday-Only' if cfg['saturday_only'] else 'Mon-Sat'} | Risk: ${cfg['risk_dollars']:.2f}",
    )

    try:
        if args.loop:
            while True:
                try:
                    run_cycle(cfg, notifier, logger, force_log=False)
                except Exception as exc:
                    logger.exception(f"Cycle error (retrying in {cfg['poll_interval_sec']}s): {exc}")
                time.sleep(int(cfg["poll_interval_sec"]))
        else:
            run_cycle(cfg, notifier, logger, force_log=True)
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
