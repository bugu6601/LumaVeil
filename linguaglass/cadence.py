"""Per-session sampling targets. Access from workers under the pipeline lock."""
from collections import deque
from math import isfinite
from statistics import median_low


class ActivityPulse:
    """Start a short visual probe after input during a long passive wait."""

    def __init__(self, read):
        self.read = read
        self.stamp = None
        self.until = -float("inf")

    def changed(self, now):
        stamp = self.read()
        if stamp is None:
            return False
        previous, self.stamp = self.stamp, stamp
        if previous is None or stamp == previous or now < self.until + .080:
            return False
        # Give a browser a few frames to start smooth scrolling. Require real
        # image motion to sustain the fast rate during unrelated activity.
        self.until = now + .045
        return True


class _Cost:
    """Ignore model creation and suppress isolated latency spikes."""

    def __init__(self):
        self._warm = False
        self._recent = deque(maxlen=5)
        self.ms = 0.0

    def record(self, ms):
        if not isfinite(ms) or ms <= 0:
            return False
        if not self._warm:
            self._warm = True
            return False
        self._recent.append(ms)
        self.ms = median_low(self._recent)
        return True


class DetectionCadence:
    """Zero requests adaptive OCR. A positive value fixes its start-to-start target."""

    _STEPS = (10, 12, 16, 20, 25, 33, 40, 50, 60, 80, 100, 125, 160, 200, 250, 320, 400, 500, 640, 800, 1000, 1200)

    def __init__(self, interval_ms=0, *, refresh_hz=0):
        if type(interval_ms) is not int or (interval_ms and interval_ms < self._STEPS[0]):
            raise ValueError("自动检测使用 0，手动检测间隔至少为 10 毫秒")
        self._auto = interval_ms == 0
        self._interval = interval_ms or 125
        self._capture = _Cost()
        self._ocr = _Cost()
        self._translation = _Cost()
        self._scans_without_translation = 0
        self._last_change = None
        self._idle = False
        self.set_refresh_hz(refresh_hz)

    def set_refresh_hz(self, hz):
        # Round down the nominal period to match 30 / 60 / 120 Hz presets.
        self._floor = max(10, int(1000 / hz)) if 10 <= hz <= 1000 else 16
        self._motion_floor = 1000 / (min(90, hz) if 10 <= hz <= 1000 else 60)
        if self._auto:
            self._adjust()

    @property
    def automatic(self) -> bool:
        return self._auto

    @property
    def interval_ms(self) -> int:
        return self._interval

    @property
    def capture_period(self) -> float:
        """Seconds between capture starts. Keep the preview responsive during slow OCR."""
        period = min(125, self._interval)
        if self._auto:
            period = max(period, min(250, 2 * self._capture.ms))
            if self._idle:
                period = max(period, 125 if self._interval < 125 else 180)
        return period / 1000

    @property
    def motion_period(self) -> float:
        """Follow the display, leaving headroom when grabbing pixels is slow.

        Motion requires no model pass. A slow OCR target must not hold back
        movement, and an explicit faster capture rate still takes priority.
        """
        return min(self.capture_period, max(self._motion_floor, self._capture.ms * 1.5) / 1000)

    @property
    def recovery_ms(self):
        """A lost anchor may request a prompt rescan in automatic mode."""
        if not self._auto:
            return self._interval
        return min(self._interval, max(75, 2 * self._capture.ms, .5 * self._ocr.ms))

    def record_change(self, changed: bool, now: float):
        """Use monotonic seconds. The first changed frame restores the live rate."""
        if changed or self._last_change is None:
            self._last_change = now
        self._idle = now - self._last_change >= 1.0

    def record_capture(self, ms):
        if self._capture.record(ms) and self._auto:
            self._adjust()

    def record_ocr(self, ms):
        if self._auto and self._ocr.record(ms):
            self._scans_without_translation += 1
            self._adjust()

    def record_translation(self, ms):
        if self._auto and self._translation.record(ms):
            self._scans_without_translation = 0
            self._adjust()

    def _adjust(self):
        # The three workers overlap. Keep headroom for the game and UI, and
        # stop charging a previous slow translation when later scans hit cache.
        target = max(self._floor, 2 * self._capture.ms, 1.25 * self._ocr.ms if self._ocr.ms else 125)
        if self._scans_without_translation < 4:
            target = max(target, 1.1 * self._translation.ms)
        # The gap between the up/down thresholds prevents rate flapping.
        if not self._interval * .84 <= target <= self._interval * 1.08:
            self._interval = next((step for step in self._STEPS if step >= target), self._STEPS[-1])
