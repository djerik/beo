"""Enrolling against a leader that keeps the document the way the real one
was seen to: an insert adds and changes fields and never takes any away,
the leader adds fields of its own, and an insert that puts something under
a node stored as empty is refused whole ("No such node")."""
from __future__ import annotations

import golden_identities as pinned
import pytest

from beo.networklink import configuration
from beo.networklink.sources import SOURCES
from beo.product.identity import ProductIdentity

IDENT = ProductIdentity.from_jid(pinned.OUR_JID, "Synthetic 9000", "00:00:5e:00:53:01")
ACCEPTED = "<iq type='result'><Insert><accepted>1</accepted></Insert></iq>"
REFUSED = ("<iq type='error'><error type='cancel'><text>No such node (%s)</text></error></iq>")
EMPTY = "^emptyValue"


class MergingLeader:
    """The document as leaves, by path, in the order they were first written."""

    OWN_FIELDS = {"NetworkId#1": "7", "SoftwareUpdate#1/Enabled#1": "true"}

    def __init__(self):
        self.leaves: dict = {}
        self.inserts = 0

    # --- the document as the leader answers a subscription
    def document(self) -> str:
        tree: dict = {}
        for path, value in self.leaves.items():
            node = tree
            parts = path.split("/")
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = value

        def render(node) -> str:
            return "".join('<item name="%s"><data>%s</data></item>' % (k, v) if isinstance(v, str)
                           else '<item name="%s">%s</item>' % (k, render(v)) for k, v in node.items())
        return ("<Subscribe><config>%s</config><deleted></deleted><version>1</version></Subscribe>"
                % render(tree))

    # --- an insert, applied leaf by leaf, all or nothing
    def insert(self, body: str) -> str:
        self.inserts += 1
        kept = dict(self.leaves)
        entries = set()
        for path, value in configuration.leaves(body.split("<config>", 1)[1]).items():
            parts = path.split("/")
            entries.add("/".join(parts[:2]))
            for i in range(1, len(parts) - 1):
                empty = "/".join(parts[:i + 1] + [EMPTY])
                if empty in kept and parts[-1] != EMPTY:
                    return REFUSED % ".".join(parts)
            kept[path] = value
        for entry in entries:
            for field, value in self.OWN_FIELDS.items():
                kept.setdefault("%s/%s" % (entry, field), value)
        self.leaves = kept
        return ACCEPTED

    def session(self, ident, ip, peer_jid=None, name=""):
        leader = self

        class S:
            def open(self):
                return self

            def request(self, body, timeout=8):
                return leader.insert(body) if body.startswith("<Insert") else leader.document()

            def close(self):
                pass
        return S()

    def sources(self) -> set:
        prefix = "Devices#1/%s/Sources#1/" % configuration.key(pinned.OUR_JID)
        return {p[len(prefix):].split("/")[0] for p in self.leaves if p.startswith(prefix)}


def enrol(leader, sources, monkeypatch):
    monkeypatch.setattr(configuration.time, "sleep", lambda s: None)
    entry = configuration.device_entry(IDENT, sources)
    return configuration.ensure_enrolled(IDENT, entry, leader=lambda: ("203.0.113.10", pinned.PEER_JID),
                                         session_factory=leader.session)


RADIO_OF_OUR_OWN = SOURCES["beoradio"].named("Internet radio")


def test_an_entry_sent_once_is_left_alone_at_every_start_after(monkeypatch):
    leader = MergingLeader()
    assert enrol(leader, [SOURCES["CD"], SOURCES["RADIO"]], monkeypatch) == configuration.ENROLLED
    for _ in range(3):
        assert enrol(leader, [SOURCES["CD"], SOURCES["RADIO"]], monkeypatch) == configuration.PRESENT
    assert leader.inserts == 1


def test_sources_switched_off_stay_with_the_leader_and_are_not_sent_again_for(monkeypatch):
    """An insert never takes a source away: fewer sources is nothing to send."""
    leader = MergingLeader()
    everything = [SOURCES[k] for k in ("CD", "RADIO", "AUX_A", "TV", "DTV")]
    assert enrol(leader, everything, monkeypatch) == configuration.ENROLLED
    assert enrol(leader, [SOURCES["CD"], SOURCES["RADIO"]], monkeypatch) == configuration.PRESENT
    assert {"TV", "DTV", "AUX_A"} <= leader.sources() and leader.inserts == 1


def test_an_own_radio_beside_the_machine_s_radio_is_taken_by_the_leader(monkeypatch):
    leader = MergingLeader()
    assert enrol(leader, [SOURCES["CD"], SOURCES["RADIO"]], monkeypatch) == configuration.ENROLLED
    mine = [SOURCES["CD"], SOURCES["RADIO"], RADIO_OF_OUR_OWN]
    assert enrol(leader, mine, monkeypatch) == configuration.REWRITTEN
    assert enrol(leader, mine, monkeypatch) == configuration.PRESENT
    assert {"CD", "RADIO", "beoradio"} <= leader.sources()


def test_the_two_radios_under_one_item_are_refused_whole(monkeypatch):
    """The form that was refused: the machine's RADIO stored with no remote
    keys, and B&O Radio, which has some, written under the same item."""
    monkeypatch.setattr(configuration, "_slots", lambda sources: [(s, s.beocore_identifier) for s in sources])
    leader = MergingLeader()
    assert enrol(leader, [SOURCES["CD"], SOURCES["RADIO"]], monkeypatch) == configuration.ENROLLED
    before = dict(leader.leaves)
    mine = [SOURCES["CD"], SOURCES["RADIO"], RADIO_OF_OUR_OWN]
    assert enrol(leader, mine, monkeypatch) == configuration.REFUSED
    assert leader.leaves == before


def test_a_renamed_source_is_sent_again(monkeypatch):
    leader = MergingLeader()
    assert enrol(leader, [SOURCES["CD"]], monkeypatch) == configuration.ENROLLED
    assert enrol(leader, [SOURCES["CD"].named("Discs")], monkeypatch) == configuration.REWRITTEN
    assert enrol(leader, [SOURCES["CD"].named("Discs")], monkeypatch) == configuration.PRESENT
