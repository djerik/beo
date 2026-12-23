"""What can sit behind the product.

A machine is two descriptions that have to agree: the one the bridge speaks
to it on the bus by, and the profile that tells the app what it is. They are
chosen together, by one name, because choosing them apart lets the app draw
six discs in front of a machine that has none.

Only a machine with discs to choose between, with CD on, is shown as a disc
player. Any other is shown as a product with the machine's sources in its
menu: a machine with one disc has CD there, beside the rest.

With no machine the product is a plain speaker: it appears in the app, answers
everything, and has nothing to play.

A music system from before Master Link is on Datalink instead, on the
interface's own socket, and has the bus to itself.

A bus has room for one audio master, one video master and any number of link
rooms. The machine behind the product is one of the masters; a television
beside it adds its sources to the product's, and a link room is known to be
there and left to the master it listens to.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Callable, Dict, Optional, Tuple

from beo.mozart import facade
from beo.mozart.profile import MozartType, ProductProfile
from beo.networklink.sources import SOURCES, STANDARD_SOURCES, SourceDescriptor

log = logging.getLogger("beo-adapter.machine")

NONE = "none"

AUDIO, VIDEO, LINK_ROOM = "audio master", "video master", "link room"


@dataclass(frozen=True)
class Machine:
    """One classic product this adapter can drive.

    `verified` says whether it has been run against the real machine. Which
    sources it has is said once, by its music system; the list other products
    are given and the app's menu are both read from there. The imports are
    deferred so that a product with nothing behind it never loads a bus
    library it has no use for.
    """

    key: str
    description: str
    verified: bool
    # None for a link room: it has no sources of its own on the bus.
    _load: Optional[Callable[[], Tuple[object, type]]]
    # What the owner has said about the sources: which slots are on, None
    # leaving it to the music system, and the names given to any of them.
    on: Optional[Tuple[str, ...]] = None
    names: Tuple[Tuple[str, str], ...] = ()
    # The other products on the bus beside this one.
    others: Tuple["Machine", ...] = ()
    # The wire it is on: Master Link, or Datalink '86.
    wire: str = "ml"

    @property
    def music_system(self):
        return self._load()[0] if self._load is not None else None

    @property
    def role(self) -> str:
        """What the machine is on the bus, read from where its sources are."""
        if self._load is None:
            return LINK_ROOM
        from beo.masterlink.codec import VIDEO_MASTER
        return VIDEO if self.music_system.main.address == VIDEO_MASTER else AUDIO

    @property
    def masters(self) -> Tuple["Machine", ...]:
        """This machine and the masters beside it, whose sources the product shows."""
        return (self,) + tuple(m for m in self.others if m.role != LINK_ROOM)

    def beside(self, others: Tuple["Machine", ...]) -> "Machine":
        """This machine with others on the bus beside it. Raises ValueError for
        a bus no product could be on: two masters of a kind."""
        if others and self.wire != "ml":
            raise ValueError("%s is on Datalink, which has no room for others" % self.key)
        taken = {self.role: self.key}
        for m in others:
            if m.key == self.key:
                raise ValueError("%s is on the bus once" % m.key)
            if m.role != LINK_ROOM and m.role in taken:
                raise ValueError("%s and %s cannot both be the %s"
                                 % (taken[m.role], m.key, m.role))
            taken.setdefault(m.role, m.key)
        return replace(self, others=tuple(others))

    @property
    def offered(self) -> tuple:
        """Every source the product can be set to show, the main one first,
        master by master: its own, those it has when something is plugged
        in, and then the rest a master of its kind can have."""
        from beo.masterlink.profiles import AUDIO_SOURCES, NETWORK_SOURCES, VIDEO_SOURCES
        out, keys = [], set()
        for m in self.masters:
            ms = m.music_system
            kind = (VIDEO_SOURCES if m.role == VIDEO else AUDIO_SOURCES if m.wire != "ml"
                    else AUDIO_SOURCES + NETWORK_SOURCES)
            for s in tuple(ms.sources) + tuple(ms.extra) + kind:
                if s.key not in keys:
                    out.append(s)
                    keys.add(s.key)
        return tuple(out)

    @property
    def default_slots(self) -> Tuple[str, ...]:
        """The slots that are on when the owner has said nothing: each
        master's own."""
        return tuple(s.key for m in self.masters for s in m.music_system.sources)

    @property
    def slots(self) -> Tuple[str, ...]:
        """The slots of the sources the product shows, in the machine's order.
        The first is the one the machine is woken on when nothing says which."""
        on = self.default_slots if self.on is None else self.on
        return tuple(s.key for s in self.offered if s.key in on)

    @property
    def shows_discs(self) -> bool:
        """Whether the app is shown the machine's discs: a machine with discs
        to choose between, with CD on. Any other is shown its sources as a
        menu, CD among them."""
        return self.music_system.discs is not None and "CD" in self.slots

    def name_of(self, slot: str) -> Optional[str]:
        """The name the owner gave the source in this slot, if any."""
        return dict(self.names).get(slot)

    def configured(self, text: str) -> "Machine":
        """The same machine as BEO_SOURCES describes it."""
        toggles, names = parse_sources(text, self.offered)
        on = [k for k in self.default_slots if toggles.get(k, True)]
        on += [s.key for s in self.offered if toggles.get(s.key) and s.key not in on]
        if not on:
            raise ValueError("every source is switched off")
        return replace(self, on=tuple(on), names=tuple(names.items()))

    def with_source_center(self, ours: bool) -> "Machine":
        """The same machine when the product is the Source Center: N.MUSIC and
        N.RADIO are then what it puts on the bus itself, and not sources of
        the machine's to show."""
        if not ours:
            return self
        slots = tuple(k for k in self.slots if k not in ("N_MUSIC", "N_RADIO"))
        if slots == self.slots:
            return self
        log.warning("N.MUSIC and N.RADIO are not shown as sources of the machine while this "
                    "product is the Source Center; switch it off to take them from another")
        return replace(self, on=slots or (self.offered[0].key,))

    @property
    def sources(self) -> Tuple[SourceDescriptor, ...]:
        """What the product lists to other products: the machine's sources,
        under the names the owner gave them."""
        out = []
        for slot in self.slots:
            name = self.name_of(slot)
            out.append(SOURCES[slot] if name is None else SOURCES[slot].named(name))
        return tuple(out)

    @property
    def bus_profile(self):
        """The music system with the sources that are on, as the bus side
        selects and recognises them."""
        by_key = {s.key: s for s in self.offered}
        return replace(self.music_system, sources=tuple(by_key[k] for k in self.slots))

    def bridge(self, port: str, *, datalink=None, **options) -> facade.MlBackend:
        """The bus side, not yet started."""
        if self.wire == "dl86":
            from .dl_system import DatalinkSystem
            return DatalinkSystem(self.bus_profile, datalink)
        from .ml_bridge import MlBridge
        return MlBridge(self.bus_profile, port, **options)

    def profile(self, mozart: Optional[MozartType] = None) -> ProductProfile:
        """What the app sees in front of this machine: the disc player, or a
        product with the machine's sources in its menu. The two are told
        apart by their item number, so the app takes a change from one to
        the other for another product."""
        if self.shows_discs:
            return self._load()[1](mozart, sources=self.slots, names=dict(self.names))
        from .classics_adapter_profile import plain_sources
        profile = ProductProfile(mozart)
        profile.plain_sources = plain_sources(self.slots, dict(self.names))
        return profile


def parse_sources(text: str, offered) -> Tuple[Dict[str, bool], Dict[str, str]]:
    """BEO_SOURCES: what differs from the machine's own choice, comma by
    comma: +A.AUX switches a source on, -RADIO off, and A.AUX=Record player
    names it. A source is named by its slot or by what the remote calls it.
    Returns (on or off by slot, name by slot); raises ValueError on a source
    there is none of."""
    by_name = {}
    for s in offered:
        by_name[s.key.upper()] = s.key
        by_name[s.name.upper()] = s.key
    toggles: Dict[str, bool] = {}
    names: Dict[str, str] = {}
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            word, name = (x.strip() for x in part.split("=", 1))
        else:
            word, name = part, None
        sign = word[:1] if word[:1] in "+-" else ""
        slot = by_name.get(word[len(sign):].strip().upper())
        if slot is None:
            raise ValueError("no source called %r; one of: %s"
                             % (word, ", ".join(s.name for s in offered)))
        if sign:
            toggles[slot] = sign == "+"
        if name:
            names[slot] = name
    return toggles, names


def _disc_player(key: str) -> Callable[[], Tuple[object, type]]:
    """A music system by its key, with the one disc player the app can draw."""
    def load() -> Tuple[object, type]:
        from beo.masterlink.profiles import PROFILES
        from .classics_adapter_profile import ClassicsAdapterProfile
        return PROFILES[key], ClassicsAdapterProfile
    return load


MACHINES: Dict[str, Machine] = {m.key: m for m in [
    Machine("bs9000", "BeoSound 9000 on Master Link", True, _disc_player("bs9000")),
    Machine("bs3000", "BeoSound 3000 on Master Link", False, _disc_player("bs3000")),
    Machine("bs3200", "BeoSound 3200 on Master Link", False, _disc_player("bs3200")),
    Machine("bs4", "BeoSound 4 on Master Link", False, _disc_player("bs4")),
    Machine("bc2", "BeoCenter 2 on Master Link", False, _disc_player("bc2")),
    Machine("beovision", "BeoVision on Master Link, as the video master", False,
            _disc_player("beovision")),
    Machine("beosystem", "A music system on Datalink: a BeoSystem or BeoCenter from before "
            "Master Link", False, _disc_player("beosystem"), wire="dl86"),
]}

# What can be on the bus beside the machine behind the product.
BESIDE: Dict[str, Machine] = {m.key: m for m in [
    MACHINES["beovision"],
    Machine("linkroom", "A link room: a BeoLab 3500, BeoLink Active or Passive", False, None),
]}
# What a product beside the machine was called before.
BESIDE_ALIASES = {"beolab3500": "linkroom"}


def machine_named(key: Optional[str]) -> Optional[Machine]:
    """The machine for a configuration value, or None for a plain speaker."""
    k = (key or NONE).strip().lower()
    if k in (NONE, "no", "off", ""):
        return None
    try:
        return MACHINES[k]
    except KeyError:
        raise ValueError("unknown machine %r; known: %s, or %s"
                         % (key, ", ".join(sorted(MACHINES)), NONE)) from None


def beside_named(text: Optional[str]) -> Tuple[Machine, ...]:
    """BEO_BESIDE: the products on the bus beside the machine, comma by comma."""
    out = []
    for word in (text or "").split(","):
        k = word.strip().lower()
        k = BESIDE_ALIASES.get(k, k)
        if not k:
            continue
        if k not in BESIDE:
            raise ValueError("nothing called %r can be beside the machine; one of: %s"
                             % (word.strip(), ", ".join(BESIDE)))
        if k not in [m.key for m in out]:
            out.append(BESIDE[k])
    return tuple(out)


def on_the_bus(machine_key: Optional[str], beside_text: Optional[str] = ""
               ) -> Tuple[Optional[Machine], Tuple[Machine, ...]]:
    """The machine behind the product with what is beside it, and any link
    rooms left with no master to listen to. With no machine named, a master
    beside it is the one behind the product."""
    machine = machine_named(machine_key)
    others = beside_named(beside_text)
    if machine is None:
        masters = [m for m in others if m.role != LINK_ROOM]
        if not masters:
            return None, others
        machine, others = masters[0], tuple(m for m in others if m is not masters[0])
    return machine.beside(others), ()


def profile_for(machine: Optional[Machine], mozart: Optional[MozartType] = None) -> ProductProfile:
    """The machine's own profile, or a plain speaker when there is none."""
    return machine.profile(mozart) if machine is not None else ProductProfile(mozart)


def sources_for(machine: Optional[Machine]) -> Tuple[SourceDescriptor, ...]:
    """What the product lists to other products: the machine's sources, or a
    networked product's own when there is none."""
    return machine.sources if machine is not None else STANDARD_SOURCES


class NoMachine(facade.MlBackend):
    """Nothing on the other side: every command is logged and goes nowhere."""

    answers = False

    def press(self, key):
        log.info("(no machine) press %s", key)

    def wake(self):
        log.info("(no machine) wake")

    def select_disc(self, n):
        log.info("(no machine) select_disc %s", n)

    def goto_track(self, n):
        log.info("(no machine) goto_track %s", n)

    def select_source(self, name):
        log.info("(no machine) select_source %s", name)

    def request_audio(self):
        return False


__all__ = ["AUDIO", "BESIDE", "LINK_ROOM", "MACHINES", "Machine", "NONE", "NoMachine", "VIDEO",
           "beside_named", "machine_named", "on_the_bus", "parse_sources", "profile_for",
           "sources_for"]
