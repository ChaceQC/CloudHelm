"""Linux BOOTTIME clocks for ordinary remote permits."""

import time
from threading import Lock
from uuid import uuid4

from packages.contracts.deployments.permits import (
    ONLINE_RATE_MARGIN_PPM,
    ONLINE_READ_ERROR_US,
    ONLINE_SAMPLE_ERROR_US,
    ONLINE_TIME_DOMAIN,
    TimeMapping,
)
from packages.contracts.nodes.remote_channel import RemoteHello, RemoteTimeSample


class _BoottimeClock:
    def __init__(self):
        self._lock = Lock()
        self._last_ns: int | None = 0

    def _read_ns(self):
        # Read and update together so concurrent Hub requests cannot reorder observations.
        with self._lock:
            if self._last_ns is None:
                raise ValueError("clock_continuity_lost")
            value = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
            if value < self._last_ns:
                self._last_ns = None
                raise ValueError("clock_continuity_lost")
            self._last_ns = value
            return value


class PermitClock(_BoottimeClock):
    def __init__(self):
        super().__init__()
        self.incarnation = "hub-" + uuid4().hex
        self.epoch = "time-" + uuid4().hex
        self._origin_ns = self._read_ns()

    def now(self):
        return (self._read_ns() - self._origin_ns) // 1000

    def sample(self, hello: RemoteHello, channel_id):
        return RemoteTimeSample(hello=hello, hub_incarnation=self.incarnation, time_domain=ONLINE_TIME_DOMAIN,
            time_epoch=self.epoch, channel_binding_id=channel_id, hub_sample_us=self.now())


class ExecutorClock(_BoottimeClock):
    def __init__(self):
        super().__init__()
        self.continuity = "clock-" + uuid4().hex
        self.mapping_epoch = "mapping-" + uuid4().hex

    def now(self):
        return self._read_ns() // 1000

    def sample(self, channel, executor, generation):
        hello = RemoteHello(executor_instance=executor, generation=generation,
            mapping_epoch=self.mapping_epoch, clock_continuity_id=self.continuity, sample_nonce=uuid4().hex)
        sent = self.now()
        sample = channel.sample(hello)
        received = self.now()
        if sample.hello != hello:
            raise ValueError("time_sample_binding_invalid")
        return TimeMapping(time_domain=ONLINE_TIME_DOMAIN, time_epoch=sample.time_epoch,
            mapping_id="sample-" + hello.sample_nonce, mapping_epoch=hello.mapping_epoch, clock_continuity_id=hello.clock_continuity_id,
            hub_incarnation=sample.hub_incarnation, executor_instance=executor,
            channel_binding_id=sample.channel_binding_id, sample_nonce=hello.sample_nonce,
            sent_mono_us=sent, received_mono_us=received, hub_sample_us=sample.hub_sample_us,
            hub_sample_error_us=ONLINE_SAMPLE_ERROR_US, local_read_error_us=ONLINE_READ_ERROR_US,
            relative_rate_ppm=ONLINE_RATE_MARGIN_PPM)
