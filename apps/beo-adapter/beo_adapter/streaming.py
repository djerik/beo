"""The streaming side of the product: this one plays to other products.

beo.networklink's SourceRole behind the app's expand and unexpand (add /
remove / clear / progress / listeners). main hands it to the facade, which
builds it when started with --beolink.

Audio: one ALSA capture of the machine behind the product (the ADC on the
Master Link audio pairs), fanned out to one FPS stream per listener. A classic
machine only puts audio on the bus after the link-room request the facade
sends on expand (request_ml_audio).

PTP: the listener plays only when the PTS in the FPS header is in the network's
PTP time, which beo.networklink.PtpSlaveClock reads off the network. An offset
derived from the listener's own fpsd log and stored in PTP_OFFSET_FILE is the
fallback.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Iterable, List, Optional, Union

from beo.networklink.audio import AlsaCapture, Fanout, ToneSource
from beo.networklink.discovery import Peer
from beo.networklink.fps import AudioFormat, OffsetPtpClock, MonotonicClock, RATE_HZ
from beo.product.identity import ProductIdentity
from beo.networklink.sources import (Catalog, Experience, NowPlaying, SOURCES, STANDARD_SOURCES,
                                     SourceDescriptor, StoredMusic)
from beo.networklink.roles.source import SourceRole

log = logging.getLogger("beo-adapter.streaming")

PTP_OFFSET_FILE = os.environ.get("BEO_PTP_OFFSET", "/etc/beo/ptp_offset.ns")

# The input each source's sound is taken from, by slot, where it is not the
# usual one: a sound card, or "radio:" and a station's address, or what gives
# one of them as it is now. Set from the configuration before the product
# starts.
SOURCE_INPUTS: Dict[str, object] = {}
# Told what a station says plays in it.
ON_RADIO_TITLE = None


class ToneInput:
    """A tone at the pace of a sound card: the input of a source a product
    without the machine behind it has not got. Each such source can have a
    pitch of its own, so a change of source is heard."""

    def __init__(self, hz: float, fmt: AudioFormat):
        self.format = fmt
        self._tone = ToneSource(fmt, hz, 0.2)
        self._next: Optional[float] = None

    def start(self) -> "ToneInput":
        self._next = time.perf_counter()
        return self

    def stop(self) -> None:
        self._next = None

    def read_block(self) -> bytes:
        if self._next is None:
            self._next = time.perf_counter()
        self._next += self.format.interval_s
        time.sleep(max(0.0, self._next - time.perf_counter()))
        return self._tone.read_block()


def open_input(device: str, fmt: AudioFormat):
    """An input by its name: a station after "radio:", a tone of so many
    hertz after "tone:", and else a sound card, with the switches in front of
    its converter after a bar."""
    if device.startswith("tone:"):
        return ToneInput(float(device[len("tone:"):]), fmt)
    if device.startswith("radio:"):
        from .radio import RadioInput
        return RadioInput(device[len("radio:"):], fmt,
                          on_title=lambda text: ON_RADIO_TITLE and ON_RADIO_TITLE(text))
    if "|" in device:
        from .switches import SwitchedInput, Switches
        switches = Switches(device)
        return SwitchedInput(AlsaCapture(switches.card_device, fmt), switches)
    return AlsaCapture(device, fmt)


class SourceInputs:
    """The machine's sound, from the input the source that plays comes in
    on: the CD off its digital output, say, and the rest off the bus. The
    listeners read one stream, and the input behind it changes when the
    source does, so nobody is called again."""

    def __init__(self, usual: str, fmt: AudioFormat, inputs: Dict[str, object],
                 slot, make=open_input):
        self.format = fmt
        self.usual, self.inputs, self.slot, self.make = usual, dict(inputs), slot, make
        self.device: Optional[str] = None
        self.capture = None
        self._running = False
        self._lock = threading.Lock()

    def device_now(self) -> str:
        """The input of the source that plays; the discs are the CD."""
        device = self.inputs.get(self.slot() or "CD", self.usual)
        return device() if callable(device) else device

    def _open(self, device: str) -> None:
        self.device = device
        self.capture = self.make(device, self.format).start()

    def start(self) -> "SourceInputs":
        with self._lock:
            if not self._running:
                self._running = True
                self._open(self.device_now())
        return self

    def stop(self) -> None:
        with self._lock:
            self._running = False
            capture, self.capture, self.device = self.capture, None, None
        if capture is not None:
            capture.stop()

    def read_block(self) -> Optional[bytes]:
        want = self.device_now()
        if want != self.device:
            with self._lock:
                if self._running and want != self.device:
                    log.info("the sound is taken from %s now, for %s", want, self.slot() or "CD")
                    if self.capture is not None:
                        self.capture.stop()
                    self._open(want)
        capture = self.capture
        if capture is None:
            time.sleep(0.05)
            return None
        return capture.read_block()


def read_ptp_offset(path: str = PTP_OFFSET_FILE) -> Optional[int]:
    try:
        with open(path, encoding="utf-8") as f:
            return int(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def make_clock(path: str = PTP_OFFSET_FILE, ptp_wait_s: float = 4.0):
    """The clock the FPS sender stamps every datagram with.

    First choice: the products' own PTP, read off the network continuously
    (beo.networklink.ptp): a slave clock follows the master through reboots
    and elections, where a stored offset is a photograph of one moment.

    The stored offset, if any, is the fallback until the network answers, and
    for as long as it never does. BEO_PTP=0 restores the old scheme outright.
    """
    off = read_ptp_offset(path)
    if os.environ.get("BEO_PTP", "1").strip().lower() not in ("0", "no", "off", "false"):
        from beo.networklink.ptp import PtpSlaveClock
        clock = PtpSlaveClock(fallback_offset_ns=off).start()
        if clock.wait_for_fix(ptp_wait_s):
            clock.wait_for_grandmaster()
            st = clock.status()
            log.info("PTP: following grandmaster %s at %s, offset %.3f s", st["grandmaster"] or "?",
                     st["master_ip"], (st["target_ns"] or 0) / 1e9)
            if off is not None:
                log.info("PTP: stored offset %.3f s differs from the network by %+.3f s",
                         off / 1e9, (off - (st["target_ns"] or 0)) / 1e9)
        elif off is None:
            log.error("PTP: no master heard in %.0f s and no stored offset in %s — listeners will "
                      "accept the stream but play SILENCE until the network's PTP appears", ptp_wait_s, path)
        else:
            log.warning("PTP: no master heard in %.0f s; using the stored offset %.3f s from %s "
                        "until the network's PTP appears", ptp_wait_s, off / 1e9, path)
        return clock
    if off is None:
        log.error("no PTP offset in %s and BEO_PTP is off — listeners will accept the stream but "
                  "play SILENCE. Stream once, then store "
                  "FpsdLog.parse(NsdkClient(ip).fetch_logs()).estimate_offset_ns() there", path)
        return MonotonicClock()
    log.info("PTP offset %.3f s from %s", off / 1e9, path)
    return OffsetPtpClock(off)


class BeolinkOut:
    """The listeners, as the app sees them, with real audio behind."""

    def __init__(self, jid: str, name: str, peers: List[dict], device: str = "hw:0,0", *,
                 mac: Optional[str] = None, product_type: str = "",
                 clock=None,
                 sources: Iterable[SourceDescriptor] = STANDARD_SOURCES):
        from beo.mozart import facade
        self.jid, self.name = jid, name
        self.by_jid: Dict[str, dict] = {p["jid"]: p for p in peers}
        # What the product lists, and of that what it can play to a listener:
        # the first of those is what plays when nothing says otherwise.
        self.sources = tuple(sources)
        self.playable = [s for s in self.sources
                         if SOURCES.get(s.key) is not None and s.named(SOURCES[s.key].name) == SOURCES[s.key]]
        if not self.playable:
            raise ValueError("none of the product's sources can be played to a listener: %s"
                             % ", ".join(s.key for s in self.sources))
        self.ident = ProductIdentity.from_jid(jid, name, mac or facade.MAC, product_type=product_type,
                                              proxy_ml_type=facade.PROXY_ML_TYPE)
        if not facade.NL_JID_TOO and facade.NL_TYPE_NUMBER:
            # Told to describe itself as another product under the app's own
            # jid: the fields alone change, so the jid no longer says them.
            self.ident = dataclasses.replace(self.ident, type_no=int(facade.nl_type_number()),
                                             item_no=int(facade.nl_item_number()))
        self.fmt = AudioFormat(RATE_HZ)         # the ADC delivers the link's one rate directly
        if SOURCE_INPUTS:
            self.capture = Fanout(SourceInputs(device, self.fmt, SOURCE_INPUTS,
                                               lambda: facade._active.get("source")))
        else:
            self.capture = Fanout(open_input(device, self.fmt))
        self.role = SourceRole(self.ident, Catalog(self.sources), clock or make_clock(),
                               volume_provider=facade.beolink_volume,
                               on_listener_joined=self._joined,
                               on_listener_left=self._left,
                               experience_provider=self._playing_now,
                               on_connect_again=self.accept,
                               on_source_asked=lambda src: self._bring_machine(src.key),
                               on_key=facade.listener_key)
        self._lock = threading.Lock()
        self._pending: Dict[str, threading.Thread] = {}
        # Whether the machine was switched on for a borrower, and so is ours
        # to switch off when the last listener has gone.
        self._machine_is_ours = False
        # The listeners being taken away by us, whose leaving is not theirs.
        self._removing: set = set()
        # What the listeners are told is playing. Without this the
        # listeners get an empty now-playing item.
        self.role.now_playing = self._now_playing()
        # callable(jid, joined). add() answers at once, but whether the speaker
        # ends up playing is known seconds later, in the expand thread. The
        # facade sets this so the app is told "joined" when it is true.
        self.on_expand_result = None
        # callable(jid) -> bool: whether a product is a Mozart product. Such a
        # listener is asked to join, as the app asks it, rather than called.
        self.is_mozart = lambda jid: False
        # Name what the machine plays from its sound (beo_adapter.recognition),
        # with listeners or without. Off unless asked for: snippets of the
        # sound are sent to Shazam. The page switches it while we run.
        self._recognition_lock = threading.Lock()
        self.recognizer = self._recognizer() if facade.recognition_wanted() else None

    def _report(self, listener_jid: str, joined: bool) -> None:
        if self.on_expand_result is None:
            return
        try:
            self.on_expand_result(listener_jid, joined)
        except Exception:      # noqa: BLE001
            log.exception("reporting the expand to %s failed", listener_jid)

    def source(self) -> SourceDescriptor:
        """The source that plays now, under the product's name or the one the
        owner gave it: the one the machine is on, or the first the product can
        play."""
        from beo.mozart import facade
        slot = facade._active.get("source")
        chosen = next((s for s in self.playable if s.key == slot), self.playable[0])
        # A name the owner gave the source is kept.
        return chosen if chosen.name != SOURCES[chosen.key].name else chosen.named(self.name)

    def _peer(self, listener_jid: str) -> Optional[dict]:
        """The peer as the network knows it NOW, not as it did at startup.

        The list handed to the constructor is whatever mDNS had answered in the
        first instant of the process, which is nothing. The facade's
        directory is asked each time; what it said
        last is kept, so a listener that has dropped out of mDNS can still be
        told to stop.
        """
        from beo.mozart import facade
        live = facade.peer_by_jid(listener_jid)
        if live and live.get("ipAddress"):
            self.by_jid[listener_jid] = live
        return self.by_jid.get(listener_jid)

    # ---- the interface facade uses -------------------------------------
    def listeners(self) -> List[str]:
        return sorted(p.jid for p in self.role.listeners())

    def add(self, listener_jid: str) -> bool:
        peer_d = self._peer(listener_jid)
        if peer_d is None:
            log.warning("unknown listener %s: nothing by that jid has been heard on "
                        "the network", listener_jid)
            return False
        # SourceRole lists a listener from the moment its session opens, which
        # is before it plays: a second tap while the first is still under way
        # must not be reported as joined. The thread already running will.
        with self._lock:
            under_way = listener_jid in self._pending
        if under_way:
            return True
        if listener_jid in self.listeners():
            self._report(listener_jid, True)
            return True
        if self.is_mozart(listener_jid):
            return self._ask_to_join(listener_jid, peer_d)
        return self._call(listener_jid, peer_d)

    def _call(self, listener_jid: str, peer_d: dict) -> bool:
        """Bring in a listener by calling it, as one product expands to another."""
        peer = Peer(jid=listener_jid, ip=peer_d["ipAddress"], name=peer_d.get("friendlyName", ""),
                    product_type=peer_d.get("productType", ""))
        # No check of the listener's own rate: the rate a product SENDS as a
        # source is not what it accepts, and every listener accepts 44 100.
        audio = self.capture.subscribe(listener_jid)

        def drive():
            joined = False
            try:
                joined = self.role.expand(peer, self.source(), audio) is not None
                if not joined:
                    log.warning("expand to %s failed", peer.name)
                    self.capture.unsubscribe(listener_jid)
            except Exception:
                log.exception("expand to %s crashed", peer.name)
            finally:
                with self._lock:
                    self._pending.pop(listener_jid, None)
            self._report(listener_jid, joined)

        t = threading.Thread(target=drive, name="expand-" + peer.ip, daemon=True)
        with self._lock:
            self._pending[listener_jid] = t
        t.start()
        return True

    # How long a Mozart product asked to join has to open its session and
    # begin playing before the join is reported as failed.
    JOIN_WAIT_S = 20.0

    def _ask_to_join(self, listener_jid: str, peer_d: dict) -> bool:
        """Bring in a Mozart product the way the app does: ask it to join us,
        through its own API, and let it call. The app never expands to one,
        and one called the way another product is has been seen to say yes and
        play nothing."""
        name = peer_d.get("friendlyName") or listener_jid
        url = "http://%s/api/v1/beolink/join/%s" % (
            peer_d["ipAddress"], urllib.parse.quote(self.jid, safe="@."))

        def drive():
            joined = asked = False
            try:
                request = urllib.request.Request(url, data=b"", method="POST")
                with urllib.request.urlopen(request, timeout=5) as r:
                    answer = r.read().decode("utf-8", "replace")
                try:
                    answer = json.loads(answer).get("requestID", answer)
                except (ValueError, AttributeError):
                    pass
                asked = True
                log.info("asked %s to join us itself (request %s)", name, answer or "-")
                deadline = time.monotonic() + self.JOIN_WAIT_S
                while time.monotonic() < deadline:
                    if listener_jid in self.listeners():
                        joined = True
                        break
                    time.sleep(0.5)
                if not joined:
                    log.warning("%s was asked to join and did not come within %.0f s",
                                name, self.JOIN_WAIT_S)
            except (urllib.error.URLError, OSError) as e:
                log.warning("%s could not be asked to join (%s); calling it instead", name, e)
            finally:
                with self._lock:
                    self._pending.pop(listener_jid, None)
            if asked:
                self._report(listener_jid, joined)
            else:
                # Not every product announced as Mozart has the Mozart join.
                self._call(listener_jid, peer_d)

        t = threading.Thread(target=drive, name="join-" + peer_d["ipAddress"], daemon=True)
        with self._lock:
            self._pending[listener_jid] = t
        t.start()
        return True

    def accept(self, session, stanza) -> bool:
        """A product that has borrowed one of our sources opened this session
        itself and asks for the source with its own Connect. Answer it as a
        source does, with the stream first, and bring the machine to the
        source beside it. False when the source is not one of ours, so that
        the question goes on to whoever else serves the session."""
        key = stanza.tag("sourceId") or ""
        source = next((s for s in self.playable if s.key == key), None)
        if source is None:
            log.warning("a Connect from %s for %r, which is none of %s",
                        stanza.from_jid or session.peer_jid or "?", key,
                        ", ".join(s.key for s in self.playable))
            return False
        jid = stanza.from_jid or session.peer_jid or ""
        known = self._peer(jid) or {}
        peer = Peer(jid=jid, ip=session.peer_ip, name=known.get("friendlyName", ""),
                    product_type=known.get("productType", ""))
        audio = self.capture.subscribe(jid)
        # The source under its own name: the borrower lists it beside our
        # product's name, as its own source list does.
        lis = self.role.adopt(peer, session, audio, source)
        answered = self.role._handle(lis, stanza)
        # The machine is asked after the stream has somewhere to go: it takes
        # seconds to come round, and the listener is waiting for its answer.
        self._bring_machine(source.key)
        return answered

    def _bring_machine(self, key: str) -> None:
        """Bring the machine to this source, beside the caller, and remember
        when it was the machine's switching on."""
        from beo.mozart import facade

        def bring():
            if facade.ml_select_source(key):
                with self._lock:
                    self._machine_is_ours = True

        threading.Thread(target=bring, daemon=True, name="borrow-machine-" + key).start()

    def _playing_now(self) -> Optional[Experience]:
        """What the machine plays while nobody listens, for a product that
        asks what there is to join; None when it plays nothing. A product we
        have asked to join us is told of the source an expand plays, though
        the machine has not started yet: to expand is to play."""
        from beo.mozart import facade
        if not self._pending and (not facade.source_is_active() or facade._active["state"] != "started"):
            return None
        return Experience(self.source(), self.ident.full_jid(), now_playing=self._now_playing())

    def _joined(self, peer: Peer) -> None:
        log.warning("%s plays %s now", peer.name or peer.jid, self.name)
        # An expand of the app's own is reported from its thread; a listener
        # that came by itself is told of here, so the app draws it too.
        with self._lock:
            expanding = peer.jid in self._pending
        if not expanding:
            from beo.mozart import facade
            facade.listener_joined(peer.jid)

    def _left(self, peer: Peer) -> None:
        log.info("%s left", peer.name or peer.jid)
        self.capture.unsubscribe(peer.jid)
        from beo.mozart import facade
        facade.listener_left(peer.jid)
        # A machine switched on for a borrower is switched off again when the
        # last listener has gone, as a machine on a bus is when its link room
        # goes to standby. So is one whose sound a product chosen to play
        # along was, when that product turns away by itself. Otherwise one
        # switched on by the app or at the machine stays.
        with self._lock:
            removed = peer.jid in self._removing
            along = peer.jid in facade.play_on() and not removed and facade._power["value"] == "on"
            switch_off = (self._machine_is_ours or along) and not self.role.listeners()
            if switch_off:
                self._machine_is_ours = False
        if switch_off:
            from beo.mozart import facade
            log.warning("the last %s has gone; the machine is switched off",
                        "product playing along" if along else "borrower")
            facade.go_standby()

    def remove(self, listener_jid: str) -> bool:
        peer_d = self._peer(listener_jid)
        if peer_d is None:
            return False
        peer = Peer(jid=listener_jid, ip=peer_d["ipAddress"], name=peer_d.get("friendlyName", ""))
        with self._lock:
            self._removing.add(listener_jid)
        try:
            ok = self.role.unexpand(peer)
        finally:
            with self._lock:
                self._removing.discard(listener_jid)
        self.capture.unsubscribe(listener_jid)
        return ok

    def clear(self) -> None:
        for jid in self.listeners():
            self.remove(jid)

    def recognition_status(self) -> dict:
        from .recognition import ShazamHelper
        r = self.recognizer
        return {"running": r is not None, "listening": bool(r is not None and r.listening),
                "available": ShazamHelper().available()}

    def set_recognition(self, on: bool) -> None:
        """Start or stop naming what the machine plays. Stopped, nothing it
        named is shown any longer; what it looked up stays on disk."""
        from beo.mozart import facade
        with self._recognition_lock:
            if on and self.recognizer is None:
                self.recognizer = self._recognizer()
            elif not on and self.recognizer is not None:
                recognizer, self.recognizer = self.recognizer, None
                recognizer.close()
                log.info("recognition: off")
                facade.forget_recognized()

    def _recognizer(self):
        from beo.mozart import facade
        from .recognition import CACHE_PATH, Recognizer, ShazamHelper, Store
        shazam = ShazamHelper()
        if not shazam.available():
            log.warning("recognition: no Shazam environment at %s; the installer makes it when "
                        "BEO_RECOGNITION is on", shazam.python)
            return None

        def now():
            a = facade._active
            # While the product listens to another, the machine is given that
            # one's sound, and what it says of its own discs is not playing:
            # asking for their sound would take the machine off the stream.
            heard = getattr(facade._beolink_in, "listening_to", None)
            playing = a.get("source") is None and a.get("state") == "started" and not heard
            return a.get("cd"), a.get("track"), playing, facade._power.get("value") == "standby"
        return Recognizer(self.capture, now, facade.set_recognized, facade.forget_recognized,
                          shazam=shazam, store=Store(CACHE_PATH),
                          request_audio=facade.request_ml_audio).start()

    def _now_playing(self) -> Union[NowPlaying, StoredMusic]:
        """What the listeners are told plays: a disc's track as a track, with
        the words the product's own notifications use, and any other source
        of the machine by its name, as a station."""
        from beo.mozart import facade
        cd, track = facade._active.get("cd"), facade._active.get("track")
        plain = facade.plain_source(facade._active.get("source"))
        if plain is not None:
            told = facade.plain_playing(plain.slot)
            art = facade.cover_address(told["art"]) if told.get("art") else ""
            return NowPlaying(name=told.get("name") or self.name,
                              live_description=told.get("live") or plain.name,
                              image_url=art, image_size="large" if art else "",
                              image_mediatype="image/jpeg" if art else "")
        if facade.DISC_LABEL == "station":
            station, live = facade.disc_station(cd, track)
            return NowPlaying(name=station, live_description=live)
        name, artist, album, cover = facade.disc_words(cd, track)
        return StoredMusic(name=name, duration=facade.TRACK_SECONDS,
                           track_id="cd%s-%s" % (cd, track) if cd and track else "",
                           artist=artist, album=album, image_url=cover)

    def progress(self) -> None:
        """Called by the facade's ticker. PROGRESS itself is pushed by the role
        every second; here the now-playing text follows disc and track."""
        np = self._now_playing()
        if np != self.role.now_playing:
            self.role.set_now_playing(np)

    def set_state(self, state: str) -> None:
        """play | pause — mirrors the app's transport commands to the listeners."""
        if self.role.listeners():
            self.role.set_state(state)
