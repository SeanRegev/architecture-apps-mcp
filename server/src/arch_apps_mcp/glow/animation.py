"""How the frames move: how often they are drawn, calm breathing, fading in and out. Nothing here draws."""
from __future__ import annotations

import math

BREATH_PERIOD = 5.0             # one calm breath every 5 s (a resting breath rate)
BREATH_LOW, BREATH_HIGH = 0.60, 1.0
FADE_IN, FADE_OUT = 0.6, 1.2    # seconds
FRAME_MS = 33                   # one drawing step (about 30 a second)
LOOK_EVERY = 0.25               # seconds between looks at the markers and the windows
LOST_GRACE = 1.5                # seconds a briefly missing window keeps its frame
EXIT_AFTER = 120.0              # the helper ends after this long with nothing to show


def _smoothstep(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def pulse(t: float) -> float:
    """Breathing brightness BREATH_LOW..BREATH_HIGH, one breath every BREATH_PERIOD s.
    Raised cosine shaped by smoothstep: starts low at t=0, lingers softly at the top and
    bottom, no sharp turn anywhere (like ambient light, never a flash)."""
    s = 0.5 - 0.5 * math.cos(2 * math.pi * (t % BREATH_PERIOD) / BREATH_PERIOD)
    return BREATH_LOW + (BREATH_HIGH - BREATH_LOW) * _smoothstep(s)


def fade(start: float, target: float, elapsed: float) -> float:
    """Frame visibility 0..1, `elapsed` s after it was sent from `start` toward `target`.
    In: ease-out cubic over FADE_IN. Out: smoothstep over FADE_OUT. The duration scales with
    the distance left, so a fade reversed halfway never jumps. Ends exactly on target."""
    dist = abs(target - start)
    if dist == 0:
        return target
    rising = target > start
    x = min(1.0, max(0.0, elapsed / ((FADE_IN if rising else FADE_OUT) * dist)))
    e = 1 - (1 - x) ** 3 if rising else _smoothstep(x)
    return start + (target - start) * e


class Envelope:
    """Show/hide state of one frame as a smooth level, driven by time (no GUI; testable)."""

    def __init__(self) -> None:
        self.start = self.target = self.since = 0.0

    def set(self, show: bool, now: float) -> None:
        target = 1.0 if show else 0.0
        if target != self.target:
            self.start, self.target, self.since = self.level(now), target, now

    def level(self, now: float) -> float:
        return fade(self.start, self.target, now - self.since)
