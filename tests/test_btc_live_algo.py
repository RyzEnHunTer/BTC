from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from btc_live_algo import (
    DEFAULT_CONFIG,
    compute_dollars_per_point,
    compute_trade_plan,
    evaluate_btc_signal,
    evaluate_position_step,
    round_lots_to_step,
)


class TestBtcLiveAlgo(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(DEFAULT_CONFIG)

    def test_dollars_per_point_calculation(self):
        self.assertAlmostEqual(compute_dollars_per_point(0.01, 0.01, 1.0), 1.0, places=5)
        self.assertAlmostEqual(compute_dollars_per_point(0.10, 0.01, 10.0), 10.0, places=5)
        self.assertAlmostEqual(compute_dollars_per_point(0.0, 0.0, 1.0), 1.0, places=5)

    def test_lot_rounding_and_splits(self):
        self.assertAlmostEqual(round_lots_to_step(0.125, 0.01, 0.01, 100.0), 0.12, places=4)
        plan = compute_trade_plan("SELL", 50000.0, self.cfg, dollars_per_point=1.0, vol_step=0.01, vol_min=0.01, vol_max=100.0)
        self.assertEqual(plan["sl"], 50400.0)
        self.assertEqual(plan["tp1"], 49400.0)
        self.assertEqual(plan["tp2"], 48800.0)
        self.assertEqual(plan["tp3"], 47200.0)
        self.assertAlmostEqual(plan["total_lots"], 0.12, places=4)
        self.assertAlmostEqual(plan["tp1_lots"] + plan["tp2_lots"] + plan["tp3_lots"], 0.12, places=4)

    def test_signal_fires_on_saturday_valid_setup(self):
        dt = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
        bar = {"DateTime": dt, "Open": 51950.0, "High": 51985.0, "Low": 51890.0, "Close": 51900.0}
        sig = evaluate_btc_signal(bar, h1_ema50=53500.0, h1_swing=-1, d1_high_10=62000.0, d1_low_10=50700.0, cfg=self.cfg)
        self.assertIsNotNone(sig)
        self.assertEqual(sig["side"], "SELL")

    def test_signal_blocks_off_hours_and_sunday(self):
        bar_off = {"DateTime": datetime(2026, 12, 5, 3, 0, tzinfo=timezone.utc), "Open": 51950.0, "High": 51985.0, "Low": 51890.0, "Close": 51900.0}
        self.assertIsNone(evaluate_btc_signal(bar_off, 53500.0, -1, 62000.0, 50700.0, self.cfg))

        cfg_all = {**self.cfg, "saturday_only": False}
        bar_sun = {"DateTime": datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc), "Open": 51950.0, "High": 51985.0, "Low": 51890.0, "Close": 51900.0}
        self.assertIsNone(evaluate_btc_signal(bar_sun, 53500.0, -1, 62000.0, 50700.0, cfg_all))

    def test_position_lifecycle_tp1_tp2_tp3_and_sl(self):
        opened = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
        plan = compute_trade_plan("SELL", 50000.0, self.cfg, dollars_per_point=1.0, vol_step=0.01)
        pos = {
            "opened_at_utc": opened.strftime("%Y-%m-%d %H:%M:%S"),
            "side": "SELL",
            "entry_price": 50000.0,
            "curr_sl": plan["sl"],
            "tp1": plan["tp1"],
            "tp2": plan["tp2"],
            "tp3": plan["tp3"],
            "shield_sl": plan["shield_sl"],
            "trail_sl": plan["trail_sl"],
            "tp1_lots": plan["tp1_lots"],
            "tp2_lots": plan["tp2_lots"],
            "remaining_lots": plan["total_lots"],
            "dollars_per_point": 1.0,
            "risk_dollars": 50.0,
            "banked_pnl": 0.0,
            "stage": 0,
        }
        # Hit TP1 at 49400
        evs1 = evaluate_position_step(pos, 49400.0, opened + timedelta(minutes=30), self.cfg)
        self.assertEqual(len(evs1), 1)
        self.assertEqual(evs1[0]["type"], "TP1")
        self.assertEqual(pos["stage"], 1)
        self.assertEqual(pos["curr_sl"], 50025.0)

        # Hit TP2 at 48800
        evs2 = evaluate_position_step(pos, 48800.0, opened + timedelta(hours=2), self.cfg)
        self.assertEqual(len(evs2), 1)
        self.assertEqual(evs2[0]["type"], "TP2")
        self.assertEqual(pos["stage"], 2)
        self.assertEqual(pos["curr_sl"], 49900.0)

        # Hit TP3 at 47200
        evs3 = evaluate_position_step(pos, 47200.0, opened + timedelta(hours=5), self.cfg)
        self.assertEqual(len(evs3), 1)
        self.assertEqual(evs3[0]["type"], "CLOSE")
        self.assertGreater(evs3[0]["total_pnl"], 150.0)

    def test_position_full_sl_and_time_exit(self):
        opened = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
        pos_sl = {
            "opened_at_utc": opened.strftime("%Y-%m-%d %H:%M:%S"),
            "side": "BUY", "entry_price": 50000.0, "curr_sl": 49600.0,
            "tp1": 50600.0, "tp2": 51200.0, "tp3": 52800.0,
            "shield_sl": 49975.0, "trail_sl": 50100.0,
            "tp1_lots": 0.04, "tp2_lots": 0.04, "remaining_lots": 0.12,
            "dollars_per_point": 1.0, "risk_dollars": 50.0, "banked_pnl": 0.0, "stage": 0,
        }
        evs = evaluate_position_step(pos_sl, 49590.0, opened + timedelta(minutes=15), self.cfg)
        self.assertEqual(evs[0]["type"], "CLOSE")
        self.assertAlmostEqual(evs[0]["total_pnl"], -48.0, places=2)  # 0.12 * -400

        # 12H Time Exit
        evs_t = evaluate_position_step(pos_sl, 50200.0, opened + timedelta(hours=12, minutes=1), self.cfg)
        self.assertEqual(evs_t[0]["type"], "CLOSE")
        self.assertIn("Time Horizon Exit", evs_t[0]["reason"])


if __name__ == "__main__":
    unittest.main()
