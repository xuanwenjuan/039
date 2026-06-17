import time
import psutil

from .config import Config


class IdleMonitor:
    STATE_ACTIVE = "active"
    STATE_IDLE = "idle"

    def __init__(
        self,
        cpu_threshold=None,
        disk_threshold_kb=None,
        trigger_seconds=None,
    ):
        self.cpu_threshold = cpu_threshold if cpu_threshold is not None else Config.IDLE_CPU_THRESHOLD
        self.disk_threshold_kb = disk_threshold_kb if disk_threshold_kb is not None else Config.IDLE_DISK_THRESHOLD_KB
        self.trigger_seconds = trigger_seconds or Config.IDLE_TRIGGER_SECONDS

        self._state = self.STATE_ACTIVE
        self._idle_since = None
        self._last_disk_counters = None
        self._last_disk_ts = None
        self._initialized = False

    def _sample_disk_kbps(self):
        try:
            counters = psutil.disk_io_counters()
        except Exception:
            return 0.0
        now = time.time()
        if counters is None:
            return 0.0

        if not self._initialized:
            self._last_disk_counters = counters
            self._last_disk_ts = now
            self._initialized = True
            return 0.0

        dt = max(now - self._last_disk_ts, 1e-3)
        bytes_delta = max(
            (counters.read_bytes + counters.write_bytes)
            - (self._last_disk_counters.read_bytes + self._last_disk_counters.write_bytes),
            0,
        )
        kbps = (bytes_delta / 1024.0) / dt

        self._last_disk_counters = counters
        self._last_disk_ts = now
        return kbps

    def sample(self):
        try:
            cpu_pct = psutil.cpu_percent(interval=None)
        except Exception:
            cpu_pct = 0.0
        disk_kbps = self._sample_disk_kbps()
        now = time.time()

        is_idle = cpu_pct < self.cpu_threshold and disk_kbps < self.disk_threshold_kb

        if is_idle:
            if self._idle_since is None:
                self._idle_since = now
            idle_duration = now - self._idle_since
            if idle_duration >= self.trigger_seconds:
                self._state = self.STATE_IDLE
        else:
            self._idle_since = None
            self._state = self.STATE_ACTIVE

        return {
            "state": self._state,
            "cpu_percent": round(float(cpu_pct), 2),
            "disk_kbps": round(float(disk_kbps), 2),
            "idle_seconds": round(now - self._idle_since, 1) if self._idle_since else 0.0,
            "trigger_seconds": self.trigger_seconds,
        }

    @property
    def state(self):
        return self._state

    @property
    def is_idle(self):
        return self._state == self.STATE_IDLE

    def reset(self):
        self._state = self.STATE_ACTIVE
        self._idle_since = None
        self._initialized = False
