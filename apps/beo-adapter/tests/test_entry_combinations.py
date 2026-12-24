"""The product's entry in the network's configuration, for every machine with
every source of its own on, as the service builds it: the leader takes two
items of one name for one node and refuses the whole entry when they differ."""
from __future__ import annotations

import re
from dataclasses import replace

import pytest

from beo.networklink import configuration
from beo.networklink.sources import Catalog
from beo.product.identity import ProductIdentity
from beo_adapter import own_sources
from beo_adapter.listening import BeolinkIn
from beo_adapter.machines import MACHINES
from beo_adapter.main import offered_sources

IDENT = ProductIdentity.from_jid("3150.1454530.90000001", "Synthetic", "00:00:5E:00:53:01")

OWN_SETS = {
    "none": {},
    "radio": {own_sources.RADIO: own_sources.OwnSource(own_sources.RADIO, "Internet radio")},
    "both": {own_sources.LINEIN: own_sources.OwnSource(own_sources.LINEIN, "Record player"),
             own_sources.RADIO: own_sources.OwnSource(own_sources.RADIO, "Internet radio")},
}


def siblings_repeated(xml: str) -> list:
    """Item names that occur twice among the children of one item."""
    stack, seen, repeated = [], [set()], []
    for m in re.finditer(r'<item name="([^"]+)">|</item>', xml):
        if m.group(0) == "</item>":
            stack.pop()
            seen.pop()
            continue
        name = m.group(1)
        if name in seen[-1]:
            repeated.append("/".join(stack + [name]))
        seen[-1].add(name)
        stack.append(name)
        seen.append(set())
    return repeated


def entry_for(machine, own) -> str:
    """The entry as the service writes it: what it offers, of that what a
    listener can play, under the names the owner gave."""
    offered = offered_sources(machine, own)
    return configuration.device_entry(IDENT, BeolinkIn(IDENT, Catalog(offered), machine=None).offered)


@pytest.mark.parametrize("own", sorted(OWN_SETS))
@pytest.mark.parametrize("key", sorted(MACHINES))
def test_every_machine_with_every_own_source_writes_an_entry_of_distinct_items(key, own):
    machine = MACHINES[key]
    everything = replace(machine, on=tuple(s.key for s in machine.offered))
    for m in (machine, everything):
        e = entry_for(m, OWN_SETS[own])
        assert siblings_repeated(e) == [], key
        assert e.count("<item") == e.count("</item>")


def test_without_a_machine_the_own_sources_are_offered_once_each():
    e = entry_for(None, OWN_SETS["both"])
    assert siblings_repeated(e) == []
    assert "Internet radio" in e and "Record player" in e
