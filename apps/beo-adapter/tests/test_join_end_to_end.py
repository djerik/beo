"""Two products join each other over real sessions on the loopback.

Every other join test stands one side in for a fake. Here both sides are the
application's own: the product that plays has its source side and the port
other products open sessions to, and the product that listens has its
listener side. The stream is a tone over real FPS datagrams. Only the sound
card and the mDNS announcements are left out.

Both ways a group is made are run:

  a source expands to a listener: it opens the session and asks
  a listener joins a source itself: it opens the session, asks what plays
  there, and asks for it
"""
from __future__ import annotations

import time

import pytest

from beo.mozart import facade
from beo.networklink.audio import ToneSource
from beo.networklink.beocore import Server
from beo.networklink.discovery import Peer
from beo.networklink.fps import MonotonicClock
from beo_adapter import listening
from beo_adapter.listening import BeolinkIn
from beo_adapter.streaming import BeolinkOut

LOOPBACK = "127.0.0.1"
PLAYS = "3150.1454530.99000100@products.bang-olufsen.com"
LISTENS = "3150.1454530.99000101@products.bang-olufsen.com"


def directory_entry(jid, name):
    return {"jid": jid, "friendlyName": name, "ipAddress": LOOPBACK,
            "productType": "CA17", "audioTransport": "wireless"}


class Product:
    """One product as the service runs it, without a sound card."""

    def __init__(self, jid, name, others):
        self.jid, self.name = jid, name
        self.out = BeolinkOut(jid, name, others, device="tone:440", clock=MonotonicClock())
        self.inn = BeolinkIn(self.out.ident, self.out.role.catalog, source=self.out)
        self.inn.server = Server(self.out.ident, self.inn._serve, port=0, bind=LOOPBACK).open()
        self.port = self.inn.server._sock.getsockname()[1]

    def calls(self, other):
        """Open sessions to the other product's port, as both sides do."""
        self.out.role.xmpp_port = other.port
        self.inn.role.xmpp_port = other.port

    def close(self):
        self.inn.role.leave()
        for peer in list(self.out.role.listeners()):
            self.out.role.unexpand(peer)
        self.inn.server.close()


@pytest.fixture
def pair(monkeypatch, tmp_path):
    monkeypatch.setattr(listening, "own_ip", lambda: LOOPBACK)
    monkeypatch.setattr(listening, "LAST_LISTENED_FILE", str(tmp_path / "last-listened"))
    entries = [directory_entry(PLAYS, "Plays"), directory_entry(LISTENS, "Listens")]
    facade.set_peers_provider(lambda: entries)
    monkeypatch.setattr(facade, "_ml", None)
    monkeypatch.setattr(facade, "_power", {"value": "on"})
    monkeypatch.setitem(facade._active, "state", "started")
    monkeypatch.setitem(facade._active, "source", None)
    monkeypatch.setitem(facade._active, "cd", 1)
    monkeypatch.setitem(facade._active, "track", 1)
    plays = Product(PLAYS, "Plays", entries)
    listens = Product(LISTENS, "Listens", entries)
    plays.calls(listens)
    listens.calls(plays)
    monkeypatch.setattr(facade, "_beolink_in", listens.inn)
    yield plays, listens
    listens.close()
    plays.close()
    facade.set_peers_provider(None)


def wait_for(check, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return False


def listening_to(product):
    cur = product.inn.role.current
    return cur.source_jid if cur is not None and cur.playing.is_set() else None


def datagrams(product):
    cur = product.inn.role.current
    return cur.receiver.stats()["datagrams"] if cur is not None and cur.receiver else 0


def test_a_source_expands_to_a_listener_and_the_listener_hears_it(pair):
    plays, listens = pair
    peer = Peer(jid=LISTENS, ip=LOOPBACK, name="Listens", product_type="CA17")
    joined = plays.out.role.expand(peer, plays.out.source(), ToneSource(plays.out.fmt, 440.0, 0.0))
    assert joined is not None
    assert wait_for(lambda: listening_to(listens) is not None)
    assert [p.jid for p in plays.out.role.listeners()] == [LISTENS]
    assert wait_for(lambda: datagrams(listens) > 0)


def test_a_listener_joins_a_source_itself_and_hears_it(pair):
    plays, listens = pair
    assert listens.inn.role.join(LOOPBACK, PLAYS)
    assert wait_for(lambda: listening_to(listens) is not None)
    assert PLAYS.split("@")[0] in listening_to(listens)
    assert wait_for(lambda: [p.jid for p in plays.out.role.listeners()] == [LISTENS])
    assert wait_for(lambda: datagrams(listens) > 0)
    # The listener names the product it hears as its leader.
    assert facade.audio_leader()["jid"].split("@")[0] == PLAYS.split("@")[0]


def test_a_listener_finds_nothing_to_join_where_nothing_plays(pair, monkeypatch):
    plays, listens = pair
    monkeypatch.setattr(facade, "_power", {"value": "standby"})
    monkeypatch.setitem(facade._active, "state", "idle")
    assert not listens.inn.role.join(LOOPBACK, PLAYS)
    assert plays.out.role.listeners() == []
