"""Pure mathematical, geometric, and astronomical functions for BTCUSD Gann+11%+Astro strategy."""

from datetime import datetime
import math
import ephem
import numpy as np
import pandas as pd


def square_of_9_nearest_distances(prices: np.ndarray, step_deg: float = 90.0) -> np.ndarray:
    """Return absolute distance from each price to the nearest Square of 9 degree ring."""
    step_root = step_deg / 180.0
    roots = np.sqrt(np.maximum(prices, 1e-9))
    nearest_roots = np.round(roots / step_root) * step_root
    nearest_prices = nearest_roots ** 2
    return np.abs(prices - nearest_prices)


def eleven_percent_distances(
    prices: np.ndarray,
    swing_highs: np.ndarray,
    swing_lows: np.ndarray,
    pct_steps: tuple[float, ...] = (0.11, 0.22, 0.33, 0.44, 0.55, 0.66, 0.77, 0.88, 0.99, 1.10, 2.20),
) -> tuple[np.ndarray, np.ndarray]:
    """Compute distance from each price to the nearest 11%-series level from swing highs and swing lows."""
    steps = np.array(pct_steps, dtype=np.float64) / 100.0
    levels_from_high = swing_highs[:, None] * (1.0 - steps[None, :])
    dist_high = np.min(np.abs(prices[:, None] - levels_from_high), axis=1)

    levels_from_low = swing_lows[:, None] * (1.0 + steps[None, :])
    dist_low = np.min(np.abs(prices[:, None] - levels_from_low), axis=1)
    return dist_high, dist_low


def compute_gann_swing_trend(df: pd.DataFrame, swing_bars: int = 3) -> np.ndarray:
    """Compute causal Gann N-bar swing trend (+1 bullish, -1 bearish) without lookahead."""
    highs = df["High"].to_numpy(dtype=np.float64)
    lows = df["Low"].to_numpy(dtype=np.float64)
    closes = df["Close"].to_numpy(dtype=np.float64)
    n = len(df)
    trend = np.ones(n, dtype=np.int8)

    consec_up = 0
    consec_down = 0
    curr_trend = 1
    for i in range(1, n):
        if highs[i] > highs[i - 1] and lows[i] >= lows[i - 1]:
            consec_up += 1
            consec_down = 0
        elif lows[i] < lows[i - 1] and highs[i] <= highs[i - 1]:
            consec_down += 1
            consec_up = 0
        else:
            if closes[i] > closes[i - 1]:
                consec_up += 1
                consec_down = 0
            elif closes[i] < closes[i - 1]:
                consec_down += 1
                consec_up = 0

        if curr_trend == 1 and consec_down >= swing_bars:
            curr_trend = -1
        elif curr_trend == -1 and consec_up >= swing_bars:
            curr_trend = 1
        trend[i] = curr_trend
    return trend


def planetary_price_magnets(dt_utc: datetime, center_price: float) -> dict[str, float]:
    """Project geocentric planetary longitudes onto the 360-degree octave nearest center_price."""
    obs = ephem.Observer()
    obs.date = dt_utc.strftime("%Y/%m/%d %H:%M:%S")
    bodies = {
        "Sun": ephem.Sun(obs),
        "Moon": ephem.Moon(obs),
        "Mars": ephem.Mars(obs),
        "Jupiter": ephem.Jupiter(obs),
    }
    magnets = {}
    base_octave = math.floor(center_price / 360.0) * 360.0
    for name, body in bodies.items():
        deg = math.degrees(ephem.Ecliptic(body).lon) % 360.0
        candidates = [base_octave - 360.0 + deg, base_octave + deg, base_octave + 360.0 + deg]
        magnets[name] = min(candidates, key=lambda p: abs(p - center_price))
    return magnets
