"""Long while the 6-hour SMA is above the 24-hour SMA; otherwise flat."""


class SignalEngine:
    def generate(self, data_map):
        signals = {}
        for symbol, frame in data_map.items():
            close = frame['close']
            fast = close.rolling(6).mean()
            slow = close.rolling(24).mean()
            signals[symbol] = (fast > slow).astype(float) * 0.5
        return signals
