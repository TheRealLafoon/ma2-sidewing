"""Master clock: a dedicated thread that fires 16th-note steps on an absolute grid."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)

STEPS = 16
LATE_SKIP_S = 0.050   # a step later than this is skipped rather than fired late
SPIN_S = 0.002        # busy-wait window before each deadline
COARSE_S = 0.020      # interruptible condition wait stops this long before the deadline


def step_duration(step: int, bpm: float, swing: float) -> float:
    """Duration in seconds of `step` (1..16). Odd steps are the long part of a swung pair."""
    pair = 2 * 60.0 / bpm / 4
    return pair * swing if step % 2 == 1 else pair * (1.0 - swing)


class Scheduler(threading.Thread):
    """Calls `fire(step)` at each step time and `on_step(step, t)` after firing.

    Timing is anchored on the previous deadline (not on "now"), so a late wake-up never
    shifts the following steps. Tempo/swing changes apply from the next step on.
    """

    def __init__(
        self,
        fire: Callable[[int], None],
        on_step: Callable[[int, float], None] | None = None,
    ) -> None:
        super().__init__(name="scheduler", daemon=True)
        self._fire = fire
        self._on_step = on_step or (lambda s, t: None)
        self._clock = time.perf_counter
        self._cv = threading.Condition()
        self._bpm = 120.0
        self._swing = 0.5
        self._nudge = 1.0
        self._playing = False
        self._next_t = 0.0
        self._step = 1
        self._quit = False
        self.skipped = 0

    # -- control (any thread) -------------------------------------------------
    @property
    def bpm(self) -> float:
        return self._bpm

    @property
    def swing(self) -> float:
        return self._swing

    @property
    def playing(self) -> bool:
        return self._playing

    def set_bpm(self, bpm: float) -> None:
        with self._cv:
            self._bpm = max(20.0, min(300.0, float(bpm)))

    def set_swing(self, swing: float) -> None:
        with self._cv:
            self._swing = max(0.5, min(0.75, float(swing)))

    def set_nudge(self, factor: float) -> None:
        """Temporary tempo multiplier (e.g. 1.02 while a nudge button is held)."""
        with self._cv:
            self._nudge = float(factor)

    def play(self, delay: float = 0.05) -> None:
        with self._cv:
            if not self._playing:
                self._playing = True
                self._step = 1
                self._next_t = self._clock() + delay
                self._cv.notify_all()

    def stop(self) -> None:
        with self._cv:
            self._playing = False
            self._cv.notify_all()

    def resync(self) -> None:
        """Make step 1 fire now (call it on the downbeat)."""
        with self._cv:
            self._step = 1
            self._next_t = self._clock()
            if not self._playing:
                self._playing = True
            self._cv.notify_all()

    def quit(self) -> None:
        with self._cv:
            self._quit = True
            self._playing = False
            self._cv.notify_all()

    # -- thread ---------------------------------------------------------------
    def run(self) -> None:
        while True:
            with self._cv:
                while not self._playing and not self._quit:
                    self._cv.wait()
                if self._quit:
                    return
                target = self._next_t
            self._wait_until(target)
            with self._cv:
                if not self._playing or self._quit:
                    continue
                if self._next_t != target:  # resync / restart changed the grid meanwhile
                    continue
                step = self._step
                now = self._clock()
                late = now - target
                dur = step_duration(step, self._bpm * self._nudge, self._swing)
                self._next_t = target + dur
                self._step = step % STEPS + 1
            if late > LATE_SKIP_S:
                self.skipped += 1
                continue
            try:
                self._fire(step)
            except Exception:  # noqa: BLE001
                log.exception("fire(%d) failed", step)
            try:
                self._on_step(step, target)
            except Exception:  # noqa: BLE001
                log.exception("on_step(%d) failed", step)

    def _wait_until(self, target: float) -> None:
        while True:
            d = target - self._clock()
            if d <= 0:
                return
            if d > COARSE_S + 0.005:
                # coarse, interruptible wait (lock timeouts can be imprecise on Windows)
                with self._cv:
                    self._cv.wait(d - COARSE_S)
                    if not self._playing or self._quit or self._next_t != target:
                        return
            elif d > SPIN_S:
                time.sleep(d - SPIN_S)  # high-resolution sleep
            # else: busy-wait the last couple of milliseconds
