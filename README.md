# BTCUSD Gann + 11% + Astro Live MT5 Algo

Production-ready MetaTrader 5 signal & auto-execution bot for **BTCUSD** using:
- **1H Trend Gate**: `1H EMA(50)` + `1H Gann 3-Bar Swing`
- **15M Entry Confluence**: `Square of 9 (90° Cardinal)` **OR** `11% Series (10-day High/Low)` **OR** `Planetary Modulo-360` + `>= 25%` rejection wick
- **Session Gate**: `07:00 – 20:00 UTC` (`Saturday-Only` default, or `Mon–Sat` with `--all-days`; Sunday is always skipped)
- **Asymmetric Exit**: `400 pt SL`, `TP1 +600` (35% + Soft Shield `Entry ± 25`), `TP2 +1,200` (35% + Trail Lock `Entry ∓ 100`), `TP3 +2,800` (30% runner), `12H` max hold
- **Live Safety**: Auto-detected broker UTC offset, stale-tick guard, `tick_value / tick_size` lot sizing, `stops_level` check, `max_spread_pts` guard, and `2-loss/day` circuit breaker
- **Multi-Event Notifications** (Telegram / Discord / Log / Sound): Fires on **New Signal**, **TP1 Hit**, **TP2 Hit**, **TP3 Hit**, **SL / Soft Shield / Trail Hit**, **12H Time Exit**, and **Daily Circuit Breaker**.

---

## 1. Windows VPS Quick Start (No Venv Needed)

```powershell
git clone https://github.com/RyzEnHunTer/BTC.git
cd BTC
pip install -r requirements.txt
```

---

## 2. Easy CLI Setup for Notifications & Risk

Run the interactive terminal wizard (saves to `config.json`, which is gitignored, and sends a test alert):

```powershell
python btc_live_algo.py --setup
```

Or pass credentials directly from the CLI in one command:

```powershell
python btc_live_algo.py --tg-token "YOUR_BOT_TOKEN" --tg-chat-id "YOUR_CHAT_ID" --test-notify
# Or for Discord:
python btc_live_algo.py --discord-webhook "https://discord.com/api/webhooks/..." --test-notify
```

---

## 3. Running the Algo

```powershell
# 1. Verify unit tests & live MT5 connection
python -m unittest discover -s tests
python btc_live_algo.py --once

# 2. Run Saturday-only live signal & TP/SL notification monitor
python btc_live_algo.py --loop --mode signal --risk 50

# 3. Run Mon-Sat live signal monitor (automatically skips Sunday)
python btc_live_algo.py --loop --mode signal --all-days --risk 50

# 4. Live MT5 Auto-Execution (test on demo first!)
python btc_live_algo.py --loop --mode auto --risk 50
```
