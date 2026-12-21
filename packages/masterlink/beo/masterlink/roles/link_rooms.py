"""Find the link rooms on the bus, and switch one on to a source.

A link room is a product that plays what a master sends it, a speaker such as
a BeoLab 3500 among them. It has an address of its own below the masters',
which no setting shows. It is found by asking every address whether anybody
is there: a product answers the presence question with its class, and a link
room's class is 0x08 where the masters' are 0x01 and 0x02.

It is switched on the way a gateway does it: a remote key sent from the
gateway's address straight to the room. A room that hears a source key comes
on and asks its master for the source, as when its own remote is used.

Neither has been tried against a link room here. The presence question is
sent as it was seen sent, with a length that counts the flag; the class is
read as the first byte after the flag.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Dict, Iterable, List

from ..bus import MlBus
from ..codec import Beo4, DEST_AUDIO, RESP, SOURCE_CENTER, Telegram

log = logging.getLogger("beo.masterlink.link_rooms")

PL_PRESENCE = 0x04
GATEWAY = 0xF0
CLASSES = {0x01: "audio master", 0x02: "video master", 0x08: "link room"}

# The keys a room can be switched on with, by the name the remote gives them.
KEYS = {"N.MUSIC": Beo4.N_MUSIC, "N.RADIO": Beo4.N_RADIO, "CD": Beo4.CD, "RADIO": Beo4.RADIO}


def presence_question(to: int, frm: int = SOURCE_CENTER) -> Telegram:
    """Whether anybody is at this address."""
    return Telegram.from_body_hex("%02x%02x010b0000000403040201" % (to, frm))


class LinkRooms:
    """What answered at which address, and the key that switches a room on."""

    def __init__(self, bus: MlBus, *, frm: int = SOURCE_CENTER, gap_s: float = 0.12,
                 wait_s: float = 1.0):
        self.bus, self.frm, self.gap_s, self.wait_s = bus, frm, gap_s, wait_s
        self.found: Dict[int, dict] = {}
        self.searching = False
        self._lock = threading.Lock()

    def _heard(self, tg: Telegram) -> None:
        if tg.payload_type != PL_PRESENCE or tg.typ != RESP or tg.to != self.frm:
            return
        payload = tg.payload
        cls = payload[0] if payload else None
        self.found[tg.frm] = {"address": tg.frm, "kind": CLASSES.get(cls, "unknown"),
                              "telegram": tg.hex}
        log.info("presence: %02x answered as %s (%s)", tg.frm, CLASSES.get(cls, "?"), tg.hex)

    def search(self, addresses: Iterable[int] = range(0x01, 0x80)) -> List[dict]:
        """Ask every address in turn, a little apart, since a room that is
        asked again before it has answered loses the first answer. Blocking."""
        with self._lock:
            if self.searching:
                return self.rooms()
            self.searching = True
        self.found = {}
        self.bus.subscribe(self._heard)
        try:
            for a in addresses:
                if a == self.frm:
                    continue
                self.bus.send(presence_question(a, self.frm))
                time.sleep(self.gap_s)
            time.sleep(self.wait_s)
        finally:
            self.bus.unsubscribe(self._heard)
            self.searching = False
        log.info("search for link rooms: %d answered", len(self.found))
        return self.rooms()

    def rooms(self) -> List[dict]:
        return [self.found[a] for a in sorted(self.found)]

    def switch_on(self, address: int, source: str = "N.MUSIC") -> None:
        """The source's key, sent to the room from the gateway's address."""
        key = KEYS.get(source)
        if key is None:
            raise ValueError("a room is switched on to one of %s" % ", ".join(KEYS))
        if not 0x01 <= address <= 0x7F:
            raise ValueError("a link room's address is 0x01 to 0x7f")
        log.warning("switching the link room at %02x on to %s", address, source)
        self.bus.press(key, source=0x00, frm=GATEWAY, to=address, dest=DEST_AUDIO, gap_s=0)


__all__ = ["CLASSES", "GATEWAY", "KEYS", "LinkRooms", "presence_question"]
