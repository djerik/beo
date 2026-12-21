"""Finding the link rooms on the bus, and switching one on."""
from __future__ import annotations

import pytest

from beo.masterlink.codec import Telegram
from beo.masterlink.roles.link_rooms import LinkRooms, presence_question


def answer(frm, cls):
    """A presence answer to the source center, with the class after the flag."""
    return Telegram.build(0xC2, frm, 0x14, 0x04, bytes([cls, 0x01]), flag=0x04)


def test_every_address_is_asked_and_who_answers_is_kept(fake_bus):
    bus, tr = fake_bus
    present = {0x06: 0x08, 0x02: 0x01}
    tr.responder = lambda sent: ([answer(sent.to, present[sent.to])]
                                 if sent.payload_type == 0x04 and sent.to in present else [])
    rooms = LinkRooms(bus, gap_s=0, wait_s=0.2)
    found = rooms.search(range(0x01, 0x09))
    assert [(r["address"], r["kind"]) for r in found] == [(0x02, "audio master"), (0x06, "link room")]
    assert [t.to for t in tr.sent] == [0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08]
    assert not rooms.searching


def test_the_presence_question_is_sent_as_it_was_seen():
    assert presence_question(0x06).raw.hex() == "06c2010b0000000403040201" + "e2" + "00"


def test_a_room_is_switched_on_with_the_sources_key_from_the_gateway(fake_bus):
    bus, tr = fake_bus
    LinkRooms(bus).switch_on(0x06, "N.MUSIC")
    assert tr.sent[-1].body.hex() == "06f0010a0000002005020001000094"
    for address, source in ((0x06, "TV"), (0xC1, "CD"), (0x00, "CD")):
        with pytest.raises(ValueError):
            LinkRooms(bus).switch_on(address, source)
