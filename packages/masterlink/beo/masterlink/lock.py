"""The lock on the bus, from a link room's side.

There is one key on the bus, and a product must hold it to change what a
master distributes. The master holds it when it is alone; a television or a
converter that has asked for it keeps it until someone else asks. A link room
that wants it asks everyone, the holder hands it over, and the link room
acknowledges to the one that gave it. Having it, the link room keeps it, and
hands it on to the next that asks, unless it is using it at that moment.

When nobody answers, the key is declared lost and asked for again; after a
few rounds of silence the link room makes the key its own and says so to
everyone.
"""
from __future__ import annotations

import contextlib
import logging
import queue
import threading
from typing import Iterator, Optional, Tuple

from .bus import MlBus
from .codec import (LINK_NODE, LOCK_LOST, LOCK_NEW_MANAGER, LOCK_REFUSED, LOCK_REQUEST,
                    LOCK_TRANSFER, PL_LOCK_MANAGER, REQ, RESP, TO_ALL, Telegram, lock_telegram)

log = logging.getLogger("beo.masterlink.lock")


class LinkLock:
    """Construct, `start()`, and take the key around a change with `holding()`."""

    def __init__(self, bus: MlBus, own: int = LINK_NODE, *, answer_s: float = 0.5,
                 pause_s: float = 0.3, rounds: int = 5):
        self.bus, self.own = bus, own
        self.answer_s = answer_s          # how long the holder has to answer a request
        self.pause_s = pause_s            # after a lost key, before the next request
        self.rounds = rounds              # unanswered requests before the key is made
        self.held = False
        self._using = 0
        self._answers: "queue.Queue[Tuple[int, int]]" = queue.Queue()
        self._lock = threading.Lock()

    def start(self) -> None:
        self.bus.subscribe(self._on_telegram)

    def close(self) -> None:
        self.bus.unsubscribe(self._on_telegram)

    def _on_telegram(self, tg: Telegram) -> None:
        if tg.payload_type != PL_LOCK_MANAGER or tg.frm == self.own:
            return
        step = tg.flag
        if step == LOCK_REQUEST and tg.typ == REQ and tg.to in (TO_ALL, self.own):
            self._asked(tg.frm)
        elif step in (LOCK_TRANSFER, LOCK_REFUSED) and tg.typ == RESP and tg.to == self.own:
            self._answers.put((step, tg.frm))
        elif step == LOCK_NEW_MANAGER and tg.to != self.own:
            # Someone else has the key now: to the one that gave it, or to
            # everyone when it made the key itself.
            with self._lock:
                if self.held:
                    log.info("lock: %02x has the key now", tg.frm)
                self.held = False

    def _asked(self, frm: int) -> None:
        with self._lock:
            if not self.held:
                return
            give = self._using == 0
            if give:
                self.held = False
        log.info("lock: %02x asks for the key, %s", frm, "handing it over" if give else "in use")
        self.bus.send(lock_telegram(LOCK_TRANSFER if give else LOCK_REFUSED, frm, frm=self.own))

    def acquire(self) -> bool:
        """Have the key, asking for it if it is not ours. True when it was
        given or made; it is made when nobody answers, so this always ends
        with the key."""
        with self._lock:
            if self.held:
                return True
        while not self._answers.empty():
            self._answers.get_nowait()
        for _ in range(self.rounds):
            self.bus.send(lock_telegram(LOCK_REQUEST, TO_ALL, frm=self.own))
            answer = self._answer()
            if answer is not None and answer[0] == LOCK_TRANSFER:
                self.bus.send(lock_telegram(LOCK_NEW_MANAGER, answer[1], frm=self.own))
                self._take("given by %02x" % answer[1])
                return True
            if answer is not None:
                log.info("lock: %02x cannot give the key yet", answer[1])
                threading.Event().wait(self.pause_s)
                continue
            self.bus.send(lock_telegram(LOCK_LOST, TO_ALL, frm=self.own))
            threading.Event().wait(self.pause_s)
        self.bus.send(lock_telegram(LOCK_NEW_MANAGER, TO_ALL, frm=self.own))
        log.warning("lock: nobody answered %d requests for the key; it is ours now", self.rounds)
        self._take("made")
        return True

    def _answer(self) -> Optional[Tuple[int, int]]:
        try:
            return self._answers.get(timeout=self.answer_s)
        except queue.Empty:
            return None

    def _take(self, how: str) -> None:
        with self._lock:
            self.held = True
        log.info("lock: the key is ours (%s)", how)

    @contextlib.contextmanager
    def holding(self) -> Iterator[None]:
        """The key for the length of a change: asked for first, and kept from
        anyone who asks until the change is over."""
        with self._lock:
            self._using += 1
        try:
            self.acquire()
            yield
        finally:
            with self._lock:
                self._using -= 1


__all__ = ["LinkLock"]
