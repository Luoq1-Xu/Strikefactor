"""Local transport. Times are source milliseconds, never display frame counts."""

from dataclasses import dataclass, field


def _smoothstep(x):
    x = max(0.0, min(1.0, x))
    return x * x * (3.0 - 2.0 * x)


@dataclass
class Playback:
    duration_ms: float
    speed: float = 1.0
    time_ms: float = 0.0
    paused: bool = False
    loop: bool = False
    # **A dwell on one source instant**, in wall-clock ms. Playing through
    # `hold_at_ms` stops there for `hold_wall_ms` before carrying on, so a
    # moment worth studying is on screen long enough to read without the
    # player having to catch it. Only a step that *crosses* it from before
    # holds — a seek that lands on it is already a stop — and every pass of
    # a loop crosses it again. None is no hold.
    hold_at_ms: float | None = None
    hold_wall_ms: float = 0.0
    # **A speed ramp**: from `ramp_at_ms` the rate eases from `speed` up to
    # real time over `ramp_ms` of source time, and stays there. A clip that
    # is slow motion for its first part and a long stretch of ordinary motion
    # after would otherwise play that stretch at the slow rate too. Never
    # slows a clip down: a speed already at or above 1x is left alone.
    ramp_at_ms: float | None = None
    ramp_ms: float = 0.0
    _hold_left: float = field(default=0.0, repr=False)

    @property
    def holding(self):
        """True while a hold is spending its wall-clock dwell."""
        return self._hold_left > 0.0

    def rate_at(self, time_ms):
        """Source ms per wall ms at `time_ms`."""
        if self.ramp_at_ms is None or time_ms < self.ramp_at_ms or self.speed >= 1.0:
            return self.speed
        if self.ramp_ms <= 0.0:
            return 1.0
        ease = _smoothstep((time_ms - self.ramp_at_ms) / self.ramp_ms)
        return self.speed + (1.0 - self.speed) * ease

    def update(self, dt_ms):
        if self.paused or self.duration_ms <= 0:
            return
        dt_ms = max(0.0, dt_ms)
        if self._hold_left > 0.0:
            if dt_ms < self._hold_left:
                self._hold_left -= dt_ms
                return
            dt_ms -= self._hold_left
            self._hold_left = 0.0
        start = self.time_ms
        end = start + dt_ms * self.rate_at(start)
        if self.loop:
            # The hold is checked on the pass about to wrap and on the one
            # after it, which is the only way a frame long enough to cross
            # the end can still be stopped at the hold on the next pass.
            if self._crosses_hold(start, min(end, self.duration_ms)):
                self.time_ms = self.hold_at_ms
                self._hold_left = self.hold_wall_ms
                return
            if end >= self.duration_ms:
                wrapped = end % self.duration_ms
                if self._crosses_hold(-1.0, wrapped):
                    self.time_ms = self.hold_at_ms
                    self._hold_left = self.hold_wall_ms
                    return
                self.time_ms = wrapped
            else:
                self.time_ms = end
        else:
            end = min(self.duration_ms, end)
            if self._crosses_hold(start, end):
                self.time_ms = self.hold_at_ms
                self._hold_left = self.hold_wall_ms
                return
            self.time_ms = end
            if self.time_ms == self.duration_ms:
                self.paused = True

    def _crosses_hold(self, start, end):
        hold = self.hold_at_ms
        return (hold is not None and self.hold_wall_ms > 0.0
                and start < hold <= end and hold < self.duration_ms)

    def seek(self, time_ms):
        self.time_ms = max(0.0, min(self.duration_ms, time_ms))
        self.paused = True
        self._hold_left = 0.0

    def restart(self):
        self.time_ms = 0.0
        self.paused = False
        self._hold_left = 0.0

    def toggle(self):
        if self.time_ms >= self.duration_ms:
            self.restart()
        else:
            self.paused = not self.paused
            # Pausing during a hold stays on the held frame; resuming carries
            # on from it rather than finishing a dwell the player cut short.
            self._hold_left = 0.0

    def step_event(self, events, direction):
        choices = [t for t, _ in events if (t - self.time_ms) * direction > 0.01]
        self.seek((min(choices) if direction > 0 else max(choices)) if choices
                  else (self.duration_ms if direction > 0 else 0.0))
