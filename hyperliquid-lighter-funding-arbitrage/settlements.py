"""Hourly funding rates as each venue settled them, from the venues' public APIs. No key needed."""
import json
from pathlib import Path
import re
import time

import requests

HOUR = 3_600_000
HL_URL = "https://api.hyperliquid.xyz/info"
LT_URL = "https://mainnet.zklighter.elliot.ai/api/v1"


class Settlements:
    def __init__(self, cache_dir):
        self.cache = Path(cache_dir) / "venue_funding"
        self.cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.session = requests.Session()
        self.last = float("-inf")
        self.market_ids = None
        self.fetched = 0

    def get(self, name, url, keep=lambda data: True, **kwargs):
        path = self.cache / (name + ".json")
        if path.exists():
            return json.loads(path.read_text())  # Only complete pages are saved.
        for attempt in range(5):
            time.sleep(max(0, 0.51 - (time.monotonic() - self.last)))
            self.last = time.monotonic()
            self.fetched += 1
            r = self.session.request("POST" if "json" in kwargs else "GET", url,
                                     timeout=40, allow_redirects=False, **kwargs)
            if r.status_code == 200:
                break
            if attempt == 4 or not (r.status_code == 429 or r.status_code >= 500):
                raise SystemExit(f"Venue funding request {name} failed (HTTP {r.status_code}).")
            time.sleep(2 ** attempt)
        data = r.json()
        if keep(data):
            path.with_suffix(".tmp").write_text(json.dumps(data))
            path.with_suffix(".tmp").replace(path)
        return data

    def rates(self, coin, start, end):
        """{venue: {hour_ms: signed hourly fraction}} for start <= hour < end. Positive: longs pay shorts."""
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", coin):
            raise ValueError(f"Unsupported symbol: {coin}")
        if self.market_ids is None:
            self.market_ids = {row["symbol"]: row["market_id"] for row in self.get(
                "lighter-orderBooks", LT_URL + "/orderBooks", lambda d: False)["order_books"] if row["market_type"] == "perp"}
        rates = {"hyperliquid": {}, "lighter": {}}
        if coin not in self.market_ids:  # No longer listed on Lighter: no hours, so the market is skipped.
            return rates
        step = 16 * 24 * HOUR  # Below both APIs' row caps.
        for a in range(start, end, step):
            z = min(end, a + step)
            hours = (z - a) // HOUR

            def full(times):  # Cache a page only when every hour in it has settled.
                return len({t // HOUR for t in times if a <= t < z}) == hours

            hl = self.get(f"hl-{coin}-{a}-{z}", HL_URL, lambda d: full(row["time"] for row in d),
                          json={"type": "fundingHistory", "coin": coin, "startTime": a, "endTime": z - 1})
            market = self.market_ids[coin]
            lt = self.get(f"lt-{market}-{a}-{z}", LT_URL + "/fundings",
                          lambda d: full(row["timestamp"] * 1000 for row in d["fundings"]),
                          params={"market_id": market, "resolution": "1h", "start_timestamp": a // 1000,
                                  "end_timestamp": z // 1000, "count_back": hours + 2})["fundings"]
            for row in hl:  # Hyperliquid stamps a settlement milliseconds after the hour.
                self.add(rates["hyperliquid"], row["time"] // HOUR * HOUR, float(row["fundingRate"]), a, z)
            for row in lt:  # Lighter's rate is an unsigned percentage; direction names the side that pays.
                sign = {"long": 1, "short": -1}[row["direction"]]
                self.add(rates["lighter"], row["timestamp"] * 1000, sign * float(row["rate"]) / 100, a, z)
        return rates

    @staticmethod
    def add(series, hour, rate, start, end):
        if not start <= hour < end:  # Lighter can return a row on either edge.
            return
        if hour % HOUR or hour in series:
            raise ValueError("Invalid or duplicate settlement hour")
        series[hour] = rate
