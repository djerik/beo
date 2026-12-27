"""The product's own sources: an input of its own and internet radio.

Beside the machine's sources the product can have two of its own: Line-In,
the sound on one of the Pi's inputs, a record player on a DIN socket say, and
Radio, the stations the owner keeps. They are listed to the app and the
other products as any source is, and played to them from the product.

Each can also be played into the machine, by a key on the bus that is free
to take:

    N.MUSIC, N.RADIO  the product is the Source Center: the machine is woken
                      on the key, and the sound goes in on the audio pairs
    A.AUX, A.MEM      an output of the Pi is wired to the machine's aux
                      socket: the machine is brought to the key, and plays
                      what comes in there as its own
    none              the other products only

The machine asking for that key by itself, from its own remote or for a link
room, starts the source. Which of them is set up is kept in
/etc/beo/own-sources.json, which the product's page writes.

A record player on the Datalink socket is Line-In with a wire of its own:
choosing Line-In starts the record, the arrows move between tracks, pause
and standby stop it, and the record player started by hand starts Line-In.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Dict, List, Optional

from beo.mozart import facade
from beo.mozart.profile import PlainSource
from beo.networklink.sources import SOURCES

log = logging.getLogger("beo-adapter.own")

OWN_FILE = os.environ.get("BEO_OWN_SOURCES_FILE", "/etc/beo/own-sources.json")

LINEIN, RADIO = "linein", "beoradio"
# What the app's menu lists them under, and the name they start with.
ITEMS = {LINEIN: ("b0000000-0000-4000-8000-00000000000f", "Line-In"),
         RADIO: ("b0000000-0000-4000-8000-000000000010", "Internet radio")}
# The type the app is told while they play: the radio is a live stream.
KINDS = {LINEIN: "lineIn", RADIO: "netRadio"}
NONE = "none"
ROUTES = (NONE, "N.MUSIC", "N.RADIO", "A.AUX", "A.MEM")
CENTER_ROUTES = ("N.MUSIC", "N.RADIO")
AUX_ROUTES = ("A.AUX", "A.MEM")


@dataclass(frozen=True)
class OwnSource:
    """One source of the product's own: what it is called, where its sound
    comes from (a card for Line-In; a station for Radio), and the key it is
    played into the machine on."""

    slot: str
    name: str
    input: str = ""
    bus: str = NONE


def read_own(path: Optional[str] = None) -> Dict[str, OwnSource]:
    """The sources set up, by slot; none when nothing is."""
    path = path or OWN_FILE
    try:
        with open(path, encoding="utf-8") as f:
            kept = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("the product's own sources in %s could not be read: %s", path, e)
        return {}
    out = {}
    for slot in ITEMS:
        s = kept.get(slot)
        if not isinstance(s, dict) or not s.get("on"):
            continue
        bus = str(s.get("bus") or NONE)
        out[slot] = OwnSource(slot, str(s.get("name") or ITEMS[slot][1])[:24],
                              str(s.get("input") or ""), bus if bus in ROUTES else NONE)
    return out


def own_rows(path: Optional[str] = None) -> dict:
    """What the page shows: each own source, on or not."""
    path = path or OWN_FILE
    try:
        with open(path, encoding="utf-8") as f:
            kept = json.load(f)
    except (OSError, ValueError):
        kept = {}
    rows = {}
    for slot, (_, name) in ITEMS.items():
        s = kept.get(slot) if isinstance(kept.get(slot), dict) else {}
        rows[slot] = {"on": bool(s.get("on")), "name": s.get("name") or "",
                      "input": s.get("input") or "", "bus": s.get("bus") or NONE, "usual": name}
    return rows


def check(rows: dict, *, inputs: List[str], aux_outputs: List[str], center: bool) -> dict:
    """The rows the page sent, as they are kept; raises ValueError on what
    cannot be. Two sources on one key would take it from each other."""
    out, taken = {}, {}
    for slot, usual in ITEMS.items():
        r = rows.get(slot) or {}
        on, name = bool(r.get("on")), str(r.get("name") or "").strip()
        bus, device = str(r.get("bus") or NONE), str(r.get("input") or "").strip()
        if name and (len(name) > 24 or any(c in name for c in "\n\r\"\\")):
            raise ValueError("the name of %s must be 1 to 24 plain characters" % usual[1])
        if bus not in ROUTES:
            raise ValueError("%s cannot be played into the machine on %s" % (usual[1], bus))
        if on and slot == LINEIN and device.split("|")[0].strip() not in inputs:
            raise ValueError("Line-In needs one of the Pi's inputs")
        if on and bus in CENTER_ROUTES and not center:
            raise ValueError("%s on %s needs the product to be the Source Center" % (usual[1], bus))
        if on and bus in AUX_ROUTES and not aux_outputs:
            raise ValueError("%s on %s needs an output wired to the machine's aux socket"
                             % (usual[1], bus))
        if on and bus != NONE:
            if bus in taken:
                raise ValueError("%s and %s cannot both be on %s" % (taken[bus], usual[1], bus))
            taken[bus] = usual[1]
        out[slot] = {"on": on, "name": name, "input": device, "bus": bus}
    return out


def write_own(rows: dict, path: Optional[str] = None) -> None:
    path = path or OWN_FILE
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=1)
    os.replace(path + ".new", path)


def plain_sources(own: Dict[str, OwnSource]) -> tuple:
    """The own sources as items of the app's menu."""
    return tuple(PlainSource(s.slot, ITEMS[s.slot][0], s.name, KINDS[s.slot]) for s in own.values())


def descriptors(own: Dict[str, OwnSource]) -> tuple:
    """The own sources as the other products are offered them: Line-In and B&O
    Radio, which every product knows how to play."""
    return tuple(SOURCES[s.slot].named(s.name) for s in own.values())


class OwnSources:
    """The bus side with the product's own sources in front of it.

    Choosing one of them plays it; choosing anything else, or standby, stops
    it and goes on to the machine. Everything else is the machine's."""

    FEED = "own-into-machine"

    def __init__(self, inner, own: Dict[str, OwnSource], *, stations=None,
                 playback_device: str = "hw:0,0", aux_device: str = "", playback=None,
                 datalink=None):
        self.inner, self.own, self.stations = inner, dict(own), stations
        # A record player on Datalink, which Line-In is the sound of.
        self.record_player = None
        if datalink is not None and datalink.kind == "dl80" and LINEIN in self.own:
            self.record_player = datalink
            datalink.listeners.append(self._record_player_said)
        self.playback_device, self.aux_device = playback_device, aux_device
        if playback is None:
            from beo.networklink.audio import AlsaPlayback
            playback = AlsaPlayback
        self.make_playback = playback
        # The product's sound, set once the stream to the other products exists.
        self.capture = None
        self.active: Optional[str] = None
        self.paused = False
        self._feed = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        # Whoever else is told when the machine asks for N.MUSIC or N.RADIO:
        # what the product listens to, when no own source is on the key.
        self._asked_next = None
        if hasattr(inner, "on_network_source_asked"):
            inner.on_network_source_asked = self._asked
        facade.own_bus_source = self._machine_went_to
        facade.own_unrouted = self._unrouted
        if stations is not None:
            stations.on_change = self._station_changed
        threading.Thread(target=self._watch, daemon=True, name="own-sources").start()

    def __getattr__(self, name):
        return getattr(self.inner, name)

    @property
    def answers(self):
        """An own source answers for itself; otherwise the machine does."""
        return self.active is not None or getattr(self.inner, "answers", True)

    # Set by whoever listens to other products; the machine's own key goes to
    # an own source on it first.
    @property
    def on_network_source_asked(self):
        return self._asked

    @on_network_source_asked.setter
    def on_network_source_asked(self, fn):
        self._asked_next = fn

    @property
    def on_network_source_left(self):
        return getattr(self.inner, "on_network_source_left", None)

    @on_network_source_left.setter
    def on_network_source_left(self, fn):
        self.inner.on_network_source_left = fn

    def _asked(self, label: str) -> None:
        if self.machine_asks(label):
            return
        if self._asked_next is not None:
            self._asked_next(label)
        else:
            self.inner.network_source_empty(label)

    # ---- the backend the facade drives ----------------------------------
    def select_source(self, slot):
        if slot in self.own:
            self.start(slot)
            return
        self.stop()
        self.inner.select_source(slot)

    def wake(self):
        self.stop()
        self.inner.wake()

    def select_disc(self, n):
        self.stop()
        self.inner.select_disc(n)

    def request_audio(self):
        """An own source is played from the product, so the machine is not
        asked for sound on the bus: that request wakes it on its discs, and
        the discs then take over from the own source."""
        if self.active is not None:
            return True
        return self.inner.request_audio()

    def press(self, key):
        if self.active is None:
            return self.inner.press(key)
        if key == "standby":
            self.stop()
            return self.inner.press(key)
        if key in ("skip", "prev") and self._on_record_player():
            from .datalink import BG_NEXT, BG_PREV
            self.record_player.send80(BG_NEXT if key == "skip" else BG_PREV)
            return None
        if key in ("skip", "prev") and self.active == RADIO and self.stations is not None:
            self.stations.step(1 if key == "skip" else -1)
            return None
        if key in ("pause", "stop") and not self.paused:
            self.paused = True
            self._stop_feed()
            facade.apply_ml_source(self.active, state="paused")
            if self._on_record_player():
                self._tell_record_player_standby()
            return None
        if key == "play" and self.paused:
            self.start(self.active)
            return None
        if isinstance(key, str) and key.isdigit() and self.active == RADIO and self.stations:
            self.stations.select(int(key) or 10)
            return None
        return None

    # ---- playing --------------------------------------------------------
    def start(self, slot: str, *, asked: bool = False, on_bus: bool = False,
              by_record_player: bool = False) -> None:
        """Play one of the own sources: to the other products, and into the
        machine on its key. ``asked`` when the machine asked for the key
        itself; ``on_bus`` when it is on the key already;
        ``by_record_player`` when the record player started by hand."""
        source = self.own[slot]
        if slot == LINEIN and self.record_player is not None and not by_record_player:
            from .datalink import BG_PLAY
            try:
                self.record_player.send80(BG_PLAY)
            except Exception as e:      # noqa: BLE001
                log.warning("the record player could not be started: %s", e)
        with self._lock:
            self._stop_feed()
            self.active = None
        # Asked of the machine, not of what the product shows: the app's
        # choice is shown before this runs.
        off_beside = source.bus == NONE and getattr(self.inner, "machine_on", lambda: False)()
        if slot == RADIO:
            self._told_station()
        # Said before it counts as ours, so that the watch does not take the
        # source the facade had a moment ago for another one picked.
        facade.apply_ml_source(slot)
        with self._lock:
            self.active, self.paused = slot, False
        if off_beside:
            # A source that does not go into the machine leaves it unused;
            # its standby, once this counts as ours, leaves the product on.
            try:
                self.inner.switch_off_beside()
            except Exception as e:      # noqa: BLE001
                log.warning("the machine could not be switched off: %s", e)
        if source.bus in CENTER_ROUTES and facade._beolink_in is not None:
            # The machine's input from the Source Center is the product's own now.
            try:
                facade._beolink_in.leave()
            except Exception as e:      # noqa: BLE001
                log.warning("could not leave the product listened to: %s", e)
        log.warning("%s plays%s", source.name, "" if source.bus == NONE else ", into the machine on "
                    + source.bus)
        if source.bus != NONE:
            threading.Thread(target=self._into_machine, args=(source, asked, on_bus),
                             daemon=True, name="own-into-machine").start()

    def _into_machine(self, source: OwnSource, asked: bool, on_bus: bool) -> None:
        try:
            if source.bus in CENTER_ROUTES:
                taken = self.inner.network_source_started(source.name, "", offered=source.bus)
                if not taken:
                    log.warning("%s: the machine did not take %s", source.name, source.bus)
                    return
                device = self.playback_device
            else:
                if not on_bus:
                    self.inner.bus_source_on(source.bus)
                device = self.aux_device
        except Exception as e:      # noqa: BLE001
            log.warning("%s could not be played into the machine: %s", source.name, e)
            return
        with self._lock:
            if self.active != source.slot or self.paused:
                return
            self._open_feed(device)

    def _open_feed(self, device: str) -> None:
        if self.capture is None or self._feed is not None:
            return
        out = self.make_playback(device, self.capture.format, latency_ms=0).start()
        sub = self.capture.subscribe(self.FEED)
        run = threading.Event()
        self._feed = (out, run)

        def pump():
            while not run.is_set():
                item = sub.read_indexed(timeout=0.2)
                if item is not None:
                    out.write(SimpleNamespace(device_ns=time.monotonic_ns(), pcm=item[1]))
        threading.Thread(target=pump, daemon=True, name="own-feed").start()
        log.info("the product's own source goes into the machine on %s", device)

    def _stop_feed(self) -> None:
        feed, self._feed = self._feed, None
        if feed is None:
            return
        out, run = feed
        run.set()
        if self.capture is not None:
            self.capture.unsubscribe(self.FEED)
        out.stop()

    def stop(self) -> None:
        with self._lock:
            if self.active is None:
                return
            log.info("%s stops", self.own[self.active].name)
            self._stop_feed()
            was, paused, self.active = self.active, self.paused, None
        if was == LINEIN and self.record_player is not None and not paused:
            self._tell_record_player_standby()

    # ---- the record player ----------------------------------------------
    def _on_record_player(self) -> bool:
        return self.record_player is not None and self.active == LINEIN

    def _tell_record_player_standby(self) -> None:
        from .datalink import SYS_STANDBY
        try:
            self.record_player.send80(SYS_STANDBY)
        except Exception as e:      # noqa: BLE001
            log.warning("the record player could not be stopped: %s", e)

    def _record_player_said(self, _kind: str, code) -> None:
        """The record player tells what it does: started by hand it starts
        Line-In; stopped, Line-In stands paused."""
        from .datalink import BG_PLAYING, BG_STANDBY, BG_STANDBY_KEY, BG_STARTED, BG_STOPPED
        if code in (BG_PLAYING, BG_STARTED) and (self.active != LINEIN or self.paused):
            log.warning("the record player plays: %s", self.own[LINEIN].name)
            self.start(LINEIN, by_record_player=True)
        elif (code in (BG_STANDBY, BG_STOPPED, BG_STANDBY_KEY) and self.active == LINEIN
              and not self.paused):
            with self._lock:
                self.paused = True
                self._stop_feed()
            facade.apply_ml_source(LINEIN, state="paused")

    def _watch(self) -> None:
        """Another source on the machine, or standby, ends the own source."""
        while not self._stop.wait(0.5):
            if self.active is None:
                continue
            if facade._active.get("source") != self.active or facade._power.get("value") != "on":
                self.stop()

    # ---- the machine asks ----------------------------------------------
    def machine_asks(self, label: str) -> bool:
        """The machine asks for N.MUSIC or N.RADIO by itself; True when an
        own source is played on it."""
        slot = next((s.slot for s in self.own.values() if s.bus == label), None)
        if slot is None:
            return False
        log.warning("the machine asks for %s: %s", label, self.own[slot].name)
        self.start(slot, asked=True)
        return True

    def _unrouted(self) -> bool:
        active = self.active
        return active is not None and self.own[active].bus == NONE

    def _machine_went_to(self, code: int) -> bool:
        from beo.masterlink.profiles import AUDIO_SOURCES
        label = next((s.name for s in AUDIO_SOURCES if s.code == code), None)
        slot = next((s.slot for s in self.own.values() if s.bus == label), None) if label else None
        if slot is None:
            return False
        if self.active != slot:
            self.start(slot, on_bus=True)
        return True

    def bus_key(self, key: int, _source: int) -> None:
        """A key the machine passes on to the Source Center: a digit picks a station."""
        if self.active == RADIO and self.stations is not None and 0 <= key <= 9:
            self.stations.select(key or 10)

    # ---- radio ----------------------------------------------------------
    def _station_changed(self) -> None:
        if self.active == RADIO:
            self._told_station()

    def _told_station(self, title: str = "") -> None:
        now = self.stations.current if self.stations is not None else None
        if now is None:
            facade.set_plain_playing(RADIO, name=self.own[RADIO].name, live="No station")
            return
        if self.active != RADIO:
            title = ""
        facade.set_plain_playing(RADIO, name=now["name"], art=now.get("logo", ""), live=title,
                                 **_artist_title(title))
        source = self.own[RADIO]
        if self.active == RADIO and source.bus in CENTER_ROUTES:
            lines = [now["name"]] + ([title] if title else [])
            try:
                self.inner.network_source_playing(lines)
            except Exception:      # noqa: BLE001
                pass

    def radio_title(self, text: str) -> None:
        """What the station says plays now."""
        if self.active == RADIO:
            self._told_station(text)


def _artist_title(text: str) -> dict:
    from .radio import split_title
    return split_title(text) if text else {"artist": "", "title": ""}


def summary(own: Dict[str, OwnSource]) -> List[str]:
    return ["%s (%s%s)" % (s.name, "radio" if s.slot == RADIO else s.input,
                          "" if s.bus == NONE else ", into the machine on " + s.bus)
            for s in own.values()]


__all__ = ["ITEMS", "LINEIN", "OWN_FILE", "OwnSource", "OwnSources", "RADIO", "ROUTES",
           "check", "descriptors", "own_rows", "plain_sources", "read_own", "summary",
           "write_own"]
