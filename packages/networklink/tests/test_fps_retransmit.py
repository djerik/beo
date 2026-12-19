"""A listener that asks for a datagram again gets it, as it went out."""
import socket
import struct
import time

from beo.networklink.audio import ToneSource
from beo.networklink.fps import (FORMAT_44100, FpsSender, MonotonicClock, REQUEST_MAGIC, parse_request,
                                 retransmitter)

PORT = 23456


def test_parse_request_reads_the_sequences_and_rejects_the_rest():
    assert parse_request(bytes.fromhex("1235000115f1")) == [0x15F1]
    assert parse_request(struct.pack(">HHHH", REQUEST_MAGIC, 2, 7, 9)) == [7, 9]
    assert parse_request(bytes.fromhex("12340001")) is None
    assert parse_request(bytes.fromhex("123500020001")) is None


def test_a_requested_datagram_is_sent_again_and_an_unkept_one_is_counted():
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", PORT))
    rx.settimeout(2.0)
    tx = FpsSender("127.0.0.1", FORMAT_44100, MonotonicClock(), port=PORT)
    tx.start(ToneSource(FORMAT_44100, 440.0, 0.2))
    try:
        seen = {}
        deadline = time.monotonic() + 3.0
        while len(seen) < 12 and time.monotonic() < deadline:
            data, _ = rx.recvfrom(8192)
            if len(data) > 32:
                seen[struct.unpack(">H", data[2:4])[0]] = data
        assert len(seen) >= 12
        wanted = sorted(seen)[2]
        ask = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ask.sendto(struct.pack(">HHH", REQUEST_MAGIC, 1, wanted), ("127.0.0.1", PORT + 1))
        again = None
        deadline = time.monotonic() + 3.0
        while again is None and time.monotonic() < deadline:
            data, _ = rx.recvfrom(8192)
            if len(data) > 32 and struct.unpack(">H", data[2:4])[0] == wanted:
                again = data
        assert again == seen[wanted]
        assert tx.resent == 1 and retransmitter(PORT + 1).requests == 1
        ask.sendto(struct.pack(">HHH", REQUEST_MAGIC, 1, 60000), ("127.0.0.1", PORT + 1))
        deadline = time.monotonic() + 2.0
        while tx.not_kept == 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert tx.not_kept == 1
        ask.close()
    finally:
        tx.stop()
        rx.close()


def test_build_request_is_what_parse_request_reads():
    from beo.networklink.fps import build_request
    assert build_request([0x15F1]) == bytes.fromhex("1235000115f1")
    assert parse_request(build_request([65535, 0, 1])) == [65535, 0, 1]


class _Sent:
    def __init__(self):
        self.out = []

    def sendto(self, data, addr):
        self.out.append((data, addr))


def _datagram(seq):
    from beo.networklink.fps import build_header
    return build_header(seq, 1_000_000_000 + seq * FORMAT_44100.interval_ns, seq) + b"\x00" * 16


def test_a_listener_asks_for_a_gap_at_once_and_plays_what_comes():
    from beo.networklink.fps import FpsReceiver
    rx = FpsReceiver(FORMAT_44100, port=PORT, heartbeat=False)
    rx._udp = _Sent()
    src = ("192.0.2.10", 40000)
    got = [rx.decode(_datagram(s), src, 0.0) for s in (65533, 65534, 1, 2)]
    assert all(b is not None for b in got)
    # the gap across the wrap is asked for on the stream port plus one, once
    assert rx._udp.out == [(struct.pack(">HHHH", REQUEST_MAGIC, 2, 65535, 0), ("192.0.2.10", PORT + 1))]
    assert rx.asked == 2 and rx.gaps == 1
    late = rx.decode(_datagram(65535), src, 0.1)
    assert late is not None and late.sequence == 65535 and rx.recovered == 1
    # the stream goes on from where it was: the next one is no gap
    nxt = rx.decode(_datagram(3), src, 0.2)
    assert nxt.gap == 0 and rx.gaps == 1 and len(rx._udp.out) == 1
    # a datagram behind the stream that was never asked for, or comes twice, is dropped
    assert rx.decode(_datagram(65535), src, 0.3) is None
    assert rx.decode(_datagram(1), src, 0.3) is None
    assert rx.late == 2


def test_a_long_gap_asks_for_sixteen_at_most():
    from beo.networklink.fps import FpsReceiver
    rx = FpsReceiver(FORMAT_44100, port=PORT, heartbeat=False)
    rx._udp = _Sent()
    src = ("192.0.2.10", 40000)
    rx.decode(_datagram(100), src, 0.0)
    rx.decode(_datagram(140), src, 0.0)
    assert parse_request(rx._udp.out[0][0]) == list(range(101, 117))
