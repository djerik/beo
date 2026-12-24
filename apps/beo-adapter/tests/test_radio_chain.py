"""The whole way of an internet station's sound, with ffmpeg as on the
product: a station served from here, decoded, taken in as the source that
plays, and handed to the listeners on the capture timeline. A change of
station to one that is slow to answer must leave the blocks on time, or
every listener drops them as late."""
from __future__ import annotations

import http.server
import shutil
import subprocess
import threading
import time

import pytest

from beo.networklink.audio import Fanout
from beo.networklink.fps import AudioFormat, RATE_HZ
from beo_adapter.streaming import SourceInputs, open_input

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

SLOW_S = 1.5


@pytest.fixture
def stations(tmp_path):
    """Two stations of a synthetic tone; the second answers after SLOW_S."""
    sound = tmp_path / "tone.mp3"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=30", "-b:a", "128k", str(sound)], check=True)
    body = sound.read_bytes()

    class Station(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/slow":
                time.sleep(SLOW_S)
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Station)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % server.server_address[1]
    server.shutdown()


def test_a_change_to_a_slow_station_leaves_the_blocks_on_time(stations):
    fmt = AudioFormat(RATE_HZ)
    url = [stations + "/quick"]
    inputs = SourceInputs("none", fmt, {"beoradio": lambda: "radio:" + url[0]},
                          slot=lambda: "beoradio", make=open_input)
    fanout = Fanout(inputs)
    sub = fanout.subscribe("listener")
    late = []                               # (when, how late) for each block

    def read_for(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            item = sub.read_indexed(timeout=0.05)
            if item is not None and fanout.origin_ns is not None:
                now = time.monotonic_ns()
                late.append((now, (now - (fanout.origin_ns + item[0] * fmt.interval_ns)) / 1e9))
    try:
        read_for(3.0)
        assert late, "the first station never played"
        url[0] = stations + "/slow"
        switched = time.monotonic_ns()
        read_for(SLOW_S + 3.0)
    finally:
        fanout.unsubscribe("listener")
    after = [s for t, s in late if t > switched + int((SLOW_S + 1.5) * 1e9)]
    assert after, "the second station never played"
    assert max(after) < 0.5, "blocks %.1f s late after the change" % max(after)
