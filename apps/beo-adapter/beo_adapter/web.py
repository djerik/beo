"""The product in a browser: its sound, and the transport beside it.

    /web/          the page. It steers the product through api/v1 and hears
                   about it on the notification socket, the way the app does,
                   so there is one way to control the product and not two.
    /web/status    what a browser hears, whom the product listens to and what
                   plays there, and how the last join went.
    /web/source/<key>
                   POST play | pause | skip | prev to the product this one
                   listens to, which is where those keys mean something then,
                   and volume, {"level": n} or {"muted": b}, to set its volume.
    /web/sources   GET the machine's sources, {"items": [{id, name, active}]},
                   which of them plays, and the ids the page selects one by
                   through api/v1, as the app does.
    /web/play-on   GET the products that play along when this one is switched
                   on, {"jids": [...]}, and POST the same shape to choose them.
    /web/peer/<jid>/volume
                   GET a product's volume, {level, maximum, muted}, asked of
                   the product, and POST {"level": n} or {"muted": b} to set
                   it there: a speaker that plays along, turned up in its room.
    /web/settings  GET the settings the page changes, POST {"settings": {KEY:
                   value}, "force": b} to write them; the service restarts
                   when the music stops, or at once with force.
    /web/restart   POST {"force": b} to restart, or {"cancel": true}.
    /web/update    GET the version and the releases; POST update/check to ask
                   the repository, update/install {"version", "force"} to run
                   deploy/update.sh.
    /web/diagnostics, /web/support
                   GET what someone helping wants to see, and the support
                   file to download: that, the settings without secrets, the log.
    /web/recognition
                   GET whether the music is named from its sound, {enabled,
                   running, listening, available}, and POST {"enabled": b} to
                   switch it now; the choice is kept.
    /web/cover/<name>.jpg
                   a cover the product keeps, the address it gives the app
                   and other products for it. Each fetch is logged with who
                   fetched it and how long after it was kept.
    /web/covers    GET who is given the product's copy of a picture and who
                   the address it was found at, {app, remote, listeners:
                   origin|copy}, and POST any of them to change it now; the
                   choice is kept.
    /web/display   GET what the machine's display is sent, {text: full|place,
                   scroll: off|slow|normal|fast, available}, and POST either
                   or both to change it now; the choice is kept.
    /web/own, /web/radio, /web/radio/search
                   the product's own sources, and the radio's stations and
                   the directory they are found in.
    /web/datalink  GET what went each way on Datalink, and POST {"kind":
                   dl80|dl86, "value": text} to send a byte or a frame.
    /web/stream    what the product plays, encoded once for every browser
                   that listens. An <audio> element plays it, and that keeps
                   playing on a locked phone where Web Audio is stopped.

What the browser hears is what the product plays: the machine's sound,
captured, or while the product listens to another, the stream it receives.
One at a time, and a browser's connection outlives the change. ADTS and MP3
are frames that each stand alone, so a decoder carries on into the next
feed without a header to read first.

The encoder runs while somebody listens and not otherwise, and so does the
capture it reads.
"""
from __future__ import annotations

import itertools
import json
import logging
import os
import queue
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, Dict, Optional, Tuple

from beo.networklink.fps import AudioFormat, FORMAT_44100

log = logging.getLogger("beo-adapter.web")

PAGE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
PREFIX = "/web"

# The encoder's name in ffmpeg, the container it writes, and what a browser
# is told it is.
CODECS = {
    "aac": ("aac", "adts", "audio/aac"),
    "mp3": ("libmp3lame", "mp3", "audio/mpeg"),
}

# The transport of a product of the generation before Mozart, as its own API
# names it. A Mozart product takes the page's words in api/v1 directly.
BEOZONE_COMMANDS = {"play": "Play", "pause": "Pause", "skip": "Forward", "prev": "Backward",
                    "stop": "Stop"}

# How long a source's volume, once read, answers for it.
VOLUME_KEEP_S = 1.5

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".webmanifest": "application/manifest+json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}


def _room_names_file() -> str:
    from .radio import STATIONS_FILE
    return os.path.join(os.path.dirname(STATIONS_FILE), "link-rooms.json")


def room_names(path: Optional[str] = None) -> dict:
    """The names the owner gave the link rooms, by their address in hex."""
    try:
        with open(path or _room_names_file(), encoding="utf-8") as f:
            names = json.load(f)
        return {str(k): str(v) for k, v in names.items()} if isinstance(names, dict) else {}
    except (OSError, ValueError):
        return {}


def name_room(address: int, name: str, path: Optional[str] = None) -> None:
    """Name a link room by its address on the bus; an empty name takes the name away."""
    if not 0 <= address <= 0xFF:
        raise ValueError("an address on the bus is a byte")
    path = path or _room_names_file()
    names = room_names(path)
    name = " ".join(name.split())[:24]
    if name:
        names["%02x" % address] = name
    else:
        names.pop("%02x" % address, None)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".new", "w", encoding="utf-8") as f:
        json.dump(names, f)
    os.replace(path + ".new", path)


class Encoder:
    """One ffmpeg: PCM in, encoded frames out to ``on_chunk`` as they come.

    Written to through a queue of its own, so a stalled encoder makes the
    stream lose blocks and never holds up the thread that delivers them,
    which may be the one that receives from another product.
    """

    def __init__(self, fmt: AudioFormat, codec: str, bitrate: str,
                 on_chunk: Callable[[bytes], None], *, popen=subprocess.Popen, depth: int = 64):
        self.fmt, self.codec, self.bitrate = fmt, codec, bitrate
        self.on_chunk = on_chunk
        # Told when the encoder ends without being stopped.
        self.on_end: Callable[[], None] = lambda: None
        self.popen = popen
        self.q: "queue.Queue" = queue.Queue(maxsize=depth)
        self.proc = None
        self._stop = threading.Event()

    def argv(self) -> list:
        encoder, muxer, _ = CODECS[self.codec]
        return ["ffmpeg", "-hide_banner", "-loglevel", "error",
                "-f", "s16le", "-ar", str(self.fmt.rate_hz), "-ac", str(self.fmt.channels),
                "-i", "pipe:0",
                "-c:a", encoder, "-b:a", self.bitrate, "-ar", str(self.fmt.rate_hz),
                "-flush_packets", "1", "-f", muxer, "pipe:1"]

    def start(self) -> "Encoder":
        """OSError when there is no ffmpeg to start."""
        self.proc = self.popen(self.argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL)
        threading.Thread(target=self._write, args=(self.proc,), daemon=True,
                         name="web-encode-in").start()
        threading.Thread(target=self._read, args=(self.proc,), daemon=True,
                         name="web-encode-out").start()
        log.info("encoding %s at %s for the browsers", self.codec, self.bitrate)
        return self

    def write(self, pcm: bytes) -> None:
        try:
            self.q.put_nowait(pcm)
        except queue.Full:
            try:
                self.q.get_nowait()
                self.q.put_nowait(pcm)
            except (queue.Empty, queue.Full):
                pass

    def _write(self, proc) -> None:
        while not self._stop.is_set():
            try:
                pcm = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                proc.stdin.write(pcm)
                proc.stdin.flush()
            except (OSError, ValueError):
                return

    def _read(self, proc) -> None:
        while True:
            try:
                chunk = proc.stdout.read1(4096)
            except (OSError, ValueError):
                chunk = b""
            if not chunk:
                break
            self.on_chunk(chunk)
        if not self._stop.is_set():
            log.error("the encoder ended by itself; the browsers are let go")
            self.on_end()

    def stop(self) -> None:
        self._stop.set()
        proc, self.proc = self.proc, None
        if proc is None:
            return
        proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            log.error("the encoder could not be killed, pid %d", proc.pid)


class _Client:
    """One browser's share of the stream. ``read`` gives the next chunk,
    None while there is none yet, and raises EOFError once it is over."""

    END = object()

    def __init__(self, stream: "WebStream", key: int, q: "queue.Queue"):
        self.stream, self.key, self.q = stream, key, q

    def read(self, timeout: float = 1.0) -> Optional[bytes]:
        try:
            item = self.q.get(timeout=timeout)
        except queue.Empty:
            return None
        if item is self.END:
            raise EOFError
        return item

    def close(self) -> None:
        self.stream._leave(self.key)


class _NetworkFeed:
    """The stream the product receives, as one more output of BeolinkIn's."""

    def __init__(self, stream: "WebStream"):
        self.stream = stream

    def write(self, block) -> None:
        self.stream._network_block(self, block.pcm)

    def stop(self) -> None:
        self.stream._network_ended(self)


class WebStream:
    """The product's sound for the browsers, from whichever feed plays now.

    ``machine`` is the Fanout of the machine's capture, or None where there
    is none; the browsers then hear silence until another product plays to
    this one. ``on_machine`` asks the machine to put its sound on the bus,
    as an expand does, when the capture is started for a browser.
    """

    def __init__(self, fmt: AudioFormat = FORMAT_44100, *, codec: str = "aac",
                 bitrate: str = "256k", popen=subprocess.Popen, client_depth: int = 256):
        if codec not in CODECS:
            raise ValueError("no such format %r; the choices are %s" % (codec, ", ".join(CODECS)))
        self.fmt, self.codec, self.bitrate = fmt, codec, bitrate
        self.popen = popen
        self.client_depth = client_depth
        self.machine = None
        self.on_machine: Optional[Callable[[], object]] = None
        # BeolinkIn, where the product can listen to another.
        self.listening = None
        # remote_service.AppApi, for pairing and forgetting a Beoremote One.
        self.remotes = None
        # The covers the product keeps, handed out under /web/cover/.
        self.covers = None
        # radio.Stations, the stations the product's Radio plays.
        self.stations = None
        # datalink.Datalink, the wire to a record player or a music system.
        self.datalink = None
        self.urlopen = urllib.request.urlopen
        # A product's volume by its address, and when it was asked.
        self._volumes: Dict[str, Tuple[float, Optional[dict]]] = {}
        self._clients: Dict[int, "queue.Queue"] = {}
        self._ids = itertools.count(1)
        self._network: Optional[_NetworkFeed] = None
        self._encoder: Optional[Encoder] = None
        self._feeding: Optional[threading.Event] = None
        self._lock = threading.Lock()
        # The service's restart, when the owner has changed a setting.
        from . import admin
        self.restarter = admin.Restarter(self.quiet)

    @property
    def content_type(self) -> str:
        return CODECS[self.codec][2]

    @property
    def feed(self) -> str:
        """network | machine | silence: what a browser would hear now."""
        if self._network is not None:
            return "network"
        return "machine" if self.machine is not None else "silence"

    # ---- browsers ---------------------------------------------------------
    def connect(self) -> _Client:
        """OSError when the encoder cannot be started."""
        q: "queue.Queue" = queue.Queue(maxsize=self.client_depth)
        with self._lock:
            key = next(self._ids)
            if self._encoder is None:
                encoder = Encoder(self.fmt, self.codec, self.bitrate, self._distribute,
                                  popen=self.popen)
                encoder.on_end = lambda: self._encoder_ended(encoder)
                self._encoder = encoder.start()
                self._feed()
            self._clients[key] = q
        log.info("a browser listens (%d now), to the %s", len(self._clients), self.feed)
        return _Client(self, key, q)

    def _leave(self, key: int) -> None:
        with self._lock:
            if self._clients.pop(key, None) is None:
                return
            remaining = len(self._clients)
            encoder = None
            if not remaining:
                encoder, self._encoder = self._encoder, None
                self._feed()
        log.info("a browser stopped listening (%d now)", remaining)
        if encoder is not None:
            encoder.stop()

    def _distribute(self, chunk: bytes) -> None:
        with self._lock:
            qs = list(self._clients.values())
        for q in qs:
            try:
                q.put_nowait(chunk)
            except queue.Full:
                # A browser that does not keep up loses the oldest frames and
                # nobody else's. The decoder finds the next frame by itself.
                try:
                    q.get_nowait()
                    q.put_nowait(chunk)
                except (queue.Empty, queue.Full):
                    pass

    def _encoder_ended(self, encoder: Encoder) -> None:
        """The browsers are let go, and the next to connect starts a new one."""
        with self._lock:
            if self._encoder is not encoder:
                return
            self._encoder = None
            self._feed()
            qs = list(self._clients.values())
        encoder.stop()
        for q in qs:
            while True:
                try:
                    q.put_nowait(_Client.END)
                    break
                except queue.Full:
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass

    # ---- the feeds ----------------------------------------------------------
    def open(self, now_ns=None) -> _NetworkFeed:
        """The product receives a stream from now on: the browsers hear it.
        Shaped like Speaker.open, so BeolinkIn adds the browsers as an output
        beside its sound cards. The network's clock is not used: a browser
        plays what arrives, as it arrives."""
        sink = _NetworkFeed(self)
        with self._lock:
            self._network = sink
            self._feed()
        log.info("the browsers hear the stream the product receives")
        return sink

    def _network_block(self, sink: _NetworkFeed, pcm: bytes) -> None:
        encoder = self._encoder
        if self._network is sink and encoder is not None:
            encoder.write(pcm)

    def _network_ended(self, sink: _NetworkFeed) -> None:
        with self._lock:
            if self._network is not sink:
                return
            self._network = None
            self._feed()
        log.info("the browsers hear the %s again", self.feed)

    def _feed(self) -> None:
        """Start the feed that plays now and end the one that did. Called
        under the lock. Only the machine's needs a thread: the received
        stream is pushed in by the receiver."""
        if self._feeding is not None:
            self._feeding.set()
            self._feeding = None
        if self._encoder is None or self._network is not None:
            return
        stop = self._feeding = threading.Event()
        threading.Thread(target=self._feed_machine, args=(self._encoder, stop), daemon=True,
                         name="web-machine").start()

    def _feed_machine(self, encoder: Encoder, stop: threading.Event) -> None:
        # A key of its own per run: the run that ends unsubscribes after the
        # next has subscribed, and must not take the next one's queue with it.
        fanout, key = self.machine, "web-%d" % id(stop)
        sub = fanout.subscribe(key) if fanout is not None else None
        if sub is not None and self.on_machine is not None:
            try:
                self.on_machine()
            except Exception:      # noqa: BLE001
                log.exception("asking the machine for its sound failed")
        try:
            if sub is None:
                # Silence keeps the browsers' connections open until there is
                # something to hear.
                silence = bytes(self.fmt.payload_bytes)
                next_at = time.perf_counter()
                while not stop.is_set():
                    encoder.write(silence)
                    next_at += self.fmt.interval_s
                    stop.wait(max(0.0, next_at - time.perf_counter()))
                return
            while not stop.is_set():
                pcm = sub.read_block()
                if pcm is not None:
                    encoder.write(pcm)
        finally:
            if sub is not None:
                fanout.unsubscribe(key)

    def status(self) -> dict:
        listening = self.listening
        current = getattr(getattr(listening, "role", None), "current", None)
        return {"feed": self.feed,
                "listeningTo": current.source_jid if current is not None else None,
                "playing": getattr(listening, "playing", None) if current is not None else None,
                "sourceState": getattr(listening, "source_state", "") if current is not None else "",
                "sourceVolume": self.source_volume() if current is not None else None,
                "join": getattr(listening, "last_join", None)}

    def quiet(self) -> bool:
        """Nothing plays, nobody listens to this product, and it listens to nobody."""
        from beo.mozart import facade
        current = getattr(getattr(self.listening, "role", None), "current", None)
        return (facade._active.get("state") != "started" and not facade._beolink_listeners
                and current is None)

    def diagnostics(self) -> dict:
        """What someone helping the owner wants to see first."""
        from beo.mozart import facade
        from . import admin
        out = facade._beolink_out
        clock = getattr(getattr(out, "role", None), "clock", None)
        mirror = getattr(self.listening, "configuration", None)
        current = getattr(getattr(self.listening, "role", None), "current", None)
        configuration = None
        if mirror is not None:
            configuration = {"heldBy": mirror.held_by, "products": len(mirror.entries()),
                             "ours": getattr(mirror, "_own_state", None)}
        return {
            "version": _version_now(),
            "product": facade.FRIENDLY, "jid": "%s.%s.%s" % (facade.TYPE_NUMBER, facade.ITEM_NUMBER,
                                                             facade.SERIAL),
            "productType": facade.PRODUCT_TYPE, "hostname": facade.HOSTNAME.rstrip("."),
            "networkLinkJid": facade.nl_jid().split("@")[0],
            "networkLinkProductType": facade.nl_product_type(),
            "proxyMasterLinkType": facade.PROXY_ML_TYPE,
            "state": facade._active.get("state"), "power": facade._power.get("value"),
            "disc": facade._active.get("cd"), "track": facade._active.get("track"),
            "listeners": list(facade._beolink_listeners),
            "listeningTo": current.source_jid if current is not None else None,
            "peers": len(facade.peers()),
            "ptp": clock.status() if hasattr(clock, "status") else None,
            "configuration": configuration,
            "recognition": facade.recognition(),
            "covers": facade.covers(),
            "tools": admin.tools(),
            "restartPending": self.restarter.pending,
        }

    def _serve_own(self, request, name: str) -> None:
        """The product's own sources and the radio's stations."""
        from . import admin, own_sources, radio
        post = request.command != "GET"
        try:
            asked = json.loads(getattr(request, "body", b"") or b"{}") if post else {}
        except ValueError:
            asked = None
        if post and not isinstance(asked, dict):
            return _send(request, 400, "text/plain", b"")

        def answer(body, code=200):
            _send(request, code, "application/json", json.dumps(body).encode())

        env = admin.read_env()
        stations = self.stations or radio.Stations()
        if name == "own" and not post:
            from .switches import card_of, card_switches, datalink_input
            inputs = admin.capture_cards()
            switches = {d: card_switches(card_of(d)) for d in inputs}
            return answer({"rows": own_sources.own_rows(), "inputs": inputs,
                           "switches": switches,
                           "socket": {d: datalink_input(d, "beogram", switches[d]) for d in inputs},
                           "datalink": env.get("BEO_DATALINK", "") or "off",
                           "outputs": admin.sound_cards(),
                           "aux": env.get("BEO_AUX_DEVICE", ""),
                           "center": admin.source_center_on(env.get("BEO_SOURCE_CENTER", ""))})
        if name == "own":
            aux = str(asked.get("aux") or "").strip()
            outputs = admin.sound_cards()
            try:
                if aux and aux not in outputs and aux != env.get("BEO_AUX_DEVICE", ""):
                    raise ValueError("there is no output called %s" % aux)
                rows = own_sources.check(asked.get("rows") or {}, inputs=admin.capture_cards(),
                                         aux_outputs=[aux] if aux else [],
                                         center=admin.source_center_on(
                                             env.get("BEO_SOURCE_CENTER", "")))
                own_sources.write_own(rows)
                if aux != env.get("BEO_AUX_DEVICE", ""):
                    admin.write_env({"BEO_AUX_DEVICE": aux})
            except ValueError as e:
                return answer({"error": str(e)}, 400)
            except OSError as e:
                return answer({"error": "not written: %s" % e}, 500)
            return answer({"rows": own_sources.own_rows(), "restart": True})
        def radio_state():
            # Whether the product plays the radio now: a station picked on
            # the page then plays on it, and is otherwise only heard there.
            from beo.mozart import facade
            ml = facade._ml
            return dict(stations.state(), playing=getattr(ml, "active", None) == own_sources.RADIO
                        and not getattr(ml, "paused", False))

        if name == "radio" and not post:
            return answer(radio_state())
        if name == "radio":
            if "number" in asked:
                ok = isinstance(asked["number"], int) and stations.select(asked["number"])
                return answer(radio_state(), 200 if ok else 400)
            if not isinstance(asked.get("stations"), list):
                return _send(request, 400, "text/plain", b"")
            stations.replace(asked["stations"])
            return answer(radio_state())
        if name == "datalink":
            wire = self.datalink
            if not post:
                return answer(wire.state() if wire is not None else {"interface": None})
            if wire is None:
                return answer({"error": "Datalink is off"}, 409)
            from .datalink import parse_frame
            try:
                kind = str(asked.get("kind") or wire.kind)
                wire.send(kind, parse_frame(kind, str(asked.get("value") or "")))
            except (ValueError, TypeError) as e:
                return answer({"error": str(e)}, 400)
            except OSError as e:
                return answer({"error": str(e)}, 502)
            return answer(wire.state())
        if name == "radio/search":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(request.path).query)
            words = (query.get("q") or [""])[0].strip()
            if not words:
                return answer({"stations": []})
            try:
                return answer({"stations": radio.search(words)})
            except OSError as e:
                return answer({"error": str(e)}, 502)
        return _send(request, 404, "text/plain", b"")

    def _serve_admin(self, request, name: str) -> bool:
        """Settings, restart, update and support. True when the route was one of them."""
        from . import admin
        post = request.command != "GET"
        try:
            asked = json.loads(getattr(request, "body", b"") or b"{}") if post else {}
        except ValueError:
            asked = None
        if post and not isinstance(asked, dict):
            _send(request, 400, "text/plain", b"")
            return True

        def answer(body, code=200):
            _send(request, code, "application/json", json.dumps(body).encode())

        if name == "settings" and not post:
            answer({"settings": admin.settings(), "restartPending": self.restarter.pending,
                    "quiet": self.quiet()})
        elif name == "settings":
            try:
                changes = admin.changes_for(asked.get("settings") or {})
            except ValueError as e:
                answer({"error": str(e)}, 400)
                return True
            restart = "none"
            if changes:
                try:
                    admin.write_env(changes)
                except OSError as e:
                    answer({"error": "the settings could not be written: %s" % e}, 500)
                    return True
                log.warning("settings changed on the page: %s", ", ".join(sorted(changes)))
                restart = self.restarter.request(bool(asked.get("force")))
            answer({"settings": admin.settings(), "restart": restart,
                    "restartPending": self.restarter.pending})
        elif name == "restart" and post:
            if asked.get("cancel"):
                self.restarter.cancel()
                answer({"restart": "none", "restartPending": False})
            else:
                answer({"restart": self.restarter.request(bool(asked.get("force"))),
                        "restartPending": self.restarter.pending})
        elif name == "update" and not post:
            answer(dict(admin.update_state(version=_version_now()), quiet=self.quiet()))
        elif name == "update/check" and post:
            error = admin.fetch_versions()
            answer(dict(admin.update_state(version=_version_now()), quiet=self.quiet(), error=error))
        elif name == "update/install" and post:
            if not asked.get("force") and not self.quiet():
                answer({"error": "playing"}, 409)
                return True
            error = admin.start_update(str(asked.get("version") or ""), bool(asked.get("force")))
            answer({"error": error} if error else {"started": True}, 409 if error else 200)
        elif name == "diagnostics" and not post:
            answer(dict(self.diagnostics(), log=admin.journal(150)))
        elif name == "support" and not post:
            body = admin.support_file(self.diagnostics()).encode()
            request.send_response(200)
            request.send_header("Content-Type", "text/plain; charset=utf-8")
            request.send_header("Content-Disposition", 'attachment; filename="beo-support.txt"')
            request.send_header("Content-Length", str(len(body)))
            request.send_header("Cache-Control", "no-cache")
            request.end_headers()
            request.wfile.write(body)
        else:
            return False
        return True

    def command_source(self, command: str) -> int:
        """Send a transport key to the product this one listens to. The HTTP
        status to answer the browser with: 409 when nothing is listened to."""
        if command not in BEOZONE_COMMANDS:
            return 404
        ip = self._source_ip()
        if not ip:
            return 409
        return self._send_to(ip, command, [
            ("POST", ":8080/BeoZone/Zone/Stream/" + BEOZONE_COMMANDS[command], {}),
            ("POST", "/api/v1/playback/command/" + command, {})])

    def source_volume(self) -> Optional[dict]:
        """The volume of the product this one listens to: level, top, muted.

        Asked of the source itself, because it tells its listeners its volume
        once, on joining, and not when it changes.
        """
        ip = self._source_ip()
        return self.volume_of(ip) if ip else None

    def volume_of(self, ip: str) -> Optional[dict]:
        """A product's volume, asked of the product: level, top, muted. Kept a
        moment, since every browser asks every few seconds."""
        at, kept = self._volumes.get(ip, (0.0, None))
        if time.monotonic() - at < VOLUME_KEEP_S:
            return kept
        volume = None
        body = self._read(ip, ":8080/BeoZone/Zone/Sound/Volume/Speaker")
        if body and "speaker" in body:
            sp = body["speaker"]
            volume = {"level": sp["level"], "maximum": sp["range"]["maximum"],
                      "muted": bool(sp["muted"])}
        else:
            body = self._read(ip, "/api/v1/sound/volume")
            if body and "level" in body:
                volume = {"level": body["level"]["level"], "maximum": body["maximum"]["level"],
                          "muted": bool(body["muted"]["muted"])}
        self._volumes[ip] = (time.monotonic(), volume)
        return volume

    def _read(self, ip: str, route: str) -> Optional[dict]:
        try:
            with self.urlopen("http://%s%s" % (ip, route), timeout=2) as r:
                return json.loads(r.read())
        except (urllib.error.URLError, OSError, ValueError, KeyError):
            return None

    def set_source_volume(self, level=None, muted=None) -> int:
        """Set the volume of the product this one listens to: the room that
        plays, which is what a listener in a browser turns up and down."""
        ip = self._source_ip()
        return self.set_volume_of(ip, level, muted) if ip else 409

    def set_volume_of(self, ip: str, level=None, muted=None) -> int:
        """Set a product's volume, on the product: a speaker that plays along
        is turned up and down in its own room."""
        self._volumes.pop(ip, None)
        if level is not None:
            return self._send_to(ip, "volume %s" % level, [
                ("PUT", ":8080/BeoZone/Zone/Sound/Volume/Speaker/Level", {"level": int(level)}),
                ("POST", "/api/v1/sound/volume/level", {"level": int(level)})])
        if muted is not None:
            return self._send_to(ip, "mute %s" % muted, [
                ("PUT", ":8080/BeoZone/Zone/Sound/Volume/Speaker/Muted", {"muted": bool(muted)}),
                ("POST", "/api/v1/sound/volume/mute", {"muted": bool(muted)})])
        return 400

    def _send_to(self, ip: str, what: str, routes) -> int:
        """The first route the product takes. The older products answer on
        8080 and a Mozart product on 80, and only one of them has the route."""
        for method, route, body in routes:
            url = "http://%s%s" % (ip, route)
            req = urllib.request.Request(url, data=json.dumps(body).encode(), method=method,
                                         headers={"Content-Type": "application/json"})
            try:
                with self.urlopen(req, timeout=3):
                    log.info("%s sent to %s", what, url)
                    return 200
            except (urllib.error.URLError, OSError) as e:
                log.info("%s not taken at %s (%s)", what, url, e)
        return 502

    def _peer_ip(self, jid: str) -> Optional[str]:
        from beo.mozart import facade
        return facade.peer_by_jid(urllib.parse.unquote(jid)).get("ipAddress")

    def _source_ip(self) -> Optional[str]:
        from beo.mozart import facade
        current = getattr(getattr(self.listening, "role", None), "current", None)
        if current is None:
            return None
        return facade.peer_by_jid(current.source_jid).get("ipAddress")

    # ---- HTTP ---------------------------------------------------------------
    def serve(self, request, path: str) -> None:
        """Every GET under /web, through the facade's request handler."""
        if path == PREFIX and not request.path.split("?", 1)[0].endswith("/"):
            # The page's own links are relative to the directory.
            request.send_response(301)
            request.send_header("Location", PREFIX + "/")
            request.send_header("Content-Length", "0")
            request.end_headers()
            return
        name = path[len(PREFIX):].lstrip("/") or "index.html"
        if name in ADMIN_ROUTES and self._serve_admin(request, name):
            return
        if name in OWN_ROUTES:
            return self._serve_own(request, name)
        if request.command != "GET":
            if name == "recognition":
                from beo.mozart import facade
                try:
                    wanted = json.loads(getattr(request, "body", b"") or b"{}").get("enabled")
                except (ValueError, AttributeError):
                    wanted = None
                if not isinstance(wanted, bool):
                    return _send(request, 400, "text/plain", b"")
                return _send(request, 200, "application/json",
                             json.dumps(facade.set_recognition(wanted)).encode())
            if name == "covers":
                from beo.mozart import facade
                try:
                    wanted = json.loads(getattr(request, "body", b"") or b"{}")
                    if not isinstance(wanted, dict):
                        raise ValueError(wanted)
                    chosen = facade.set_covers(wanted)
                except (ValueError, AttributeError):
                    return _send(request, 400, "text/plain", b"")
                return _send(request, 200, "application/json", json.dumps(chosen).encode())
            if name == "display":
                from beo.mozart import facade
                try:
                    wanted = json.loads(getattr(request, "body", b"") or b"{}")
                    shown = facade.set_display(wanted.get("text"), wanted.get("scroll"))
                except (ValueError, AttributeError, TypeError):
                    return _send(request, 400, "text/plain", b"")
                return _send(request, 200, "application/json", json.dumps(shown).encode())
            if name == "play-on":
                from beo.mozart import facade
                try:
                    wanted = json.loads(getattr(request, "body", b"") or b"{}").get("jids")
                except (ValueError, AttributeError):
                    wanted = None
                if not isinstance(wanted, list):
                    return _send(request, 400, "text/plain", b"")
                body = json.dumps({"jids": facade.set_play_on(wanted)}).encode()
                return _send(request, 200, "application/json", body)
            if name.startswith("peer/") and name.endswith("/volume"):
                ip = self._peer_ip(name[len("peer/"):-len("/volume")])
                if not ip:
                    return _send(request, 404, "text/plain", b"")
                try:
                    wanted = json.loads(getattr(request, "body", b"") or b"{}")
                except ValueError:
                    return _send(request, 400, "text/plain", b"")
                code = self.set_volume_of(ip, wanted.get("level"), wanted.get("muted"))
                return _send(request, code, "application/json", b"{}")
            if name == "source/volume":
                try:
                    wanted = json.loads(getattr(request, "body", b"") or b"{}")
                except ValueError:
                    return _send(request, 400, "text/plain", b"")
                code = self.set_source_volume(wanted.get("level"), wanted.get("muted"))
                return _send(request, code, "application/json", b"{}")
            if name == "remotes/pair" and self.remotes is not None:
                started = self.remotes.pairing.start(done=self.remotes._done)
                return _send(request, 200 if started else 409, "application/json", b"{}")
            if name == "remotes/forget" and self.remotes is not None:
                try:
                    address = json.loads(getattr(request, "body", b"") or b"{}").get("address")
                except (ValueError, AttributeError):
                    address = None
                if not isinstance(address, str) or not self.remotes.pairing.forget(address):
                    return _send(request, 404, "text/plain", b"")
                self.remotes.changed()
                return _send(request, 200, "application/json", b"{}")
            if name.startswith("source/"):
                code = self.command_source(name[len("source/"):])
                return _send(request, code, "application/json", b"{}")
            if name == "linkrooms/search":
                from beo.mozart import facade
                started = facade._ml is not None and facade._ml.find_link_rooms()
                return _send(request, 202 if started else 409, "application/json", b"{}")
            if name == "linkrooms/name":
                try:
                    wanted = json.loads(getattr(request, "body", b"") or b"{}")
                    name_room(int(wanted.get("address")), str(wanted.get("name") or ""))
                except (ValueError, TypeError) as e:
                    return _send(request, 400, "application/json",
                                 json.dumps({"error": str(e)}).encode())
                except OSError as e:
                    return _send(request, 500, "application/json",
                                 json.dumps({"error": str(e)}).encode())
                return _send(request, 200, "application/json", b"{}")
            if name == "linkrooms/on":
                from beo.mozart import facade
                try:
                    wanted = json.loads(getattr(request, "body", b"") or b"{}")
                    facade._ml.switch_on_link_room(int(wanted.get("address")),
                                                   str(wanted.get("source") or "N.MUSIC"))
                except (ValueError, TypeError, AttributeError) as e:
                    return _send(request, 400, "application/json",
                                 json.dumps({"error": str(e)}).encode())
                return _send(request, 200, "application/json", b"{}")
            return _send(request, 405, "text/plain", b"")
        if name == "stream":
            return self._serve_stream(request)
        if name == "status":
            return _send(request, 200, "application/json", json.dumps(self.status()).encode())
        if name.startswith("cover/"):
            found = self.covers.path(name[len("cover/"):]) if self.covers is not None else None
            if found is not None:
                since = self.covers.since_kept(name[len("cover/"):])
                log.info("cover %s fetched by %s, %s after it was kept", name[len("cover/"):],
                         (getattr(request, "client_address", None) or ("?",))[0],
                         "%.1f s" % since if since is not None else "longer than the product has run")
            return _serve_cover(request, found)
        if name == "covers":
            from beo.mozart import facade
            return _send(request, 200, "application/json", json.dumps(facade.covers()).encode())
        if name == "play-on":
            from beo.mozart import facade
            return _send(request, 200, "application/json",
                         json.dumps({"jids": facade.play_on()}).encode())
        if name == "recognition":
            from beo.mozart import facade
            return _send(request, 200, "application/json", json.dumps(facade.recognition()).encode())
        if name == "display":
            from beo.mozart import facade
            return _send(request, 200, "application/json", json.dumps(facade.display()).encode())
        if name.startswith("peer/") and name.endswith("/volume"):
            ip = self._peer_ip(name[len("peer/"):-len("/volume")])
            if not ip:
                return _send(request, 404, "text/plain", b"")
            return _send(request, 200, "application/json", json.dumps(self.volume_of(ip)).encode())
        if name == "remotes":
            if self.remotes is None:
                return _send(request, 404, "text/plain", b"")
            pairing = self.remotes.pairing
            body = {"items": pairing.remotes(), "state": pairing.state}
            return _send(request, 200, "application/json", json.dumps(body).encode())
        if name == "sources":
            from beo.mozart import facade
            return _send(request, 200, "application/json",
                         json.dumps({"items": facade.source_choices()}).encode())
        if name == "linkrooms":
            from beo.mozart import facade
            found = (facade._ml.link_rooms() if facade._ml is not None
                     else facade.MlBackend().link_rooms())
            names = room_names()
            found = dict(found, rooms=[dict(r, name=names.get("%02x" % r["address"], ""))
                                       for r in found.get("rooms", [])])
            return _send(request, 200, "application/json", json.dumps(found).encode())
        return _serve_file(request, name)

    def _serve_stream(self, request) -> None:
        try:
            client = self.connect()
        except OSError as e:
            log.error("no stream for the browser: the encoder did not start (%s). "
                      "Is ffmpeg installed?", e)
            return _send(request, 503, "text/plain", b"the encoder did not start")
        # A stream has no length: it ends when the connection does.
        request.close_connection = True
        try:
            request.send_response(200)
            request.send_header("Content-Type", self.content_type)
            request.send_header("Cache-Control", "no-cache, no-store")
            request.send_header("Connection", "close")
            request.end_headers()
            while True:
                chunk = client.read()
                if chunk is not None:
                    request.wfile.write(chunk)
        except (EOFError, OSError):
            pass
        finally:
            client.close()


def _serve_cover(request, path: Optional[str]) -> None:
    """A kept cover. Its name is made from where it was found, so it never
    changes and may be kept by whoever shows it."""
    if path is None:
        return _send(request, 404, "text/plain", b"")
    with open(path, "rb") as f:
        body = f.read()
    request.send_response(200)
    request.send_header("Content-Type", "image/jpeg")
    request.send_header("Content-Length", str(len(body)))
    request.send_header("Cache-Control", "max-age=31536000, immutable")
    request.end_headers()
    request.wfile.write(body)


def _serve_file(request, name: str) -> None:
    """One of the page's own files, and nothing outside them."""
    ext = os.path.splitext(name)[1]
    found = "/" not in name and ext in STATIC_TYPES and os.path.isfile(os.path.join(PAGE_DIR, name))
    if not found:
        return _send(request, 404, "text/plain", b"")
    with open(os.path.join(PAGE_DIR, name), "rb") as f:
        _send(request, 200, STATIC_TYPES[ext], f.read())


def _version_now() -> str:
    from .admin import version
    return version()


OWN_ROUTES = ("own", "radio", "radio/search", "datalink")
ADMIN_ROUTES = ("settings", "restart", "update", "update/check", "update/install",
                "diagnostics", "support")


def _send(request, code: int, content_type: str, body: bytes) -> None:
    request.send_response(code)
    request.send_header("Content-Type", content_type)
    request.send_header("Content-Length", str(len(body)))
    # Small, and changed with every release or every second: always asked for again.
    request.send_header("Cache-Control", "no-cache")
    request.end_headers()
    request.wfile.write(body)


__all__ = ["CODECS", "Encoder", "WebStream"]
