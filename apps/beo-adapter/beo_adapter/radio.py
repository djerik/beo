"""Internet radio: the stations the owner keeps, found in Radio Browser, and
one station's stream as the product's sound.

A station is found by name in Radio Browser, an open directory of stations,
and kept in a list whose place is its number: a digit picks it. Its stream
is decoded by ffmpeg, whatever it is, into the link's one rate. A stream that
says what plays in it, as most do, says it between the blocks of sound;
that is read out before the sound goes to ffmpeg, and becomes the artist and
title other products show.
"""
from __future__ import annotations

import collections
import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from typing import Callable, Dict, List, Optional

from beo.networklink.fps import AudioFormat

log = logging.getLogger("beo-adapter.radio")

STATIONS_FILE = os.environ.get("BEO_RADIO_FILE", "/etc/beo/radio.json")
USER_AGENT = "beo-adapter ( https://github.com/djerik/beo )"
# Radio Browser's servers; any of them answers for all.
DIRECTORY = ("https://de1.api.radio-browser.info", "https://fi1.api.radio-browser.info",
             "https://at1.api.radio-browser.info")
SEARCH_LIMIT = 30


def search(name: str, *, opener=urllib.request.urlopen, timeout: float = 8.0) -> List[dict]:
    """Stations by name, the most listened to first, the ones that work only."""
    query = urllib.parse.urlencode({"name": name, "limit": SEARCH_LIMIT, "hidebroken": "true",
                                    "order": "clickcount", "reverse": "true"})
    last = None
    for server in DIRECTORY:
        req = urllib.request.Request("%s/json/stations/search?%s" % (server, query),
                                     headers={"User-Agent": USER_AGENT})
        try:
            with opener(req, timeout=timeout) as r:
                found = json.loads(r.read().decode("utf-8", "replace"))
            return [station(s) for s in found if s.get("url_resolved") or s.get("url")]
        except (OSError, ValueError) as e:
            last = e
    raise OSError("Radio Browser did not answer: %s" % last)


def station(found: dict) -> dict:
    """A station as it is kept: what plays it and what it is called."""
    return {"name": str(found.get("name") or "").strip()[:60],
            "url": found.get("url_resolved") or found.get("url") or "",
            "logo": found.get("favicon") or "",
            "codec": found.get("codec") or "", "bitrate": int(found.get("bitrate") or 0),
            "country": found.get("countrycode") or "", "id": found.get("stationuuid") or ""}


class Stations:
    """The stations the owner keeps, in order, and the one that was played last."""

    def __init__(self, path: Optional[str] = None):
        self.path = path or STATIONS_FILE
        self.items: List[dict] = []
        self.index = 0
        self._lock = threading.Lock()
        # Called when another station is to play.
        self.on_change: Optional[Callable[[], None]] = None
        try:
            with open(self.path, encoding="utf-8") as f:
                kept = json.load(f)
            self.items = [s for s in kept.get("stations", []) if s.get("url")]
            self.index = int(kept.get("current", 0))
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log.warning("the stations in %s could not be read: %s", self.path, e)
        self.index = self.index if 0 <= self.index < len(self.items) else 0

    def _save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path + ".new", "w", encoding="utf-8") as f:
                json.dump({"stations": self.items, "current": self.index}, f)
            os.replace(self.path + ".new", self.path)
        except OSError as e:
            log.warning("the stations are not kept: %s", e)

    @property
    def current(self) -> Optional[dict]:
        with self._lock:
            return self.items[self.index] if self.items else None

    def url(self) -> str:
        now = self.current
        return now["url"] if now else ""

    def state(self) -> dict:
        with self._lock:
            return {"stations": list(self.items), "current": self.index}

    def replace(self, items: List[dict]) -> None:
        """The list as the page sent it; the station that plays stays where it went."""
        kept = [station(s) if "url_resolved" in s else
                {k: s.get(k, "") for k in ("name", "url", "logo", "codec", "bitrate", "country", "id")}
                for s in items if isinstance(s, dict) and str(s.get("url") or s.get("url_resolved")
                                                                or "").startswith(("http://", "https://"))]
        with self._lock:
            playing = self.items[self.index]["url"] if self.items else ""
            self.items = kept
            urls = [s["url"] for s in kept]
            self.index = urls.index(playing) if playing in urls else 0
            self._save()

    def select(self, number: int) -> bool:
        """Play the station at this place in the list, counted from 1."""
        with self._lock:
            if not 1 <= number <= len(self.items):
                return False
            changed = self.index != number - 1
            self.index = number - 1
            self._save()
        if changed and self.on_change is not None:
            self.on_change()
        return True

    def step(self, by: int) -> None:
        with self._lock:
            n = len(self.items)
        if n:
            self.select((self.index + by) % n + 1)


_TITLE = re.compile(r"StreamTitle='(.*?)';", re.S)


def icy_title(block: bytes) -> Optional[str]:
    """What plays, from a stream's metadata block; None when it says nothing of
    it. Many stations still send it in Latin-1 rather than UTF-8."""
    try:
        text = block.decode("utf-8")
    except UnicodeDecodeError:
        text = block.decode("latin-1")
    m = _TITLE.search(text)
    return " ".join(m.group(1).split())[:200] if m else None


class RadioInput:
    """A station's stream as blocks of the link's format, one per interval.

    The stream comes in as fast as the network gives it, with a few seconds
    at once at the start, and is handed on at the rate it plays: what came
    early waits in the queue. A stream that breaks is opened again."""

    RETRY_S = 3.0

    def __init__(self, url: str, fmt: AudioFormat, on_title: Optional[Callable[[str], None]] = None,
                 *, popen=subprocess.Popen, opener=urllib.request.urlopen, depth: int = 2000):
        self.url, self.format, self.on_title = url, fmt, on_title
        self.popen, self.opener = popen, opener
        self.q: "queue.Queue[bytes]" = queue.Queue(maxsize=depth)
        self._stop = threading.Event()
        self._next: Optional[float] = None
        self.proc = None
        self._said: "collections.deque[str]" = collections.deque(maxlen=4)
        self._drain: Optional[threading.Thread] = None

    def start(self) -> "RadioInput":
        self._stop.clear()
        threading.Thread(target=self._run, daemon=True, name="radio").start()
        log.info("radio: playing %s", self.url)
        return self

    def stop(self) -> None:
        self._stop.set()
        proc, self.proc = self.proc, None
        if proc is not None:
            proc.kill()

    def _ffmpeg(self, source: str):
        proc = self.popen(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                           "-i", source, "-f", "s16le", "-ar", str(self.format.rate_hz),
                           "-ac", str(self.format.channels), "pipe:1"],
                          stdin=subprocess.PIPE if source == "pipe:0" else subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        # Its last words, kept as they come so that a chatty decoder never
        # fills the pipe and stops: the only account of why it ended.
        self._said = said = collections.deque(maxlen=4)
        err = getattr(proc, "stderr", None)

        def drain():
            for line in iter(err.readline, b""):
                said.append(line.decode("utf-8", "replace").strip())
        self._drain = None
        if err is not None:
            self._drain = threading.Thread(target=drain, daemon=True, name="radio-ffmpeg")
            self._drain.start()
        return proc

    def _ffmpeg_said(self) -> str:
        """How the last ffmpeg ended, and what it said, for the log."""
        proc = self.proc
        if proc is None:
            return ""
        try:
            code = proc.wait(timeout=1.0)
        except Exception:      # noqa: BLE001
            return "; ffmpeg still runs"
        if self._drain is not None:
            self._drain.join(timeout=0.5)
        said = " | ".join(line for line in self._said if line)
        return "; ffmpeg exited with %s%s" % (code, ": " + said if said else ", saying nothing")

    def _run(self) -> None:
        if not self.url:
            log.warning("radio: there is no station to play")
            return
        while not self._stop.is_set():
            why: object = "the stream ran out"
            try:
                self._play()
            except Exception as e:      # noqa: BLE001
                why = e
            if self._stop.is_set():
                return
            log.warning("radio: %s ended: %s%s", self.url, why, self._ffmpeg_said())
            if self._stop.wait(self.RETRY_S):
                return

    def _play(self) -> None:
        if urllib.parse.urlsplit(self.url).path.lower().endswith(".m3u8"):
            # A stream in segments: ffmpeg fetches it itself, and it says
            # nothing between the blocks.
            self.proc = proc = self._ffmpeg(self.url)
            self._read(proc)
            return
        req = urllib.request.Request(self.url, headers={"Icy-MetaData": "1",
                                                        "User-Agent": USER_AGENT})
        with self.opener(req, timeout=10) as r:
            every = int(r.headers.get("icy-metaint") or 0)
            self.proc = proc = self._ffmpeg("pipe:0")
            threading.Thread(target=self._read, args=(proc,), daemon=True, name="radio-pcm").start()
            self._feed(r, proc, every)

    def _feed(self, r, proc, every: int) -> None:
        """The stream into ffmpeg, without the blocks that say what plays."""
        try:
            while not self._stop.is_set():
                sound = r.read(every or 16384)
                if not sound:
                    raise EOFError("the station stopped sending")
                proc.stdin.write(sound)
                if every:
                    size = r.read(1)
                    if not size:
                        raise EOFError("the station stopped sending")
                    if size[0]:
                        title = icy_title(r.read(size[0] * 16))
                        if title is not None and self.on_title is not None:
                            self.on_title(title)
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def _read(self, proc) -> None:
        size = self.format.payload_bytes
        while not self._stop.is_set():
            block = proc.stdout.read(size)
            if not block or len(block) < size:
                return
            try:
                self.q.put_nowait(block)
            except queue.Full:
                try:
                    self.q.get_nowait()
                    self.q.put_nowait(block)
                except (queue.Empty, queue.Full):
                    pass

    def read_block(self) -> Optional[bytes]:
        try:
            block = self.q.get(timeout=0.05)
        except queue.Empty:
            return None
        now = time.perf_counter()
        if self._next is None or now - self._next > 0.5:
            self._next = now
        wait = self._next - now
        if wait > 0:
            time.sleep(wait)
        self._next += self.format.interval_s
        return block


def split_title(text: str) -> Dict[str, str]:
    """A stream's "Artist - Title" as the two."""
    artist, sep, title = text.partition(" - ")
    return {"artist": artist.strip(), "title": title.strip()} if sep else {"artist": "", "title": text}


__all__ = ["RadioInput", "Stations", "icy_title", "search", "split_title", "station"]
