# BTCUSD Gann + 11% + Astro Live MT5 Algo

Production-ready MetaTrader 5 signal & auto-execution bot for **BTCUSD** using:
- **1H Trend Gate**: `1H EMA(50)` + `1H Gann 3-Bar Swing`
- **15M Entry Confluence**: `Square of 9 (90° Cardinal)` **OR** `11% Series (10-day High/Low)` **OR** `Planetary Modulo-360` + `>= 25%` rejection wick
- **Session Gate**: `07:00 – 20:00 UTC` (`Saturday-Only` default, or `Mon–Sat` with `--all-days`; Sunday is always skipped)
- **Asymmetric Exit**: `400 pt SL`, `TP1 +600` (35% + Soft Shield `Entry ± 25`), `TP2 +1,200` (35% + Trail Lock `Entry ∓ 100`), `TP3 +2,800` (30% runner), `12H` max hold
- **Live Safety**: Auto-detected broker UTC offset, stale-tick guard, `tick_value / tick_size` lot sizing, `stops_level` check, `max_spread_pts` guard, and `2-loss/day` circuit breaker
- **Multi-Event Notifications** (Telegram / Discord / Log / Sound): Fires on **New Signal**, **TP1 Hit**, **TP2 Hit**, **TP3 Hit**, **SL / Soft Shield / Trail Hit**, **12H Time Exit**, and **Daily Circuit Breaker**.

---

## 1. VPS Quick Start (Windows VPS with MetaTrader 5)

```powershell
git clone https://github.com/RyzEnHunTer/BTC.git
cd BTC
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item config.example.json config.json
```

Edit `config.json` (never commit secrets — `config.local.json` and `.env` are gitignored):
- Set `"symbol"` to match your MT5 Market Watch name (e.g. `"BTCUSD"`, `"BTCUSDm"`).
- Set `"risk_dollars"` (e.g. `50.0` for `$5k` account).
- Add `"telegram_bot_token"` + `"telegram_chat_id"` and/or `"discord_webhook_url"` for instant mobile alerts.

---

## 2. Running the Algo

Always verify unit tests and a single `--once` snapshot before leaving it in `--loop`:

```powershell
# 1. Run unit tests
python -m unittest discover -s tests

# 2. Test live MT5 connection & broker time offset
python btc_live_algo.py --once

# 3. Run Saturday-only live signal & TP/SL notification monitor
python btc_live_algo.py --loop --mode signal --risk 50

# 4. Run Mon-Sat live signal monitor (automatically skips Sunday)
python btc_live_algo.py --loop --mode signal --all-days --risk 50

# 5. Live MT5 Auto-Execution (ONLY after verifying on demo first!)
python btc_live_algo.py --loop --mode auto --risk 50
```
