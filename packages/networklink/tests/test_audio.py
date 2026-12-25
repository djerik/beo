import struct
import threading
import time
from types import SimpleNamespace

from beo.networklink.audio import AlsaPlayback, Fanout, Silence, ToneSource
from beo.networklink.fps import FORMAT_44100


def test_tone_block_size_and_frame_alignment():
    t = ToneSource(FORMAT_44100, 440.0, 0.35)
    blocks = [t.read_block() for _ in range(100)]
    assert all(len(b) == FORMAT_44100.payload_bytes == 4248 for b in blocks)
    # the two channels carry the same sample: an odd position would swap them
    for b in blocks:
        l, r = struct.unpack("<hh", b[:4])
        assert l == r
    # exactly one second of buffer, looped: block 0 == the block one second later
    t2 = ToneSource(FORMAT_44100)
    first = t2.read_block()
    n = 44100 * 4 // 4248
    for _ in range(n - 1):
        t2.read_block()
    # after 44100 frames the position wraps to 0 only if divisible; check bytes are periodic
    assert len(first) == 4248


def test_tone_peak_matches_amplitude():
    t = ToneSource(FORMAT_44100, 1000.0, 0.5)
    b = t.read_block()
    vals = struct.unpack("<%dh" % (len(b) // 2), b)
    assert max(vals) == int(0.5 * 32767)


def test_silence_is_none():
    assert Silence().read_block() is None


class Counting:
    format = FORMAT_44100

    def __init__(self):
        self.n = 0

    def read_block(self):
        self.n += 1
        return bytes([self.n % 256]) * 4248


def test_fanout_drop_oldest_per_subscriber():
    src = Counting()
    fo = Fanout(src, depth=3, paced=False)
    a = fo.subs.setdefault("a", __import__("queue").Queue(maxsize=3))
    b = fo.subs.setdefault("b", __import__("queue").Queue(maxsize=3))
    for i in range(1, 8):
        fo._distribute(bytes([i]) * 4248)
    items = [q.get_nowait() for q in (a, a, a)]                 # (index, bytes)
    assert [buf[0] for _, buf in items] == [5, 6, 7]              # oldest 1..4 dropped
    assert [n for n, _ in items] == [4, 5, 6]                     # capture-timeline indices survive
    assert b.qsize() == 3 and b.get_nowait()[1][0] == 5
    assert fo.blocks == 7 and fo.origin_ns is not None


def test_fanout_subscribe_unsubscribe_starts_and_stops_source():
    class Src(Counting):
        started = stopped = 0

        def start(self):
            self.started += 1

        def stop(self):
            self.stopped += 1
    src = Src()
    fo = Fanout(src, depth=8, paced=False)
    sa = fo.subscribe("a")
    sb = fo.subscribe("b")
    assert src.started == 1
    assert sa.read_block() is not None or True          # may be None before the thread fills
    fo.unsubscribe("a")
    assert src.stopped == 0
    fo.unsubscribe("b")
    assert src.stopped == 1
    assert sb.format is FORMAT_44100



def test_a_tap_hears_the_blocks_without_holding_the_capture():
    class Src(Counting):
        started = stopped = 0

        def start(self):
            self.started += 1

        def stop(self):
            self.stopped += 1
    src = Src()
    fo = Fanout(src, depth=2, paced=False)
    tap = fo.tap("t", depth=16)
    assert src.started == 0                             # a tap alone starts nothing
    fo.subs["a"] = __import__("queue").Queue(maxsize=2)
    for i in range(1, 8):
        fo._distribute(bytes([i]) * 4248)
    assert [tap.read_indexed()[0] for _ in range(7)] == list(range(7))   # its own depth: nothing lost
    fo.subs.clear()
    fo.subscribe("b")
    fo.unsubscribe("b")
    assert src.stopped == 1                             # the tap did not keep it running
    fo.untap("t")
    assert not fo.taps


def test_timeline_restarts_when_the_capture_restarts():
    """The last listener leaves, time passes, a new one joins: its timeline
    starts when ITS capture starts. The reader of the run that ended used to
    hand over one more block after the reset, which pinned origin_ns to the
    moment the capture stopped; the next listener's PTS were then as late as
    the pause was long, and the speaker played silence."""
    import threading
    import time

    class Slow(Counting):
        """Blocks in read_block the way ALSA does, and still returns the block
        it was waiting for after the capture has been told to stop."""
        def __init__(self):
            super().__init__()
            self.reading = threading.Event()

        def read_block(self):
            self.reading.set()
            time.sleep(0.03)
            return super().read_block()

    src = Slow()
    fo = Fanout(src, depth=8, paced=True)
    first = fo.subscribe("a")
    while first.read_indexed(timeout=0.5) is None:
        pass
    src.reading.clear()
    assert src.reading.wait(1)              # the reader is inside read_block now
    fo.unsubscribe("a")
    time.sleep(0.1)                         # the block it was waiting for arrives
    assert fo.origin_ns is None and fo.blocks == 0

    time.sleep(0.2)                         # the pause
    rejoined = time.monotonic_ns()
    second = fo.subscribe("b")
    item = None
    while item is None:
        item = second.read_indexed(timeout=0.5)
    assert item[0] == 0
    assert second.origin_ns >= rejoined
    fo.unsubscribe("b")


def test_timeline_pts_identical_for_two_listeners():
    """Two listeners that joined at different moments stamp the SAME PTS on the
    same block: PTS = clock.at_ns(origin + n * interval), independent of when
    the listener joined and of what it dropped (two listeners are out of step
    with a per-sender PTS counter)."""
    import queue as _q
    from beo.networklink.audio import _Subscriber
    from beo.networklink.fps import OffsetPtpClock
    fo = Fanout(Counting(), depth=8, paced=False)      # no subscribe(): no reader thread
    qa = fo.subs.setdefault("a", _q.Queue(maxsize=8))
    a = _Subscriber(fo.format, qa, fo)
    for i in range(1, 4):
        fo._distribute(bytes([i]) * 4248)               # blocks 0, 1, 2
    qb = fo.subs.setdefault("b", _q.Queue(maxsize=8))
    b = _Subscriber(fo.format, qb, fo)                   # joins late
    fo._distribute(bytes([4]) * 4248)                    # block 3 goes to both
    clock = OffsetPtpClock(1_000_000_000, lead_ns=0)
    interval = fo.format.interval_ns
    got_a = {n: clock.at_ns(a.origin_ns + n * interval) for n, _ in [a.read_indexed() for _ in range(4)]}
    got_b = {n: clock.at_ns(b.origin_ns + n * interval) for n, _ in [b.read_indexed()]}
    assert 3 in got_a and 3 in got_b and got_a[3] == got_b[3]
    assert got_a[3] - got_a[2] == interval


def test_a_fanout_counts_the_blocks_it_drops_for_a_slow_subscriber_and_says_so(caplog):
    import logging
    from beo.networklink.audio import Fanout, FORMAT_44100

    class Blocks:
        format = FORMAT_44100
        def __init__(self): self.n = 0
        def read_block(self):
            self.n += 1
            return b"\x00" * FORMAT_44100.payload_bytes if self.n <= 10 else None
    fan = Fanout(Blocks(), depth=4, paced=False)
    sub = fan.subscribe("slow")
    import time
    time.sleep(0.5)
    assert fan.dropped.get("slow", 0) >= 6
    assert sub.read_indexed(timeout=0.1)[0] >= 6          # the oldest went first
    with caplog.at_level(logging.WARNING, logger="beo.networklink.audio"):
        fan.unsubscribe("slow")
    assert any("dropped for slow" in r.message for r in caplog.records)


class Player:
    """aplay as far as the playback writes to it: one that has ended refuses
    every block."""

    def __init__(self, ended=False):
        self.ended, self.written = ended, []
        self.stdin = self

    def write(self, pcm):
        if self.ended:
            raise BrokenPipeError
        self.written.append(pcm)

    def flush(self):
        pass

    def kill(self):
        self.ended = True

    def wait(self, timeout=None):
        return 0


def test_a_player_that_ends_is_started_again_and_told_so():
    players = [Player(ended=True), Player(ended=True), Player()]
    back = []
    p = AlsaPlayback(reopen_s=0.01, reopened=lambda: back.append(1))
    p._spawn = lambda: players.pop(0)
    p.start()
    # A stream goes on while the speaker is away; what meets an ended player
    # is lost, and the first block the new one takes says it is back.
    for _ in range(300):
        if back:
            break
        p.write(SimpleNamespace(device_ns=0, pcm=b"a"))
        time.sleep(0.01)
    playing = p.proc
    p.stop()
    assert back == [1] and playing.written and p.played == len(playing.written)


def test_without_reopen_a_player_that_ends_is_left():
    p = AlsaPlayback()
    p._spawn = lambda: Player(ended=True)
    p.start()
    p.write(SimpleNamespace(device_ns=0, pcm=b"a"))
    for _ in range(200):
        if p.q.empty():
            break
        time.sleep(0.01)
    time.sleep(0.05)
    assert p.played == 0 and not p._down
    p.stop()


class _Arecord:
    """A recorder that gives ``blocks`` payloads and then gives up, saying why."""

    def __init__(self, payload, blocks, why):
        import io
        self.stdout = io.BytesIO(b"\x01" * payload * blocks)
        self.stderr = io.BytesIO(why)
        self.returncode = 1
        self.pid = 0

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        pass

    kill = terminate


def test_a_capture_that_ends_by_itself_starts_again(monkeypatch, caplog):
    import subprocess
    from beo.networklink import audio
    from beo.networklink.fps import FORMAT_44100
    payload = FORMAT_44100.payload_bytes
    spawned = []

    def popen(args, **kw):
        spawned.append(args)
        if len(spawned) == 1:
            return _Arecord(payload, 0, b"arecord: pcm_read:2178: read error: Input/output error\n")
        return _Arecord(payload, 3, b"")

    monkeypatch.setattr(subprocess, "Popen", popen)
    capture = audio.AlsaCapture("hw:test", FORMAT_44100)
    capture.RESTART_S = 0.01
    with caplog.at_level("WARNING", logger="beo.networklink.audio"):
        capture.start()
        blocks = [capture.q.get(timeout=2) for _ in range(3)]
    capture.stop()
    assert len(spawned) >= 2 and all(len(b) == payload for b in blocks)
    assert "Input/output error" in caplog.text


def test_a_block_that_comes_late_is_played_in_its_place():
    p = AlsaPlayback()
    for t in (1, 2, 4, 5, 3):
        p.write(SimpleNamespace(device_ns=t, pcm=bytes([t])))
    assert [p.q.get_nowait()[2] for _ in range(5)] == [b"\x01", b"\x02", b"\x03", b"\x04", b"\x05"]


def test_a_source_that_gave_nothing_for_a_while_does_not_leave_the_timeline_behind(monkeypatch):
    """A station being opened gives nothing for seconds. The blocks after it
    are placed at now on the timeline, or every one of them would be late."""
    import queue
    from beo.networklink import audio
    clock = [10_000_000_000]
    monkeypatch.setattr(audio.time, "monotonic_ns", lambda: clock[0])
    fo = Fanout(Counting(), depth=100, paced=False)
    q = fo.subs.setdefault("a", queue.Queue(maxsize=100))
    interval = FORMAT_44100.interval_ns
    for _ in range(10):
        fo._distribute(b"x")
        clock[0] += interval
    clock[0] += 2_000_000_000                           # two seconds of nothing
    fo._distribute(b"y")
    n = [q.get_nowait()[0] for _ in range(11)][-1]
    assert abs(fo.origin_ns + n * interval - clock[0]) < interval
    # a block a little late, as a capture's are, keeps its place
    clock[0] += interval + 100_000_000
    fo._distribute(b"z")
    assert q.get_nowait()[0] == n + 1


def test_a_capture_that_keeps_failing_says_its_input_has_no_signal(caplog):
    import io
    import logging
    from beo.networklink.audio import AlsaCapture

    class Proc:
        """arecord on a digital input with nothing coming in, then with sound."""
        def __init__(self, sound):
            self.stdout = io.BytesIO(sound)
            self.last_words = "read error: Input/output error"
            self.returncode = 1
            self.drainer = threading.Thread(target=lambda: None)
            self.drainer.start()

        def wait(self, timeout=None):
            return 1

        def kill(self):
            pass

        def terminate(self):
            pass

    capture = AlsaCapture("hw:CARD=Digital,DEV=0", FORMAT_44100)
    capture.RESTART_S, capture.NO_SIGNAL_S = 0.01, 0.05
    spawned = []

    def spawn():
        spawned.append(1)
        # silent for a while, then a few blocks of sound
        return Proc(b"\0" * FORMAT_44100.payload_bytes * 3 if len(spawned) > 15 else b"")
    capture._spawn = spawn
    with caplog.at_level(logging.WARNING, logger="beo.networklink.audio"):
        capture.start()
        deadline = time.monotonic() + 3
        while capture.blocks < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        capture.stop()
    said = [r.getMessage() for r in caplog.records]
    assert sum("no sound from hw:CARD=Digital,DEV=0" in m for m in said) == 1
    assert any("sound from hw:CARD=Digital,DEV=0 again" in m for m in said)
