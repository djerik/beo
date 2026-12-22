"""A music system on Datalink '86: a BeoSystem or BeoCenter from before
Master Link, behind the product on the interface's Datalink socket.

It is told Beo4 keys, each as a frame of 17 bits to the music system: a
source key switches it on to that source, and standby, sent to all, off.
Switched on to the product's own sound it wakes muted, and is told to sound.
It says what it plays in a status frame of 40 bits, and a source chosen on
the system itself is followed from it. Its sound comes in on the socket's
pins.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from beo.masterlink.codec import Beo4
from beo.mozart import facade

from .datalink import DL86, DL86_ALL, DL86_TO, describe, dl86_key, dl86_status

log = logging.getLogger("beo-adapter.dl-system")

KEYS = {"play": Beo4.PLAY, "stop": Beo4.STOP, "pause": Beo4.STOP, "skip": Beo4.STEP_UP,
        "prev": Beo4.STEP_DOWN, "wind": Beo4.WIND,
        "rewind": Beo4.REWIND, "cd": Beo4.CD, "goto": Beo4.GOTO}
# The keys an own source played into the music system takes it to.
INPUT_KEYS = {"A.AUX": Beo4.A_AUX, "A.MEM": Beo4.A_MEM}
# Sound on, after it wakes muted.
UNMUTE = 0x1C
# A status's source by the name of the system's own source it is.
STATUS_SOURCES = {"RADIO": "RADIO", "CD": "CD", "A.TAPE": "A.MEM"}


class DatalinkSystem(facade.MlBackend):
    """The music system as the facade drives it."""

    def __init__(self, profile, wire, *, key_gap_s: float = 0.15):
        self.profile, self.wire, self.key_gap_s = profile, wire, key_gap_s
        self.volume_step = 2
        self._volume_at: Optional[int] = None
        self._lock = threading.Lock()

    def start(self) -> None:
        self.wire.listeners.append(self._heard)
        log.info("music system on Datalink (%s%s)", self.profile.name,
                 "" if self.profile.verified else ", not verified on the machine")

    def close(self) -> None:
        pass

    def _send(self, key: int, to: int = DL86_TO) -> None:
        try:
            self.wire.send86(dl86_key(int(key), to))
        except Exception as e:      # noqa: BLE001
            log.warning("the music system could not be told %02x: %s", int(key), e)

    def _heard(self, kind: str, value) -> None:
        if kind != DL86:
            return
        status = dl86_status(value)
        if status is None:
            log.debug("the music system says %s", describe(kind, value))
            return
        source = self.profile.source(STATUS_SOURCES.get(status["source"], ""))
        if source is not None and facade._active.get("source") != source.key:
            log.info("the music system plays %s", source.key)
            facade.apply_ml_source(source.key)

    # ---- facade.MlBackend ---------------------------------------------------
    def press(self, key) -> None:
        if isinstance(key, str) and key.isdigit():
            self._send(int(key))
        elif key == "standby":
            self._send(Beo4.STANDBY, DL86_ALL)
        elif key in KEYS:
            self._send(KEYS[key])
        else:
            log.info("the music system has no key for %s", key)

    def wake(self) -> None:
        self.select_source(self.profile.sources[0].key)

    def select_source(self, slot) -> None:
        source = self.profile.source(slot)
        if source is None:
            log.warning("the music system has no source %s", slot)
            return
        self._send(source.select)
        facade.apply_ml_source(source.key)

    def select_disc(self, n) -> None:
        self.select_source("CD")

    def goto_track(self, n) -> None:
        for digit in str(int(n)):
            self._send(int(digit))
            time.sleep(self.key_gap_s)

    def request_audio(self) -> bool:
        return False

    def volume_is(self, level) -> None:
        self._volume_at = int(level)

    def volume(self, level) -> None:
        """Walked to by steps from the level last set: the music system says
        nothing of where it stands."""
        level = int(level)
        with self._lock:
            at, self._volume_at = self._volume_at, level
        if at is None:
            return
        steps = (level - at) // self.volume_step if level > at else -((at - level) // self.volume_step)
        key = Beo4.VOLUME_UP if steps > 0 else Beo4.VOLUME_DOWN
        for _ in range(abs(steps)):
            self._send(key)
            time.sleep(self.key_gap_s)

    # ---- the product's own sources, played in on the socket --------------
    def bus_source_on(self, label: str) -> None:
        key = INPUT_KEYS.get(label)
        if key is None:
            raise ValueError("the music system takes the product's sound on A.AUX or A.MEM")
        self._send(key)
        time.sleep(self.key_gap_s)
        self._send(UNMUTE)

    def network_source_started(self, title, secondary="", offered=None) -> bool:
        return False


__all__ = ["DatalinkSystem", "INPUT_KEYS", "KEYS"]
