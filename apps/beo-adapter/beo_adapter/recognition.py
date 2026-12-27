"""Which recording the machine plays, told by the sound it puts on Master Link.

The machine says which disc and track it plays, and nothing about what is on
them. So its sound is listened to, and:

* Shazam names a recording from ten seconds of it. A name is shown only once
  two tries ten seconds apart agree, because a single try can be wrong.
* MusicBrainz says on which releases that recording is, and at which place.
  The disc in a slot is the release on which every recording named so far
  sits at the place the machine reported for it. One recording is on the
  album, the single and the compilations alike; its place on the disc is
  what tells them apart. Album and cover are shown when the releases left
  are all one album.
* Once the album is known, its likeliest editions say what is at each place.
  Where they agree, a track is named the moment the machine reaches it, and
  Shazam only confirms it.

The sound is on Master Link only while a link room has asked for it, and
the sound card is open only while somebody reads it. With listeners both are
the case anyway. Without them the recognizer asks for the sound itself and
opens the card while the machine plays a disc, and only then, so that the
request never starts the machine, and lets go of both a while after it
stops.

What MusicBrainz answered, and what each slot held, is kept on disk: the
same discs come back, and so they cost no lookups and a single Shazam answer.
What a slot held is only ever expected, never shown as known, after the
product was switched off or restarted, since discs may be changed meanwhile.
A track Shazam names as something else makes the slot start over.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
import queue
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
from array import array
from collections import deque
from dataclasses import asdict, dataclass, replace
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger("beo-adapter.recognition")

SNIPPET_S = 10.0
CONFIRM_S = 10.0
TRIES = 4
# Quieter than this is a pause or the gap between tracks, not something to name.
SILENT_DBFS = -50.0
# Silence this long means the sound has not begun, or has stopped: a disc change
# keeps the bus silent for half a minute. Shorter is a quiet passage.
SILENCE_S = 1.0
# The track lists of this many editions of the album are compared to name
# tracks ahead: an album comes in many editions, and they agree on most places.
AHEAD_RELEASES = 3
TAP = "recognition"
# How long the machine may be stopped before the sound card is let go: a pause
# is not worth closing and reopening it for.
RELEASE_S = 30.0
CACHE_PATH = os.environ.get("BEO_RECOGNITION_CACHE", "/var/lib/beo/recognition.json")

COVER_DIR = os.environ.get("BEO_COVER_DIR", "/var/lib/beo/covers")
# A cover is a picture of a few tens of kilobytes; one far larger is not kept.
COVER_MAX_BYTES = 512 * 1024
# The covers kept on the product: the oldest goes when another comes.
COVERS_KEPT = 200

SHAZAM_PYTHON = os.environ.get("BEO_SHAZAM_PYTHON", "/opt/beo/recognition/bin/python")
USER_AGENT = "beo-adapter/0.1 ( https://github.com/djerik/beo )"

Key = Tuple[int, int]           # (disc, track)


@dataclass(frozen=True)
class Heard:
    title: str
    artist: str
    album: str = ""
    cover: str = ""
    isrc: str = ""
    ahead: bool = False         # named from the disc's track list, not yet heard

    def same(self, other: "Heard") -> bool:
        """The same recording, as far as two services' spellings tell: the
        title without what is added in brackets or after a dash, and one
        artist credit found in the other."""
        if self.isrc and self.isrc == other.isrc:
            return True
        a, b = _plain(self.artist), _plain(other.artist)
        return _core(self.title) == _core(other.title) and bool(a and b) and (a in b or b in a)

    def shown(self) -> dict:
        return {"title": self.title, "artist": self.artist, "album": self.album, "cover": self.cover}


def _plain(text: str) -> str:
    return " ".join("".join(c for c in text.lower() if c.isalnum() or c.isspace()).split())


def _core(title: str) -> str:
    """'Song (Remastered 2009)' and 'Song - Single Version' are 'song'."""
    out, depth = [], 0
    for c in title.split(" - ")[0]:
        if c in "([{":
            depth += 1
        elif c in ")]}" and depth:
            depth -= 1
        elif not depth:
            out.append(c)
    return _plain("".join(out))


# ---------------------------------------------------------------- the store
class Store:
    """A JSON file of sections of keyed answers, written whole on every change
    through a file beside it, so a power cut leaves the old file or the new."""

    SECTIONS = ("queries", "tracklists", "covers", "slots")

    def __init__(self, path: str = ""):
        self.path = path
        self._lock = threading.Lock()
        self.data: Dict[str, dict] = {k: {} for k in self.SECTIONS}
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    loaded = json.load(f)
                for k in self.SECTIONS:
                    self.data[k].update(loaded.get(k) or {})
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as e:
                log.warning("recognition: %s could not be read, starting empty: %s", path, e)

    def get(self, section: str, key: str):
        with self._lock:
            return self.data[section].get(key)

    def put(self, section: str, key: str, value) -> None:
        with self._lock:
            self.data[section][key] = value
            if not self.path:
                return
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                tmp = self.path + ".new"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.data, f)
                os.replace(tmp, self.path)
            except OSError as e:
                log.warning("recognition: %s could not be written: %s", self.path, e)


# ---------------------------------------------------------------- covers
def _get_bytes(url: str, timeout: float = 20.0, limit: int = COVER_MAX_BYTES) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("larger than %d bytes" % limit)
    return data


class Covers:
    """Covers kept on the product and handed out from it.

    The archive a cover is found in passes each request on twice and takes
    seconds to answer, over https only, and every product that shows the
    cover would ask it again. Fetched once and kept here, the cover is a
    local picture over plain http. Until it is here, no cover is given; when
    it cannot be fetched, the archive's own address is."""

    def __init__(self, folder: str = COVER_DIR, get: Callable[[str], bytes] = _get_bytes,
                 kept: int = COVERS_KEPT, on_kept: Optional[Callable[[], None]] = None):
        self.folder, self.get, self.kept, self.on_kept = folder, get, kept, on_kept
        self._lock = threading.Lock()
        self._fetching: set = set()
        self._failed: set = set()
        self._kept_at: dict = {}

    def since_kept(self, name: str) -> Optional[float]:
        """Seconds since a cover was kept, None for one kept before the
        product started."""
        at = self._kept_at.get(name)
        return None if at is None else time.monotonic() - at

    @staticmethod
    def name(url: str) -> str:
        return hashlib.sha1(url.encode("utf-8")).hexdigest()[:20] + ".jpg"

    def path(self, name: str) -> Optional[str]:
        """Where a kept cover is, None for a name that is not one."""
        stem, ext = os.path.splitext(name)
        if ext != ".jpg" or len(stem) != 20 or any(c not in "0123456789abcdef" for c in stem):
            return None
        path = os.path.join(self.folder, name)
        return path if os.path.isfile(path) else None

    def local(self, url: str) -> Optional[str]:
        """The name the cover is kept under, "" while it is being fetched,
        and None when it could not be: the address itself is then given."""
        if not url:
            return ""
        name = self.name(url)
        if os.path.isfile(os.path.join(self.folder, name)):
            return name
        with self._lock:
            if url in self._failed:
                return None
            if url in self._fetching:
                return ""
            self._fetching.add(url)
        threading.Thread(target=self._fetch, args=(url,), name="cover", daemon=True).start()
        return ""

    def address(self, url: str, own: Callable[[str], str]) -> str:
        """The address the cover is given under: the product's own copy, ""
        while it is fetched, and the address it was found at when it could
        not be. own(path) is the address of one of the product's pages."""
        name = self.local(url)
        if name is None:
            return url
        return own("/web/cover/" + name) if name else ""

    def _fetch(self, url: str) -> None:
        ok = False
        try:
            ok = self.fetch(url)
        finally:
            with self._lock:
                self._fetching.discard(url)
                if not ok:
                    self._failed.add(url)
        if self.on_kept is not None:
            self.on_kept()

    def fetch(self, url: str) -> bool:
        """Fetch a cover and keep it, written whole or not at all."""
        start = time.monotonic()
        try:
            data = self.get(url)
        except Exception as e:      # noqa: BLE001
            log.info("recognition: the cover at %s could not be fetched: %s", url, e)
            return False
        path = os.path.join(self.folder, self.name(url))
        try:
            os.makedirs(self.folder, exist_ok=True)
            with open(path + ".new", "wb") as f:
                f.write(data)
            os.replace(path + ".new", path)
        except OSError as e:
            log.warning("recognition: a cover could not be kept in %s: %s", self.folder, e)
            return False
        self._kept_at[self.name(url)] = time.monotonic()
        log.info("recognition: cover kept, %d bytes in %.1f s", len(data), time.monotonic() - start)
        self._prune()
        return True

    def _prune(self) -> None:
        try:
            names = [n for n in os.listdir(self.folder) if n.endswith(".jpg")]
            if len(names) <= self.kept:
                return
            names.sort(key=lambda n: os.path.getmtime(os.path.join(self.folder, n)))
            for n in names[:len(names) - self.kept]:
                os.remove(os.path.join(self.folder, n))
        except OSError as e:
            log.warning("recognition: old covers could not be removed: %s", e)


# ---------------------------------------------------------------- sound
def wav_bytes(pcm: bytes, fmt) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(fmt.channels)
        w.setsampwidth(2)
        w.setframerate(fmt.rate_hz)
        w.writeframes(pcm)
    return out.getvalue()


def level_dbfs(pcm: bytes, step: int = 61) -> float:
    """The RMS level of 16-bit PCM, from every step-th sample: enough to tell
    music from silence at a fraction of the cost."""
    samples = array("h")
    samples.frombytes(pcm[:len(pcm) - len(pcm) % 2])
    picked = samples[::step]
    if not picked:
        return -math.inf
    rms = math.sqrt(sum(s * s for s in picked) / len(picked))
    return 20 * math.log10(rms / 32768) if rms else -math.inf


# ---------------------------------------------------------------- Shazam
class ShazamHelper:
    """shazam_helper.py, run by the interpreter shazamio is installed for."""

    def __init__(self, python: str = SHAZAM_PYTHON, timeout_s: float = 30.0):
        self.python = python
        self.timeout_s = timeout_s
        self._proc = None
        self._lines: "queue.Queue[str]" = queue.Queue()

    def available(self) -> bool:
        return os.access(self.python, os.X_OK)

    def _start(self):
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shazam_helper.py")
        self._proc = proc = subprocess.Popen([self.python, script], stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._lines = lines = queue.Queue()

        def read():
            for line in proc.stdout:
                lines.put(line.decode("utf-8", "replace"))
        threading.Thread(target=read, name="shazam-reader", daemon=True).start()
        return proc

    def recognize(self, wav: bytes) -> Optional[Heard]:
        """The recording, None for no match; raises when Shazam could not be asked."""
        proc = self._start()
        proc.stdin.write(struct.pack(">I", len(wav)) + wav)
        proc.stdin.flush()
        try:
            answer = json.loads(self._lines.get(timeout=self.timeout_s))
        except queue.Empty:
            proc.kill()
            raise RuntimeError("Shazam did not answer within %.0f s" % self.timeout_s)
        if "error" in answer:
            raise RuntimeError(answer["error"])
        if not answer:
            return None
        return Heard(answer.get("title", ""), answer.get("artist", ""), answer.get("album", ""),
                     answer.get("cover", ""), answer.get("isrc", ""))

    def close(self) -> None:
        if self._proc is not None:
            self._proc.kill()


# ---------------------------------------------------------------- MusicBrainz
@dataclass(frozen=True)
class Placement:
    """A recording at a place on one disc of one release."""
    release: str
    group: str
    album: str
    medium: int
    position: int
    official: bool = True
    date: str = ""
    single_disc: bool = True        # the release is this one disc, not one of a box

    @property
    def disc(self) -> Tuple[str, int]:
        return self.release, self.medium


def _get_json(url: str, timeout: float = 15.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _exists(url: str, timeout: float = 15.0) -> bool:
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status < 400
    except Exception:       # noqa: BLE001
        return False


def _quoted(text: str) -> str:
    return '"%s"' % text.replace("\\", "\\\\").replace('"', '\\"')


class MusicBrainz:
    """Where a recording is found, and what a release holds. MusicBrainz takes
    one request a second from an address and answers 503 to more, so the
    requests wait their turn, and a 503 is asked again after a pause."""

    URL = "https://musicbrainz.org/ws/2/"
    MIN_SCORE = 90
    RETRIES_S = (2.0, 5.0, 10.0)

    def __init__(self, get_json: Callable[[str], dict] = _get_json,
                 exists: Callable[[str], bool] = _exists, gap_s: float = 1.1,
                 sleep: Callable[[float], None] = time.sleep, store: Optional[Store] = None):
        self.get_json, self.exists, self.gap_s, self.sleep = get_json, exists, gap_s, sleep
        self.store = store or Store()
        self._last = 0.0

    def _ask(self, path: str, **params) -> dict:
        url = self.URL + path + "?" + urllib.parse.urlencode(dict(params, fmt="json"))
        for pause in self.RETRIES_S + (None,):
            wait = self._last + self.gap_s - time.monotonic()
            if wait > 0:
                self.sleep(wait)
            self._last = time.monotonic()
            try:
                return self.get_json(url)
            except urllib.error.HTTPError as e:
                if e.code != 503 or pause is None:
                    raise
                log.info("recognition: MusicBrainz is busy; asking again in %.0f s", pause)
                self.sleep(pause)

    def placements(self, heard: Heard) -> List[Placement]:
        queries = []
        if heard.isrc:
            queries.append("isrc:%s" % heard.isrc)
        queries.append("recording:%s AND artist:%s" % (_quoted(heard.title), _quoted(heard.artist)))
        for q in queries:
            found = self._placements(q)
            if found:
                return found
        return []

    def _placements(self, query: str) -> List[Placement]:
        kept = self.store.get("queries", query)
        if kept is not None:
            return [Placement(**p) for p in kept]
        out = []
        for rec in self._ask("recording", query=query, limit=25).get("recordings", []):
            if int(rec.get("score", 0)) < self.MIN_SCORE:
                continue
            for rel in rec.get("releases") or []:
                group = rel.get("release-group") or {}
                for medium in rel.get("media") or []:
                    offset = int(medium.get("track-offset") or 0)
                    single = int(rel.get("track-count") or 0) == int(medium.get("track-count") or -1)
                    for i, track in enumerate(medium.get("track") or []):
                        number = str(track.get("number") or "")
                        position = int(number) if number.isdigit() else offset + i + 1
                        out.append(Placement(rel.get("id", ""), group.get("id", ""), rel.get("title", ""),
                                             int(medium.get("position") or 1), position,
                                             rel.get("status", "Official") == "Official",
                                             rel.get("date", ""), single))
        if out:
            self.store.put("queries", query, [asdict(p) for p in out])
        return out

    def tracklist(self, release: str, medium: int) -> Dict[int, Tuple[str, str]]:
        """Place on the disc -> (title, artist)."""
        key = "%s:%d" % (release, medium)
        kept = self.store.get("tracklists", key)
        if kept is None:
            data = self._ask("release/%s" % release, inc="recordings artist-credits")
            kept = {}
            for m in data.get("media") or []:
                if int(m.get("position") or 1) != medium:
                    continue
                for t in m.get("tracks") or []:
                    credit = "".join(c.get("name", "") + c.get("joinphrase", "")
                                     for c in t.get("artist-credit") or [])
                    kept[str(int(t.get("position") or 0))] = [t.get("title", ""), credit]
            self.store.put("tracklists", key, kept)
        return {int(place): (title, artist) for place, (title, artist) in kept.items()}

    def cover(self, group: str) -> str:
        if not group:
            return ""
        kept = self.store.get("covers", group)
        if kept is None:
            url = "https://coverartarchive.org/release-group/%s/front-500" % group
            kept = url if self.exists(url) else ""
            self.store.put("covers", group, kept)
        return kept


# ---------------------------------------------------------------- the disc
class Disc:
    """What is known of the disc in one slot: the releases it can still be."""

    def __init__(self):
        self.candidates: Optional[Dict[Tuple[str, int], Placement]] = None
        self.heard: Dict[int, Heard] = {}
        self.group = ""
        self.album = ""
        self.cover = ""
        self.ahead: Dict[int, Tuple[str, str, str]] = {}     # place -> (title, artist, isrc)

    def expect(self) -> None:
        """What was heard becomes what is expected: the disc may have been changed."""
        self.ahead.update({t: (h.title, h.artist, h.isrc) for t, h in self.heard.items()})
        self.heard = {}

    def kept(self) -> dict:
        ahead = dict(self.ahead)
        ahead.update({t: (h.title, h.artist, h.isrc) for t, h in self.heard.items()})
        return {"group": self.group, "album": self.album, "cover": self.cover,
                "ahead": {str(t): list(v) for t, v in ahead.items()}}

    @classmethod
    def from_kept(cls, kept: dict) -> "Disc":
        disc = cls()
        disc.group, disc.album, disc.cover = kept.get("group", ""), kept.get("album", ""), kept.get("cover", "")
        disc.ahead = {int(t): tuple(v) for t, v in (kept.get("ahead") or {}).items()}
        return disc

    def fit(self, track: int, placements: List[Placement]) -> bool:
        """Narrow the candidates to the releases with this recording at this
        place. False when none is left: the recording does not fit the disc."""
        here = {p.disc: p for p in placements if p.position == track}
        if self.candidates is None:
            self.candidates = here
            return True
        left = {k: v for k, v in self.candidates.items() if k in here}
        if not left and self.candidates:
            return False
        self.candidates = left
        return True

    def one_album(self) -> Optional[Placement]:
        """The releases left, if they are all one album: the official, earliest.

        A box set that holds an album as one of its discs fits wherever the
        album does, however many tracks are heard. So when the releases left
        are more than one album, those that are a single disc decide, if they
        are one album between them."""
        left = list((self.candidates or {}).values())
        for pool in (left, [p for p in left if p.single_disc]):
            if pool and len({p.group for p in pool}) == 1:
                return sorted(pool, key=lambda p: (not p.official, p.date or "9999"))[0]
        return None


# ---------------------------------------------------------------- listening
@dataclass
class _Track:
    key: Key
    start: int                      # block index the track began at
    sound: Optional[int] = None     # block index the sound began at, None while silent
    quiet: int = 0                  # blocks of silence in a row
    tries: int = 0
    due_s: float = SNIPPET_S        # seconds of sound into the track of the next try
    busy: bool = False
    candidate: Optional[Heard] = None
    done: bool = False
    quiet_told: bool = False


class Recognizer:
    """Listens along with the listeners and names what plays.

    ``now()`` gives (disc, track, playing, switched_off) as the machine reports
    them. ``on_heard(disc, track, shown)`` tells the product what a track is,
    ``on_forget(disc)`` that what it was told of a disc, or of all with None,
    no longer holds. ``request_audio()`` asks the machine to put its sound on
    the bus; given, the recognizer listens while the machine plays whether
    anybody else does or not.
    """

    def __init__(self, capture, now: Callable[[], Tuple[int, int, bool, bool]],
                 on_heard: Callable[[int, int, dict], None],
                 on_forget: Callable[[Optional[int]], None], *,
                 shazam=None, musicbrainz=None, store: Optional[Store] = None,
                 request_audio: Optional[Callable[[], object]] = None):
        self.capture = capture
        self.request_audio = request_audio
        self.holding = False                # reading as a subscriber: the card is open for us
        self._idle_since: Optional[float] = None
        self.fmt = capture.format
        self.now, self.on_heard, self.on_forget = now, on_heard, on_forget
        self.store = store or Store()
        self.shazam = shazam or ShazamHelper()
        self.mb = musicbrainz or MusicBrainz(store=self.store)
        self.discs: Dict[int, Disc] = {int(n): Disc.from_kept(k)
                                       for n, k in self.store.data["slots"].items()}
        self._lock = threading.Lock()
        self._jobs: "queue.Queue" = queue.Queue()
        self._stop = threading.Event()
        self._track: Optional[_Track] = None
        self._snippet: deque = deque(maxlen=max(1, int(round(SNIPPET_S / self.fmt.interval_s))))

    # -- threads -----------------------------------------------------------
    def start(self) -> "Recognizer":
        self._listener = threading.Thread(target=self._listen, name="recognition-listen",
                                          daemon=True)
        self._listener.start()
        threading.Thread(target=self._work, name="recognition-work", daemon=True).start()
        log.info("recognition: on")
        return self

    def close(self) -> None:
        self._stop.set()
        self._jobs.put(None)
        # The listener may be taking the sound card this very moment; it is
        # let go only once the listener has stopped, or it would be taken again.
        listener = getattr(self, "_listener", None)
        if listener is not None and listener is not threading.current_thread():
            listener.join(timeout=2.0)
        if self.holding:
            self.capture.unsubscribe(TAP)
        else:
            self.capture.untap(TAP)
        self.shazam.close()

    def _listen(self) -> None:
        reader = self.capture.tap(TAP, depth=256)
        switched_off = False
        while not self._stop.is_set():
            item = reader.read_indexed(timeout=0.5)
            disc, track, playing, off = self.now()
            if off and not switched_off:
                self.forget()
            switched_off = off
            reader = self.hold(reader, playing and not off)
            if item is not None:
                self.block(item[0], item[1], disc, track, playing)

    @property
    def listening(self) -> bool:
        """Holding the sound card while the machine plays. Not in the while
        after it stopped: the sound must not be asked for then, since asking
        a machine that does not play makes it play."""
        return self.holding and self._idle_since is None

    def hold(self, reader, plays: bool, clock: Callable[[], float] = time.monotonic):
        """Read as a subscriber while the machine plays, as a tap otherwise.
        Returns the reader to read from now. The one is closed before the
        other is opened, so no block arrives twice."""
        if self.request_audio is None:
            return reader
        if plays:
            self._idle_since = None
            if not self.holding:
                self.capture.untap(TAP)
                reader = self.capture.subscribe(TAP)
                self.holding = True
                log.info("recognition: the machine plays; listening to it")
                self.request_audio()
            return reader
        if not self.holding:
            return reader
        if self._idle_since is None:
            self._idle_since = clock()
        elif clock() - self._idle_since >= RELEASE_S:
            self.capture.unsubscribe(TAP)
            reader = self.capture.tap(TAP, depth=256)
            self.holding = False
            self._idle_since = None
            log.info("recognition: the machine has stopped; the sound card is let go")
        return reader

    def _work(self) -> None:
        while not self._stop.is_set():
            job = self._jobs.get()
            if job is None:
                return
            try:
                job()
            except Exception:       # noqa: BLE001
                log.exception("recognition: a lookup failed")

    def run_jobs(self) -> None:
        """Do what is queued, here and now. For tests: no worker thread."""
        while True:
            try:
                job = self._jobs.get_nowait()
            except queue.Empty:
                return
            if job is not None:
                job()

    # -- the sound, block by block ---------------------------------------
    def block(self, index: int, pcm: bytes, disc: int, track: int, playing: bool) -> None:
        key = (disc, track)
        t = self._track
        if t is None or t.key != key or index < t.start:
            self._next_track(index, key)
            t = self._track
        self._snippet.append(pcm)
        # Seconds are counted from when the sound began, not from the track
        # change: a snippet that is half silence names nothing.
        if level_dbfs(pcm, step=7) < SILENT_DBFS:
            t.quiet += 1
            if t.quiet * self.fmt.interval_s >= SILENCE_S and t.sound is not None:
                t.sound, t.due_s = None, SNIPPET_S
        else:
            t.quiet = 0
            if t.sound is None:
                t.sound = index
        if not playing or t.done or t.busy or t.tries >= TRIES:
            return
        if t.sound is None:
            if not t.quiet_told and (index - t.start) * self.fmt.interval_s >= SNIPPET_S:
                t.quiet_told = True
                log.info("recognition: CD %d track %d has been silent for %.0f s", key[0], key[1],
                         (index - t.start) * self.fmt.interval_s)
            return
        elapsed = (index - t.sound + 1) * self.fmt.interval_s
        if elapsed < t.due_s or len(self._snippet) < self._snippet.maxlen:
            return
        snippet = b"".join(self._snippet)
        level = level_dbfs(snippet)
        t.busy = True
        t.tries += 1
        log.info("recognition: CD %d track %d, try %d at %.0f s of sound, %.0f dBFS", key[0], key[1],
                 t.tries, elapsed, level)
        wav = wav_bytes(snippet, self.fmt)
        self._jobs.put(lambda: self._ask_shazam(t, wav, elapsed))

    def _next_track(self, index: int, key: Key) -> None:
        self._track = _Track(key, index)
        self._snippet.clear()
        ahead = self._ahead(key)
        if ahead is not None:
            self._track.candidate = ahead
            self.on_heard(key[0], key[1], ahead.shown())

    # -- answers ------------------------------------------------------------
    def _ask_shazam(self, t: _Track, wav: bytes, elapsed: float) -> None:
        try:
            heard = self.shazam.recognize(wav)
        except Exception as e:      # noqa: BLE001
            log.warning("recognition: Shazam could not be asked: %s", e)
            heard = None
        t.busy = False
        log.info("recognition: CD %d track %d, Shazam says %s", t.key[0], t.key[1],
                 "%s - %s" % (heard.artist, heard.title) if heard else "nothing")
        if heard is None:
            t.due_s = elapsed + CONFIRM_S
            return
        if t.candidate is not None and t.candidate.same(heard):
            t.done = True
            log.info("recognition: CD %d track %d is %s - %s", t.key[0], t.key[1], heard.artist, heard.title)
            self._named(t.key, heard)
        else:
            t.candidate = heard
            t.due_s = elapsed + CONFIRM_S

    def _named(self, key: Key, heard: Heard) -> None:
        disc_no, track = key
        with self._lock:
            disc = self.discs.setdefault(disc_no, Disc())
            expected = disc.ahead.get(track)
            other = expected is not None and not Heard(*expected).same(heard)
            if other:
                log.info("recognition: CD %d holds another disc than before; starting over", disc_no)
                disc = self.discs[disc_no] = Disc()
            heard = replace(heard, ahead=False, album=disc.album, cover=disc.cover)
            disc.heard[track] = heard
        if other:
            self.on_forget(disc_no)
        self.on_heard(disc_no, track, heard.shown())
        self._keep(disc_no)
        self._jobs.put(lambda: self._place(key, heard))

    def _place(self, key: Key, heard: Heard) -> None:
        disc_no, track = key
        placements = self.mb.placements(heard)
        with self._lock:
            disc = self.discs.setdefault(disc_no, Disc())
            if not disc.fit(track, placements):
                log.info("recognition: CD %d track %d does not fit what was known of the disc; "
                         "starting over from it", disc_no, track)
                disc = self.discs[disc_no] = Disc()
                disc.heard[track] = heard
                disc.fit(track, placements)
                started_over = True
            else:
                started_over = False
            album = disc.one_album()
            new_group = album is not None and album.group != disc.group
        if started_over:
            self.on_forget(disc_no)
            self.on_heard(disc_no, track, heard.shown())
        if album is None:
            return
        cover = self.mb.cover(album.group) if new_group else disc.cover
        ahead = self._tracks_ahead(disc, album.group)
        with self._lock:
            disc.group, disc.album, disc.cover = album.group, album.album, cover
            disc.ahead = ahead or disc.ahead
            disc.heard.update({t: replace(h, album=album.album, cover=cover) for t, h in disc.heard.items()})
            shown = dict(disc.heard)
        for t, h in shown.items():
            self.on_heard(disc_no, t, h.shown())
        self._keep(disc_no)

    def _keep(self, disc_no: int) -> None:
        with self._lock:
            kept = self.discs[disc_no].kept() if disc_no in self.discs else None
        if kept is not None:
            self.store.put("slots", str(disc_no), kept)

    def _tracks_ahead(self, disc: Disc, group: str) -> Dict[int, Tuple[str, str, str]]:
        """Place -> (title, artist, isrc) where the likeliest editions of the
        album agree: a single disc first, then official, then earliest."""
        left = sorted((p for p in (disc.candidates or {}).values() if p.group == group),
                      key=lambda p: (not p.single_disc, not p.official, p.date or "9999"))
        if not left:
            return {}
        lists = [self.mb.tracklist(p.release, p.medium) for p in left[:AHEAD_RELEASES]]
        return {place: entry + ("",) for place, entry in lists[0].items()
                if all(other.get(place) == entry for other in lists[1:])}

    def _ahead(self, key: Key) -> Optional[Heard]:
        """What the track is already known or expected to be."""
        with self._lock:
            disc = self.discs.get(key[0])
            if disc is None:
                return None
            if key[1] in disc.heard:
                return disc.heard[key[1]]
            if key[1] not in disc.ahead:
                return None
            title, artist, isrc = disc.ahead[key[1]]
            return Heard(title, artist, disc.album, disc.cover, isrc, ahead=True)

    def forget(self) -> None:
        """Switched off: every slot may hold another disc when it comes back.
        What was heard is kept as what is expected, and the product shows
        nothing until a track has been heard again."""
        with self._lock:
            for disc in self.discs.values():
                disc.expect()
        self.on_forget(None)
