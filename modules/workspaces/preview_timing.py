"""Same-epoch preview monotonic measurements using Linux CLOCK_BOOTTIME."""

import time
from threading import Lock
from typing import Callable
from uuid import uuid4

from packages.contracts.p0.permit_contracts import (
    ONLINE_RATE_MARGIN_PPM, ONLINE_READ_ERROR_US, ONLINE_SAMPLE_ERROR_US,
)

PREVIEW_SAMPLE_ERROR_US = ONLINE_SAMPLE_ERROR_US
PREVIEW_READ_ERROR_US = ONLINE_READ_ERROR_US
PREVIEW_RATE_MARGIN_PPM = ONLINE_RATE_MARGIN_PPM


def _default_reader() -> int:
    if not hasattr(time, "CLOCK_BOOTTIME"):
        raise OSError("clock_boottime_unavailable")
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


class PreviewClock:
    def __init__(self, *, reader: Callable[[], int] | None = None):
        self.epoch = "preview-clock-" + uuid4().hex
        self._reader = _default_reader if reader is None else reader
        self._last_ns: int | None = 0
        self._failed = False
        self._lock = Lock()

    def sample(self) -> int | None:
        with self._lock:
            if self._failed:
                return None
            try:
                observed = self._reader()
                if type(observed) is not int or observed < 0:
                    raise ValueError("preview_clock_reading_invalid")
                if self._last_ns is not None and observed < self._last_ns:
                    raise ValueError("preview_clock_continuity_lost")
            except Exception:
                self._failed = True
                return None
            self._last_ns = observed
            return observed

    def upper_ms(self, start_ns: int | None, end_ns: int | None) -> int | None:
        """Bound same-epoch endpoints after the caller verifies a fresh sample."""
        with self._lock:
            if (self._failed or self._last_ns is None or start_ns is None or end_ns is None
                    or not 0 <= start_ns <= end_ns <= self._last_ns):
                return None
            margin_ns = 2 * (PREVIEW_READ_ERROR_US + PREVIEW_SAMPLE_ERROR_US) * 1000
            denominator = 1_000_000 - PREVIEW_RATE_MARGIN_PPM
            return (end_ns - start_ns + margin_ns + denominator - 1) // denominator

    def elapsed(self, record) -> tuple[int, bool]:
        revocation = record.revocation
        start = record.revocation_started_boottime_ns
        if revocation.hub_clock_epoch != self.epoch or start is None:
            return revocation.elapsed_upper_ms, False
        observed = self.sample()
        upper = self.upper_ms(start, observed)
        if upper is None:
            return revocation.elapsed_upper_ms, False
        return max(revocation.elapsed_upper_ms, upper), True

    def observe(self, record):
        if record.revocation is None or record.state == "revoked":
            return record
        elapsed, trusted = self.elapsed(record)
        return record.model_copy(update={"revocation": record.revocation.model_copy(update={
            "observed_hub_clock_epoch": self.epoch, "elapsed_upper_ms": elapsed,
            "timing_evidence_current": trusted})})


preview_clock = PreviewClock()
