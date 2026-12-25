"""Audio sources for the FPS sender, and a sink for a received stream.

The core never opens a sound card by itself; ``AlsaCapture`` is a thin
``arecord`` subprocess kept here for the Pi, and ``AlsaPlayback`` is its
``aplay`` counterpart. ``Fanout`` distributes one capture to N listeners, one
queue per listener, oldest dropped on overflow.
"""
from __future__ import annotations

import itertools
import logging
import math
import queue
import struct
import subprocess
import threading
import time
from typing import Dict, Optional

try:
    from typing import Protocol
except ImportError:                                    # pragma: no cover
    Protocol = object                                  # type: ignore

from .fps import AudioFormat, FORMAT_44100, _wait_until

log = logging.getLogger("beo.networklink.audio")


class AudioSource(Protocol):
    """What the FPS sender pulls from: exactly ``format.payload_bytes`` per
    call, or None for silence."""

    format: AudioFormat

    def read_block(self) -> Optional[bytes]: ...


class Silence:
    """Always None — the sender substitutes zeros."""

    def __init__(self, fmt: AudioFormat = FORMAT_44100):
        self.format = fmt

    def read_block(self) -> Optional[bytes]:
        return None


class ToneSource:
    """A pure tone, precomputed once and looped.

    The buffer holds one second (``rate_hz`` frames), so a whole-hertz
    frequency wraps from end to start without a click. Looping it is far
    cheaper than packing every datagram from scratch.

    The default amplitude 0.35 is about -21 dBFS, a few dB below typical
    music, so a test tone is never louder than it.
    """

    def __init__(self, fmt: AudioFormat = FORMAT_44100, freq: float = 440.0,
                 amplitude: float = 0.35):
        self.format = fmt
        self.freq, self.amplitude = freq, amplitude
        n = fmt.rate_hz
        top = amplitude * 32767
        buf = bytearray()
        for i in range(n):
            v = int(top * math.sin(2 * math.pi * freq * i / fmt.rate_hz))
            buf += struct.pack("<hh", v, v)
        self._buf = bytes(buf)
        self._frame = fmt.bytes_per_frame
        self._pos = 0

    def read_block(self) -> bytes:
        payload = self.format.payload_bytes
        buf = self._buf
        i = self._pos
        out = buf[i:i + payload]
        if len(out) < payload:
            out += buf[:payload - len(out)]
        self._pos = (i + payload) % len(buf)
        # The buffer must begin on a whole frame, otherwise the channels swap.
        if self._pos % self._frame:
            self._pos -= self._pos % self._frame
        return out


class AlsaCapture:
    """arecord in raw mode, chopped into exactly one FPS payload per read.

    A queue sits between arecord and the sender because the two are paced by
    different clocks, the ADC's and ours. They agree on paper but not to the
    microsecond, and without some slack every scheduling hiccup would lose a
    datagram.

    arecord rather than a Python binding: it is on the image already, and a
    raw pipe cannot hide a format error. The card supports 44100 S16_LE
    natively, so nothing is resampled.
    """

    RESTART_S = 1.0
    # How long a capture may keep failing before the log says the input has
    # no signal, rather than only that the recorder is started again.
    NO_SIGNAL_S = 5.0

    def __init__(self, device: str = "hw:0,0", fmt: AudioFormat = FORMAT_44100, depth: int = 64):
        self.device = device
        self.format = fmt
        # Deep enough to ride out a reader held up for more than a second:
        # a block dropped here is a hole in every stream, and the depth costs
        # nothing while the reader keeps up.
        self.q: "queue.Queue[bytes]" = queue.Queue(maxsize=depth)
        self.proc = None
        self.blocks = 0
        self.dropped = 0
        self._stop = threading.Event()
        self._running = False
        self._lock = threading.Lock()

    def start(self) -> "AlsaCapture":
        with self._lock:
            if self._running:
                return self
            self._running = True
            self._stop = stop = threading.Event()
            self.blocks = 0
            self.dropped = 0
            self.proc = self._spawn()
        threading.Thread(target=self._read, args=(stop,), daemon=True, name="alsa-capture").start()
        log.info("ALSA: capturing from %s (%d Hz %s %d ch)", self.device,
                 self.format.rate_hz, self.format.sample, self.format.channels)
        return self

    def _spawn(self):
        proc = subprocess.Popen(
            ["arecord", "-D", self.device, "-f", self.format.sample,
             "-r", str(self.format.rate_hz), "-c", str(self.format.channels),
             # One datagram per period, four periods of buffer. Left to itself
             # ALSA picks a period several datagrams long; the reader then wakes
             # to a burst of blocks and the stream goes out in clumps instead of
             # one datagram per interval.
             "--period-size", str(self.format.frames_per_datagram),
             "--buffer-size", str(self.format.frames_per_datagram * 4),
             "-t", "raw", "-q", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        # Read all along, so that arecord never blocks on a full pipe; the
        # last line is what it said when it gave up.
        proc.last_words = ""
        proc.drainer = threading.Thread(target=self._drain, args=(proc,), daemon=True,
                                        name="alsa-capture-stderr")
        proc.drainer.start()
        return proc

    @staticmethod
    def _drain(proc) -> None:
        for line in proc.stderr:
            text = line.decode(errors="replace").strip()
            if text:
                proc.last_words = text

    def _read(self, stop: threading.Event) -> None:
        payload = self.format.payload_bytes
        ended = 0
        failing_since: Optional[float] = None
        told = False
        while not stop.is_set():
            proc = self.proc
            if proc is None:
                return
            buf = proc.stdout.read(payload)
            if buf and len(buf) == payload:
                if told:
                    log.warning("ALSA: sound from %s again after %.0f s", self.device,
                                time.monotonic() - failing_since)
                ended, failing_since, told = 0, None, False
                self._queue(buf)
                continue
            if stop.is_set():
                return
            # arecord gave up by itself: a card whose clock comes from its
            # input can refuse to run while nothing plays into it. A capture
            # that stays down would starve every listener for the rest of the
            # session, so it is started again until it is stopped.
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
            proc.drainer.join(timeout=0.5)
            ended += 1
            if failing_since is None:
                failing_since = time.monotonic()
            # Once a minute while it keeps failing, not once a second.
            (log.warning if ended % 60 == 1 else log.debug)(
                "ALSA: the stream ended (%s) — starting it again",
                proc.last_words or "arecord exit %s" % proc.returncode)
            if not told and time.monotonic() - failing_since >= self.NO_SIGNAL_S:
                # A card clocked by its input, a digital input among them,
                # gives nothing while no signal comes in: the source is not
                # sending, or its cable is out.
                told = True
                log.error("ALSA: no sound from %s for %.0f s: nothing comes in on the input. "
                          "Is the source sending, and is its cable in?", self.device,
                          time.monotonic() - failing_since)
            if stop.wait(self.RESTART_S):
                return
            with self._lock:
                if stop.is_set():
                    return
                self.proc = self._spawn()

    def _queue(self, buf: bytes) -> None:
        self.blocks += 1
        try:
            self.q.put_nowait(buf)
        except queue.Full:
            # Dropping the oldest keeps latency bounded. Dropping the newest
            # would make the stream drift further behind for every hiccup.
            try:
                self.q.get_nowait()
                self.dropped += 1
                self.q.put_nowait(buf)
            except queue.Empty:
                pass

    def read_block(self) -> Optional[bytes]:
        try:
            return self.q.get(timeout=0.05)
        except queue.Empty:
            return None            # FpsSender substitutes silence

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
            self._running = False
            proc = self.proc
            self.proc = None
        if proc is None:
            return
        # Wait for arecord to be gone before returning. The card is clocked by
        # the Master Link interface, so with no audio on the bus arecord sits
        # in a blocking read and ignores SIGTERM; if it still holds the device
        # when the next capture starts, the new arecord reads nothing.
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            log.warning("ALSA: the recorder did not react to terminate — killing it")
            proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                log.error("ALSA: the recorder could not be killed, pid %d "
                          "still holds the sound card", proc.pid)
        # The drops are holes in every stream that was fed from here.
        log.info("ALSA: capture stopped after %d blocks, %d dropped", self.blocks, self.dropped)


class _Subscriber:
    """One listener's view of the Fanout. ``read_indexed`` gives the block's
    index on the capture timeline, so every listener stamps the same PTS on
    the same block (see Fanout.origin_ns)."""

    def __init__(self, fmt: AudioFormat, q: "queue.Queue", fanout: "Fanout"):
        self.format = fmt
        self.q = q
        self.fanout = fanout

    @property
    def origin_ns(self) -> Optional[int]:
        return self.fanout.origin_ns

    def read_indexed(self, timeout: float = 0.05):
        try:
            return self.q.get(timeout=timeout)     # (index, bytes)
        except queue.Empty:
            return None

    def read_block(self) -> Optional[bytes]:
        item = self.read_indexed()
        return None if item is None else item[1]   # FpsSender substitutes silence


class Fanout:
    """One capture, read once, distributed to a queue per subscriber.

    The ADC can only be opened in one place. A queue can only be read in one
    place. So the capture is read once and distributed to a queue per
    listener — otherwise two speakers would steal each other's datagrams and
    both get half the music.

    The queue per listener drops the oldest on overflow. A slow receiver must
    fall behind alone; it must not drag the others with it.

    The underlying source is started on the first subscriber and stopped on
    the last unsubscribe when it has ``start()``/``stop()`` (AlsaCapture).
    ``paced=True`` means the source blocks at real-time rate (ALSA); with
    ``paced=False`` (tone, file) the reader thread paces itself at
    ``format.interval_s``.

    A tap hears the same blocks without being a listener: it neither starts
    the capture nor keeps it running, so the sound card is released when the
    last listener leaves whoever else is still reading along.
    """

    # How far the blocks may fall behind their place on the timeline before
    # the timeline moves on to now.
    MAX_BEHIND_NS = 300_000_000

    def __init__(self, source, *, depth: int = 64, paced: bool = True):
        self.source = source
        self.format: AudioFormat = source.format
        self.depth = depth
        self.paced = paced
        self.dropped: Dict[str, int] = {}
        self.subs: Dict[str, "queue.Queue"] = {}
        self.taps: Dict[str, "queue.Queue"] = {}
        self.blocks = 0
        # The capture timeline: block i was captured at origin_ns + i * interval_ns
        # (time.monotonic_ns). Every listener stamps the same PTS on the same
        # block whenever it joined, which is what keeps them in sync.
        self.origin_ns: Optional[int] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def _ensure(self) -> None:
        # Each run of the capture gets its own stop flag and a fresh timeline.
        # The flag travels with the reader thread, so a block that an ended run
        # was still waiting on cannot land on the new timeline and set
        # origin_ns to the wrong moment.
        with self._lock:
            if self._thread is not None:
                return
            stop = self._stop = threading.Event()
            self.origin_ns = None
            self.blocks = 0
            thread = self._thread = threading.Thread(target=self._read, args=(stop,),
                                                     daemon=True, name="fanout")
        start = getattr(self.source, "start", None)
        if callable(start):
            start()
        thread.start()
        log.info("Fanout: reading %s", type(self.source).__name__)

    def _distribute(self, buf: bytes, run: Optional[threading.Event] = None) -> None:
        """``run`` is the stop flag of the capture run the block came from. A
        block from a run that has ended is dropped: it has no place on the
        timeline of the next one."""
        with self._lock:
            if run is not None and (run.is_set() or run is not self._stop):
                return
            now = time.monotonic_ns()
            if self.origin_ns is None:
                self.origin_ns = now
            else:
                # A source that gave nothing for a while, as a station being
                # opened or a capture started again: the blocks after it are
                # placed where they are now, not where the count would put
                # them. Counted on, every later block would be stamped that
                # far in the past, and a listener drops what is late.
                interval = self.format.interval_ns
                behind = now - (self.origin_ns + self.blocks * interval)
                if behind > self.MAX_BEHIND_NS:
                    log.info("Fanout: the source gave nothing for %.1f s; the timeline moves on",
                             behind / 1e9)
                    self.blocks += behind // interval
            item = (self.blocks, buf)
            self.blocks += 1
            qs = list(self.subs.items()) + list(self.taps.items())
        for key, q in qs:
            try:
                q.put_nowait(item)
            except queue.Full:
                # The oldest goes, and the stream to this subscriber has a hole
                # the width of it: counted, so a run can say how many.
                try:
                    q.get_nowait()
                    self.dropped[key] = self.dropped.get(key, 0) + 1
                    q.put_nowait(item)
                except queue.Empty:
                    pass

    def _read(self, stop: threading.Event) -> None:
        next_at = time.perf_counter()
        while not stop.is_set():
            buf = self.source.read_block()
            if buf is None:
                if not self.paced:
                    time.sleep(0.005)
                continue
            self._distribute(buf, stop)
            if not self.paced:
                next_at += self.format.interval_s
                _wait_until(next_at)

    def subscribe(self, key: str) -> _Subscriber:
        with self._lock:
            self.subs[key] = queue.Queue(maxsize=self.depth)
            q = self.subs[key]
        self._ensure()
        return _Subscriber(self.format, q, self)

    def tap(self, key: str, depth: int) -> _Subscriber:
        """Read along with the listeners. ``depth`` is the tap's own: a reader
        that works on long stretches needs room a listener must not have."""
        with self._lock:
            self.taps[key] = queue.Queue(maxsize=depth)
            q = self.taps[key]
        return _Subscriber(self.format, q, self)

    def untap(self, key: str) -> None:
        with self._lock:
            self.taps.pop(key, None)
            self.dropped.pop(key, None)

    def unsubscribe(self, key: str) -> None:
        with self._lock:
            self.subs.pop(key, None)
            dropped = self.dropped.pop(key, 0)
            thread = self._thread if not self.subs else None
            if thread is not None:
                self._stop.set()        # under the lock: nothing is distributed after this
                self._thread = None
                self.origin_ns = None
                self.blocks = 0
        if dropped:
            log.warning("Fanout: %d block(s) were dropped for %s: holes in its stream, one "
                        "datagram wide each", dropped, key)
        if thread is not None:
            stop = getattr(self.source, "stop", None)
            if callable(stop):
                stop()
            # Let the reader finish before a new run can start, so it cannot
            # take the first block of the next capture with it.
            if thread is not threading.current_thread():
                thread.join(timeout=1.0)
            log.info("Fanout: no listeners left — capture stopped")


class AlsaPlayback:
    """aplay in raw mode, fed the blocks of a received stream, each at its time.

    Every block carries the network time at which it is to be heard, about
    two seconds after it arrives. Holding a block until then is what keeps
    this output in step with the other listeners of the same source; without
    a network clock the blocks are played as they come, which is audible as
    an echo between rooms but still plays.

    The sound card and the network clock do not run at the same rate. A card
    that is slow lets blocks pile up until they are too old and are dropped; a
    card that is fast runs dry for a moment. Both are a click now and then,
    not a drift that grows.

    Blocks are queued and written by a thread of their own: aplay blocks while
    the card is not clocked, and the receiver must never wait for it. The
    queue is ordered by each block's time, so a block that was asked for again
    and arrives after the ones behind it is still played in its place.

    ``latency_ms`` is how long the output takes from aplay to the ear: each
    block is written that much ahead of its time. A card is a few periods; a
    Bluetooth speaker is a fifth of a second or more. With ``reopen_s`` a
    player that ends is started again at that interval until it stays up,
    for an output that comes and goes, such as a speaker turned off, and
    ``reopened`` is called each time it is back.
    """

    LATE_NS = 150_000_000          # older than this when its turn comes: dropped
    SANE_NS = 5_000_000_000        # further ahead than this is another clock, not a delay

    def __init__(self, device: str = "hw:0,0", fmt: AudioFormat = FORMAT_44100, *,
                 now_ns=None, latency_ms: int = 60, depth: int = 256, reopen_s: float = 0, reopened=None):
        self.device = device
        self.format = fmt
        self.now_ns = now_ns
        self.latency_ns = latency_ms * 1_000_000
        self.q: "queue.PriorityQueue" = queue.PriorityQueue(maxsize=depth)
        self._order = itertools.count()     # equal times keep their arrival order
        self.proc = None
        self.played = 0
        self.dropped = 0
        self._stop = threading.Event()
        self._untimed_logged = False
        self.reopen_s = reopen_s
        self.reopened = reopened
        self._down = False

    def start(self) -> "AlsaPlayback":
        if self.proc is not None:
            return self
        self._stop.clear()
        self.proc = self._spawn()
        threading.Thread(target=self._write, daemon=True, name="alsa-playback").start()
        log.info("ALSA: playing to %s (%d Hz %s %d ch), %s", self.device, self.format.rate_hz,
                 self.format.sample, self.format.channels,
                 "timed by the network clock" if self.now_ns else "as it arrives")
        return self

    def _spawn(self) -> subprocess.Popen:
        return subprocess.Popen(
            ["aplay", "-D", self.device, "-f", self.format.sample,
             "-r", str(self.format.rate_hz), "-c", str(self.format.channels),
             "--period-size", str(self.format.frames_per_datagram),
             "--buffer-size", str(self.format.frames_per_datagram * 4),
             "-t", "raw", "-"],
            stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def write(self, block) -> None:
        """Queue one received block: ``block.device_ns`` is when, ``block.pcm`` what."""
        item = (block.device_ns, next(self._order), block.pcm)
        try:
            self.q.put_nowait(item)
        except queue.Full:
            # The oldest goes: it is the one whose time has most likely passed.
            try:
                self.q.get_nowait()
                self.dropped += 1
                self.q.put_nowait(item)
            except (queue.Empty, queue.Full):
                pass

    def _due(self, pts_ns: int) -> bool:
        """Wait for the block's time. False = it is too old to play."""
        if self.now_ns is None:
            return True
        ahead = pts_ns - self.latency_ns - self.now_ns()
        if abs(ahead) > self.SANE_NS:
            if not self._untimed_logged:
                self._untimed_logged = True
                log.warning("ALSA: the stream's time is %.1f s from the network clock; "
                            "playing it as it arrives", ahead / 1e9)
            return True
        if ahead < -self.LATE_NS:
            return False
        if ahead > 0:
            self._stop.wait(ahead / 1e9)
        return True

    def _write(self) -> None:
        proc = self.proc
        while not self._stop.is_set():
            try:
                pts_ns, _, pcm = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            if not self._due(pts_ns):
                self.dropped += 1
                continue
            try:
                proc.stdin.write(pcm)
                proc.stdin.flush()
            except (OSError, ValueError):
                if not self.reopen_s:
                    log.warning("ALSA: the player ended")
                    return
                proc = self._reopen()
                if proc is None:
                    return
                continue
            if self._down:
                self._down = False
                log.warning("ALSA: %s plays again", self.device)
                if self.reopened is not None:
                    self.reopened()
            self.played += 1

    def _reopen(self):
        """A new player once the old one has ended, or None when stopped
        meanwhile. Said once per outage: a speaker that is off is retried for
        as long as the stream lasts."""
        if not self._down:
            self._down = True
            log.warning("ALSA: the player for %s ended; trying it again every %g s",
                        self.device, self.reopen_s)
        if self._stop.wait(self.reopen_s):
            return None
        # What was queued meanwhile is past its time.
        while True:
            try:
                self.q.get_nowait()
                self.dropped += 1
            except queue.Empty:
                break
        try:
            proc = self._spawn()
        except OSError as e:
            log.error("ALSA: aplay could not be started: %s", e)
            return None
        self.proc = proc
        if self._stop.is_set():
            # Stopped while it was started: nobody else will kill this one.
            proc.kill()
            return None
        return proc

    def stop(self) -> None:
        self._stop.set()
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        # Killed, not drained: what is still queued belongs to a stream that
        # has ended, and aplay blocked on an unclocked card ignores terminate.
        proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            log.error("ALSA: the player could not be killed, pid %d still holds "
                      "the sound card", proc.pid)
        log.info("ALSA: playback stopped after %d blocks, %d dropped", self.played, self.dropped)


__all__ = ["AudioSource", "Silence", "ToneSource", "AlsaCapture", "AlsaPlayback", "Fanout"]
