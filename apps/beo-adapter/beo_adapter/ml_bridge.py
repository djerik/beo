"""A music system on the bus: masterlink.MusicSystem + SourceCenter wired to the facade.

Which machine it is comes in as a profile; nothing here names one.

State flows one way only: the machine's 0x87 -> MusicSystem.state -> the facade.
Commands from the app go the other way as queued operations whose confirmation
is, again, the machine's own 0x87.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from beo.masterlink.bus import MlBus, SerialTransport
from beo.masterlink.codec import (Beo4, DEST_AUDIO, PlayState, SRC_N_MUSIC, SRC_N_RADIO, Telegram,
                                  is_global_release)
from beo.masterlink.music_system import MusicSystem, MusicSystemState
from beo.masterlink.profiles import MusicSystemProfile
from beo.masterlink.roles.link_rooms import LinkRooms
from beo.masterlink.roles.source_center import Metadata, N_MUSIC, N_RADIO, SourceCenter

from beo.mozart import facade


# How long a source selection may take before a standby from the machine is
# its own again.
SWITCH_SECONDS = 10.0

log = logging.getLogger("beo-adapter.ml")

KEYS = {"play": Beo4.PLAY, "stop": Beo4.STOP, "pause": Beo4.STOP, "skip": Beo4.STEP_UP,
        "prev": Beo4.STEP_DOWN, "cd": Beo4.CD, "standby": Beo4.STANDBY, "goto": Beo4.GOTO,
        # the manual's "next / previous CD" keys (>> / <<); sent raw
        "wind": Beo4.WIND, "rewind": Beo4.REWIND}

# facade's playback states are MozartRenderingStateValue: started | paused | stopped
STATE_NAME = {PlayState.PLAY: "started", PlayState.STOP: "paused", PlayState.WIND: "started",
              PlayState.REWIND: "started", PlayState.STANDBY: "stopped", PlayState.NO_MEDIA: "stopped",
              PlayState.UNKNOWN: "stopped"}


INTERFACES = ("mdt1", "mdt2")


def make_transport(interface: str, port: str):
    """The port as the named interface speaks it: a v1 is a USB serial port
    carrying the bus's own bytes, a v2 has a controller on the Pi's UART
    that frames them."""
    if interface == "mdt1":
        return SerialTransport(port)
    if interface == "mdt2":
        from beo.masterlink.mdt2 import Mdt2Transport
        return Mdt2Transport(port)
    raise ValueError("no MasterLink interface called %r; one of %s" % (interface, ", ".join(INTERFACES)))


class MlBridge(facade.MlBackend):
    """Owns the bus, the product model and (optionally) the source-center role."""

    def __init__(self, profile: MusicSystemProfile, port: str = "/dev/ttyUSB0", *,
                 interface: str = "mdt1", source_center: bool = True, transport=None):
        if transport is None:
            transport = make_transport(interface, port)
        self.profile = profile
        self.bus = MlBus(transport)
        self.player = MusicSystem(self.bus, profile)
        self.keeper_interval_s = 4.0
        self._stop = threading.Event()
        # clock_interval_s=0: never send anything unsolicited on the bus; the machine
        # must only be woken by an explicit app or user action.
        self.source_center: Optional[SourceCenter] = (SourceCenter(self.bus, clock_interval_s=0)
                                                       if source_center else None)
        # The app's volume is a number and the machine takes steps, without
        # saying where it stands. So the number the app last set is taken as
        # where it is, and a new one is walked to from there.
        self.volume_step = 2                 # app units per press
        self.volume_form = {"src": None, "dest": None, "rel": False}
        self._volume_at: Optional[int] = None
        self._volume_target: Optional[int] = None
        self._volume_wake = threading.Event()
        # Called when the machine turns away from the network source it was
        # playing: another source was picked on it, or it was switched off.
        self.on_network_source_left = None
        # Called with N.MUSIC or N.RADIO when the machine asks for one by
        # itself: its own remote, or a link room through it.
        self.on_network_source_asked = None
        # The network source the stream is played on, and whether we are
        # waking the machine ourselves, so that its request is not taken for
        # one of its own.
        self.network_source: Optional[str] = None
        self._waking = False
        self.rooms = LinkRooms(self.bus)
        # The source selection under way, if any: the machine reports standby
        # between two sources, and that is not it switching off.
        self._switching = None
        self._switching_since = 0.0
        # When the machine was last switched off for a source of the
        # product's own that does not go into it.
        self._off_beside_since = float("-inf")

    def start(self) -> None:
        self.bus.start()
        self.player.on_state_changed.append(self._state_changed)
        self.bus.subscribe(self._all_off)
        self.player.agrees = self._product_agrees
        self.player.start()
        if self.source_center:
            self.source_center.on_request.append(self._network_source_asked)
            self.source_center.on_standby.append(self._network_source_left)
            self.source_center.on_release.append(self._network_source_left)
            self.source_center.start()
        self._stop = threading.Event()
        threading.Thread(target=self._distribution_keeper, name="ml-distribution", daemon=True).start()
        threading.Thread(target=self._volume_walker, name="ml-volume", daemon=True).start()
        log.info("MasterLink bridge up (%s, %s%s)", type(self.bus.transport).__name__, self.profile.name,
                 "" if self.profile.verified else ", not verified on the machine")

    def close(self) -> None:
        self._stop.set()
        self._volume_wake.set()
        if self.source_center:
            self.source_center.close()
        self.player.close()
        self.bus.unsubscribe(self._all_off)
        self.bus.close()

    # ---- keep the machine distributing while anyone listens ----------------
    def _listeners_present(self) -> bool:
        """Anybody the sound on the bus is for: a listener, or the recognizer
        while it listens to the machine by itself. Nobody while the product
        listens to another: the machine plays that one's sound then."""
        out = getattr(facade, "_beolink_out", None)
        if getattr(getattr(facade, "_beolink_in", None), "listening_to", None):
            return False
        try:
            return bool(out is not None and (out.listeners() or
                                             getattr(getattr(out, "recognizer", None), "listening", False)))
        except Exception:      # noqa: BLE001
            return False

    def _distribution_keeper(self) -> None:
        """A Beo4 press selects the source LOCALLY; only the link-room request
        (0x45) makes the machine put audio on the ML pairs, and any standby or
        source change (the app's own disc selection goes through standby)
        drops it again. The machine confirms with 0x44/0x82 and the 0x08 oracle
        flips to the source within seconds. So: while listeners
        exist, ask the oracle every few seconds and re-request when needed."""
        skip = 0            # rounds to stay silent after an unanswered oracle
        backoff = 1         # doubles per unanswered round, in units of keeper_interval_s
        while not self._stop.wait(self.keeper_interval_s):
            if not self._listeners_present():
                skip, backoff = 0, 1
                continue
            if self.player.pending() or self.player.state.play_state == PlayState.STANDBY:
                continue
            if self.profile.source(facade._active.get("source") or self.profile.main.key) is None:
                continue        # one of the product's own sources: its sound is not the machine's
            if skip > 0:
                skip -= 1
                continue
            wanted = self._wanted_source()
            try:
                src = self.player.distributed_source(
                    timeout=1.5, master=self.player.master_of(wanted))
            except Exception:      # noqa: BLE001
                continue
            if src == wanted:
                backoff = 1
                continue
            if src is None:
                # No answer. Asking again every round keeps the bus busy enough
                # that the machine's own statuses stop reaching us, so back off.
                skip = backoff
                backoff = min(backoff * 2, 32)
            else:
                backoff = 1
            log.warning("the machine distributes %s while listeners wait — sending the link-room request",
                        "nothing" if src == 0 else ("%02x" % src if src is not None else "? (no answer)"))
            self.player.request_distribution(wanted)

    # ---- volume ---------------------------------------------------------
    def _own_source(self) -> int:
        """Which of the machine's own sources it is on: the one it has said,
        and otherwise its first."""
        said = self.profile.source_coded(self.player.state.source)
        return (said or self.profile.main).code

    def _playing_source(self) -> int:
        """The source the machine is on, as far as we know: a key is addressed to it."""
        if self.source_center is not None and self.source_center.active == N_MUSIC:
            return SRC_N_MUSIC
        if self.source_center is not None and self.source_center.active == N_RADIO:
            return SRC_N_RADIO
        return self._own_source()

    def _key(self, key: int, *, src=None, dest=None, rel=False, gap_s=None) -> None:
        """A key for the source playing, sent to the master that has it."""
        source = self._playing_source() if src is None else src
        own = self.profile.source_coded(source)
        to = self.player.master_of(source)
        dest = (own.dest if own is not None else DEST_AUDIO) if dest is None else dest
        self.bus.press(key, source=source, to=to, dest=dest, gap_s=gap_s)
        if rel:
            self.bus.press(Beo4.KEY_RELEASE, source=source, to=to, dest=dest, gap_s=0.05)

    @staticmethod
    def _parse_form(text: str) -> dict:
        """src=0x7a,dest=0x0f,rel -> the fields of a key telegram. src=auto follows the source."""
        form = {}
        for part in filter(None, (p.strip().lower() for p in text.split(","))):
            name, _, value = part.partition("=")
            if name == "rel":
                form["rel"] = value not in ("0", "no", "off")
            elif name in ("src", "dest"):
                form[name] = None if value == "auto" else int(value, 0)
            else:
                raise ValueError("unknown field %r: src, dest and rel are the ones there are" % name)
        return form

    def raw_key(self, spec: str) -> str:
        """Send one key with its telegram spelled out: 0x60,src=0x7a,dest=0x0f,rel"""
        key, _, rest = spec.partition(",")
        form = self._parse_form(rest)
        self._key(int(key, 0), **form)
        return "%s %s" % (key, form)

    def raw_telegram(self, body_hex: str) -> str:
        """Send one telegram given as its body in hex; the checksum is added here."""
        tg = Telegram.from_body_hex(body_hex)
        self.bus.send(tg)
        return tg.hex

    def set_volume_form(self, spec: str) -> dict:
        """How the volume keys are sent from now on."""
        self.volume_form.update(self._parse_form(spec))
        return dict(self.volume_form)

    def volume_is(self, level) -> None:
        self._volume_at = self._volume_target = int(level)

    def volume(self, level) -> None:
        if self._volume_at is None:
            self._volume_at = int(level)      # the first number is where we start counting
        self._volume_target = int(level)
        self._volume_wake.set()

    def _volume_walker(self) -> None:
        while not self._stop.is_set():
            self._volume_wake.wait()
            self._volume_wake.clear()
            while not self._stop.is_set():
                at, target = self._volume_at, self._volume_target
                if at is None or target is None or abs(target - at) < self.volume_step:
                    break
                up = target > at
                try:
                    self._key(Beo4.VOLUME_UP if up else Beo4.VOLUME_DOWN, gap_s=0.12, **self.volume_form)
                except Exception as e:      # noqa: BLE001
                    log.warning("volume key not sent: %s", e)
                    break
                self._volume_at = at + (self.volume_step if up else -self.volume_step)

    # ---- a network source into the machine ---------------------------------
    def network_source_started(self, title: str, secondary: str = "",
                               offered: str = N_MUSIC) -> bool:
        """Make the machine play what is about to arrive on the audio pairs.

        It is offered as N.MUSIC, or N.RADIO when said, with the title for the
        machine's display, or as the network source the machine has asked for
        itself. True once the machine has asked for the source, which is when
        it listens to the pairs; until then nothing may be put on them.
        """
        if self.source_center is None:
            log.warning("no source-center role, so the machine cannot be given a network source")
            return False
        asked = self.source_center.active
        if asked in (N_MUSIC, N_RADIO):
            # The machine asked first: it listens already.
            self.source_center.metadata[asked] = Metadata(text=title, secondary=secondary)
            self.source_center.announce(asked)
            self.network_source = asked
            log.warning("%s for %r: the machine asked for it", asked, title)
            self._own_discs_stopped()
            return True
        self.source_center.metadata[offered] = Metadata(text=title, secondary=secondary)
        code = SRC_N_RADIO if offered == N_RADIO else SRC_N_MUSIC
        # Asked before it is woken: a machine that distributes nothing is off,
        # and one that comes on from off stands at the volume it starts at.
        try:
            was_off = self.player.distributed_source(timeout=1.5) == 0
        except Exception:      # noqa: BLE001
            was_off = False
        for attempt in (1, 2, 3):
            self._waking = True
            try:
                woken = self.source_center.wake(offered)
            finally:
                self._waking = False
            if woken:
                self.network_source = offered
                log.warning("%s for %r: the machine asked for it", offered, title)
                if was_off:
                    facade.machine_switched_on()
                self._own_discs_stopped()
                return True
            # A machine that is on N.MUSIC already does not ask again, and one
            # that was switched off a moment ago does not hear the key yet.
            # What it says it is distributing tells the two apart.
            try:
                on = self.player.distributed_source(timeout=1.5)
            except Exception:      # noqa: BLE001
                on = None
            if on == code:
                log.warning("%s for %r: the machine is on it already", offered, title)
                self.source_center.active = self.network_source = offered
                self.source_center.announce(offered)
                self._own_discs_stopped()
                return True
            log.warning("%s for %r: no answer from the machine (attempt %d, it distributes %s)",
                        offered, title, attempt, "?" if on is None else "%02x" % on)
            if self._stop.wait(2.0):
                break
        return False

    def bus_source_on(self, label: str) -> None:
        """Bring the audio master to one of its sources by what the remote
        calls it, A.AUX say, whether the product shows it or not."""
        from beo.masterlink.profiles import AUDIO_SOURCES
        source = next((s for s in AUDIO_SOURCES if s.name == label), None)
        if source is None:
            raise ValueError("no source of an audio master is called %s" % label)
        self._key(source.select, src=source.code)

    @staticmethod
    def _own_discs_stopped() -> None:
        """A machine on the network source plays none of its own discs. Left
        as it was, a disc said to be playing before would be taken to play
        again once the stream ends, and its sound asked for."""
        if facade._active.get("source") is None and facade._active.get("state") in ("started", "paused"):
            facade.apply_ml_state(state="stopped")

    def show_on_display(self, lines: list) -> None:
        """What plays from the machine's own discs, for its display, as a
        network source's title is shown; no lines and it shows its own."""
        if self.source_center is not None:
            self.source_center.show_own(self.profile.main.code, lines)

    def display_style(self, first_line_only: bool, scroll_step_s) -> None:
        if self.source_center is not None:
            self.source_center.display_style(first_line_only, scroll_step_s)

    def network_source_playing(self, lines: list) -> None:
        """What the network source plays now, for the machine's display."""
        if self.source_center is not None:
            self.source_center.show(self.network_source or N_MUSIC, lines)

    NOTHING = "NO SELECTION"

    def network_source_empty(self, source: str) -> None:
        """The machine asked for a network source that has nothing to play:
        its display says so, as a radio with no station would."""
        if self.source_center is not None:
            self.source_center.metadata[source] = Metadata(text=self.NOTHING)
            self.source_center.show(source, ())
            if self.source_center.active == source:
                self.source_center.announce(source)

    def network_source_stopped(self) -> None:
        """The stream has ended. A machine still on N.MUSIC has nothing left to
        play there, so it is switched off, as a speaker that leaves a group
        goes quiet. One that has moved on to a source of its own is left alone."""
        if self._on_network_source():
            self._standby_from_network_source()

    def _on_network_source(self) -> bool:
        return self.source_center is not None and self.source_center.active in (N_MUSIC, N_RADIO)

    def _standby_from_network_source(self) -> None:
        """Switch off a machine that is on N.MUSIC.

        The standby key addressed to N.MUSIC only makes it let go of N.RADIO
        and leaves it on N.MUSIC, silent. The RELEASE that names no source,
        the standby of its own sources, switches it off; it answers by
        releasing both network sources.
        """
        self.source_center.active = self.network_source = None
        self._log_result(self.player.standby(), "standby from the network source")

    def _network_source_asked(self, source: str) -> None:
        """The machine asks for a network source. One we woke it for is ours
        already; one it asks for by itself is told on, and the display gets
        what is known before the stream does."""
        if self._waking or source == self.network_source:
            return
        log.warning("the machine asks for %s by itself", source)
        self.source_center.metadata[source] = Metadata(text=source)
        if self.on_network_source_asked is not None:
            self.on_network_source_asked(source)
        else:
            self.network_source_empty(source)

    def _network_source_left(self, source: str) -> None:
        """The machine let go of a network source. Only the one the stream is
        played on ends it: going from one to the other, the machine lets go
        of the first after it has asked for the second."""
        if source != self.network_source:
            return
        self.network_source = None
        if self.on_network_source_left is not None:
            log.warning("the machine left %s", source)
            self.on_network_source_left()

    # ---- machine -> app ---------------------------------------------------
    def _product_agrees(self, state: MusicSystemState) -> bool:
        source = self.profile.source_coded(state.source)
        if source is None or state.play_state in (PlayState.STANDBY, PlayState.UNKNOWN):
            return True
        active = facade._active
        if facade.plain_source(source.key) is not None:
            return active["source"] == source.key
        if active["source"] is not None:
            return False
        if state.disc is None:
            return True
        return (active["cd"] == state.disc and (state.track is None or active["track"] == state.track)
                and active["state"] == STATE_NAME.get(state.play_state, "stopped"))

    def _state_changed(self, old: MusicSystemState, new: MusicSystemState) -> None:
        if new.play_state == PlayState.STANDBY and old.play_state != PlayState.STANDBY:
            # Bounded, so that a selection the machine never answers does not
            # hide a standby for good.
            switching = self._switching
            if (switching is not None and not switching.done()
                    and time.monotonic() - self._switching_since < SWITCH_SECONDS):
                log.info("standby reported while the machine switches source: the switch, "
                         "not the machine switching off")
                return
            if facade.own_unrouted():
                # The machine's own standby, as a room's standby on Master
                # Link is that room's: the source it does not play goes on.
                # Everything switched off at once ends it (_all_off).
                log.info("the machine went to standby; the product's own source plays on")
                return
            # The machine went to standby (Beo4, the app, or itself): nothing is on
            # the bus any more, so drop the listeners and tell the app.
            facade.go_standby(from_app=False)
            return
        if new.play_state in (PlayState.STANDBY, PlayState.UNKNOWN):
            # Still off: what changed is the clock the machine broadcasts every
            # hour, or its display. The source it remembers is not playing.
            return
        source = self.profile.source_coded(new.source)
        if source is None:
            # A source the product plays into the machine through its aux
            # socket: the machine went to it, from the app or its own remote.
            if new.source != old.source and facade.own_bus_source(new.source):
                return
            self._bus_taken(old, new)
            return
        # A source the app is shown as a menu item, CD among them when the app
        # is not shown the discs.
        if facade.plain_source(source.key) is not None:
            facade.apply_ml_source(source.key)
            return
        if facade._active.get("source") is not None and not self._started_again(old, new):
            # A source of the product's own plays, and the machine is where it
            # was: on its discs, or stopped there when the own source began.
            # Only the machine starting them again, or going to another disc,
            # takes the product back.
            return
        if new.disc is None:
            return
        try:
            facade.apply_ml_state(new.disc, new.track if new.track is not None else None,
                                  STATE_NAME.get(new.play_state, "stopped"))
        except ValueError as e:
            log.warning("state not applied: %s", e)

    def _all_off(self, tg: Telegram) -> None:
        """The machine's release of everything, which a source it does not
        play goes off with too."""
        if not is_global_release(tg) or not facade.own_unrouted():
            return
        if time.monotonic() - self._off_beside_since < SWITCH_SECONDS:
            # The machine letting go of everything as the product switched
            # it off for its own source.
            return
        log.info("everything switched off on the bus: the product's own source too")
        threading.Thread(target=facade.go_standby, kwargs={"from_app": False},
                         name="all-off", daemon=True).start()

    @staticmethod
    def _started_again(old: MusicSystemState, new: MusicSystemState) -> bool:
        """The machine went to this source or another disc, or started
        playing on it."""
        playing = (PlayState.PLAY, PlayState.WIND, PlayState.REWIND)
        return new.play_state in playing and (old.play_state not in playing
                                              or old.source != new.source
                                              or old.disc != new.disc)

    @staticmethod
    def _bus_taken(old: MusicSystemState, new: MusicSystemState) -> None:
        """A master went to a source the product does not show: another
        master took the bus, or a source switched off here was picked on the
        machine. Only one sound goes over the bus, so what the product was
        playing is gone, and a listener would be given the other sound under
        its name. The product stops, as when the machine is switched off."""
        if (new.source in (None, 0, SRC_N_MUSIC, SRC_N_RADIO) or new.source == old.source
                or new.play_state in (PlayState.STANDBY, PlayState.UNKNOWN)):
            return
        if facade._power.get("value") != "on":
            return
        log.warning("the bus is on source %02x, which this product does not show: stopping",
                    new.source)
        facade.go_standby(from_app=False)

    # ---- app -> machine (facade.MlBackend) ---------------------------------
    def press(self, key) -> None:
        if isinstance(key, int):
            self.bus.press(Beo4(key))
            return
        k = KEYS.get(key)
        if k is None:
            log.warning("unknown key %r", key)
            return
        if self._own_source() != self.profile.main.code and k != Beo4.STANDBY:
            # The queued operations wait for a status of the first source; on
            # another one a key is sent as it is, addressed to that source.
            self._key(k)
            return
        if k == Beo4.STEP_UP:
            self._log_result(self.player.next(), "next")
        elif k == Beo4.STEP_DOWN:
            self._log_result(self.player.prev(), "prev")
        elif k == Beo4.PLAY:
            self._log_result(self.player.play(), "play")
        elif k == Beo4.STOP:
            self._log_result(self.player.pause(), "pause")
        elif k == Beo4.STANDBY:
            if self._on_network_source():
                self._standby_from_network_source()
            else:
                self._log_result(self.player.standby(), "standby")
        else:
            self.bus.press(k)

    def machine_on(self) -> bool:
        """Whether the machine is on, by its own word."""
        return self.player.state.play_state not in (PlayState.STANDBY, PlayState.UNKNOWN)

    def switch_off_beside(self) -> None:
        """Switch the machine off for a source of the product's own that
        does not go into it: whatever the machine played would play on
        beside it. The product stays on."""
        self._off_beside_since = time.monotonic()
        self.press("standby")

    def wake(self) -> None:
        main = self.profile.main
        self.bus.press(main.select, source=main.code, to=main.address, dest=main.dest)

    def select_disc(self, n: int) -> None:
        self._log_result(self.player.select_disc(n), "select_disc(%d)" % n)

    def goto_track(self, n: int) -> None:
        self._log_result(self.player.goto_track(n), "goto_track(%d)" % n)

    def select_source(self, name: str) -> None:
        source = self.profile.source(name)
        if source is None:
            log.warning("unknown source %r", name)
            return
        self._switching = self.player.select_source(source)
        self._switching_since = time.monotonic()
        self._log_result(self._switching, "select_source(%s)" % source.key)

    def request_audio(self) -> bool:
        self.player.request_distribution(self._wanted_source())
        return True

    def _wanted_source(self) -> int:
        """The source the product has just chosen, which the machine may not
        have said it is on yet: asked for the one it said last, the machine
        hands that one to the link room and leaves the disc chosen a moment
        before standing still."""
        slot = facade._active.get("source")
        if slot is None:
            return self.profile.main.code
        source = self.profile.source(slot)
        return source.code if source is not None else self._own_source()

    # ---- link rooms --------------------------------------------------------
    def link_rooms(self) -> dict:
        return {"bus": True, "searching": self.rooms.searching, "rooms": self.rooms.rooms()}

    def find_link_rooms(self) -> bool:
        if self.rooms.searching:
            return False
        threading.Thread(target=self.rooms.search, name="ml-link-rooms", daemon=True).start()
        return True

    def switch_on_link_room(self, address: int, source: str) -> None:
        self.rooms.switch_on(int(address), source)

    @staticmethod
    def _log_result(fut, what: str) -> None:
        def done(f):
            if f.cancelled():
                log.info("%s superseded", what)
                return
            e = f.exception()
            if e:
                log.warning("%s: %s", what, e)
            else:
                log.info("%s confirmed: %s", what, f.result())
        fut.add_done_callback(done)
