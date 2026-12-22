"""Datalink: the one-wire bus of B&O's products from before Master Link.

The wire is open-drain at 5 V, high when idle, and pulled low to signal.
Two forms of it are spoken here:

    DL'80  record players, CD players and tape decks to their music
           system: one byte a command, eight units of 3.125 ms, the
           first always low, a low unit a 1, sent twice with 25 ms
           between
    DL'86  a music system and its television, also called Audio Aux Link:
           pulses of 1.56 ms, 3.125 ms apart for the shortest, and the
           time to the next pulse saying the bit: one step longer than the
           shortest the bit before again, two steps a 1 after a 0, the
           shortest a 0 after a 1, as if a 1 went before the first bit;
           four steps the end, five the start after two short ones. A key
           is 17 bits: a 0, the address and the Beo4 key. A system says
           what it plays in 40 bits

Two interfaces carry it. A MasterDataTool v1 splits the wire in two and
puts them on two of the Pi's pins, which the kernel reads and drives as an
infrared receiver and sender without a carrier: the timings come and go as
lengths in microseconds, and the encoding is done here. A MasterDataTool
v2 has a controller that does the encoding itself and passes whole bytes
and frames on its own channels.
"""
from __future__ import annotations

import collections
import glob
import logging
import os
import struct
import subprocess
import threading
import time
from typing import Callable, List, Optional, Tuple

log = logging.getLogger("beo-adapter.datalink")

DL80, DL86 = "dl80", "dl86"

# ---- DL'80 ---------------------------------------------------------------
UNIT80_US = 3125
# Between the two copies of a byte, the wire idle for as long as a byte.
GAP80_UNITS = 8

# What a record player is told and tells, by byte.
BG_PLAY, BG_NEXT, BG_PREV, SYS_STANDBY = 0xA9, 0x95, 0xF3, 0xCB
BG_PLAYING, BG_STANDBY, BG_STOPPED = 0xC3, 0xC5, 0xCE
# What a Beogram has been seen to say instead: this when it starts, by its
# own key or told to, and this on its standby key.
BG_STARTED, BG_STANDBY_KEY = 0xFC, 0xF1
DL80_NAMES = {
    0xA9: "play", 0x95: "next track", 0xF3: "track back", 0xCB: "standby (all)",
    0xCF: "stop", 0xCD: "pause", 0xC9: "pause", 0xD5: "start",
    0x9A: "record player standby", 0xC3: "record player playing",
    0xC5: "record player in standby", 0xCE: "record player stopped",
    0xC8: "record player has no record", 0xFC: "record player started / release",
    0xF1: "record player standby key", 0xEF: "show status",
    0xAB: "tape play", 0xB5: "tape stop", 0xAF: "tape rewind", 0xB1: "tape wind",
    0xAD: "tape record", 0x99: "tape next", 0x9B: "tape standby",
    0xB7: "tape playing", 0xB4: "tape stopped", 0xC1: "tape in standby",
}


def dl80_durations(code: int) -> List[int]:
    """A byte as the sender puts it on the wire, twice: lengths in
    microseconds, low first, low and idle in turn."""
    if not 0x80 <= code <= 0xFF:
        raise ValueError("a DL'80 byte starts with its top bit set: 80 to ff")
    levels = [int(b) for b in format(code, "08b")]
    levels = levels + [0] * GAP80_UNITS + levels
    out: List[int] = []
    for i, level in enumerate(levels):
        if i and level == levels[i - 1]:
            out[-1] += UNIT80_US
        else:
            out.append(UNIT80_US)
    if levels[-1] == 0:
        out.pop()
    return out


class Dl80Decoder:
    """Bytes out of the wire's timings. The second copy of a byte is
    dropped."""

    def __init__(self, repeat_s: float = 0.15, now=time.monotonic):
        self.repeat_s, self.now = repeat_s, now
        self._bits: Optional[List[int]] = None
        self._last: Tuple[int, float] = (-1, 0.0)

    def feed(self, low: bool, us: int) -> List[int]:
        units = max(1, round(us / UNIT80_US))
        if self._bits is None:
            if not low:
                return []
            self._bits = []
        self._bits += [1 if low else 0] * min(units, 8 - len(self._bits))
        if len(self._bits) < 8:
            return []
        return self._done()

    def finish(self) -> List[int]:
        """The wire went quiet: a byte that ended on idle units is whole."""
        if not self._bits:
            self._bits = None
            return []
        self._bits += [0] * (8 - len(self._bits))
        return self._done()

    def _done(self) -> List[int]:
        code = int("".join(map(str, self._bits)), 2)
        self._bits = None
        t = self.now()
        last, at = self._last
        self._last = (code, t)
        if code == last and t - at < self.repeat_s:
            return []
        return [code]


# ---- DL'86 ---------------------------------------------------------------
PULSE86 = 1560
# The idle after a pulse: from one pulse to the next 1, 2, 3, 4 and 5 times
# 3.125 ms.
GAP86 = {"0": 1565, "same": 4690, "1": 7815, "end": 10940, "start": 14065}
# Where one gap ends and the next begins, read off the middle between them.
_GAP86_LIMITS = ((3100, "0"), (6250, "same"), (9400, "1"), (12500, "end"), (16000, "start"))

# The address the music system listens to a key on, and the one for all.
DL86_TO, DL86_ALL = 0x01, 0x0F

# A system's status: its first six bits, then who says it, the source,
# two fields of four bits and two bytes.
STATUS86 = "001110"
SOURCES86 = {0b00000: "TV", 0b00001: "RADIO", 0b10000: "A.TUN", 0b10001: "A.TAPE",
             0b10010: "CD", 0b10011: "PHONO", 0b10101: "A.AUX"}


def dl86_key(key: int, to: int = DL86_TO) -> str:
    """A Beo4 key as the 17 bits a music system takes it as."""
    if not (0 <= key <= 0xFF and 0 <= to <= 0xFF):
        raise ValueError("a key and an address are a byte each")
    return "0" + format(to, "08b") + format(key, "08b")


def dl86_durations(bits: str) -> List[int]:
    """A frame as the sender puts it on the wire: the start, each bit by the
    gap after its pulse, the end and a last pulse."""
    if not bits or set(bits) - {"0", "1"} or len(bits) > 128:
        raise ValueError("a DL'86 frame is 1 to 128 bits of 0 and 1")
    out = [PULSE86, GAP86["0"], PULSE86, GAP86["0"], PULSE86, GAP86["start"]]
    last = "1"
    for b in bits:
        out += [PULSE86, GAP86["same"] if b == last else GAP86[b]]
        last = b
    return out + [PULSE86, GAP86["end"], PULSE86]


def _gap86(us: int) -> Optional[str]:
    for limit, name in _GAP86_LIMITS:
        if us < limit:
            return name
    return None


class Dl86Decoder:
    """Frames, as strings of bits, out of the wire's timings."""

    def __init__(self):
        self._bits: Optional[List[str]] = None
        self._last = "1"

    def feed(self, low: bool, us: int) -> List[str]:
        if low:
            if us > 3 * PULSE86:
                self._bits = None
            return []
        gap = _gap86(us)
        if gap == "start":
            self._bits = []
            self._last = "1"
            return []
        if self._bits is None:
            return []
        if gap == "end":
            bits, self._bits = "".join(self._bits), None
            return [bits] if bits else []
        if gap is None:
            self._bits = None
        elif gap == "same":
            self._bits.append(self._last)
        elif gap == self._last:
            self._bits = None       # a 0 after a 0 or a 1 after a 1 is not a step
        else:
            self._bits.append(gap)
            self._last = gap
        return []

    def finish(self) -> List[str]:
        self._bits = None
        return []


def dl86_status(bits: str) -> Optional[dict]:
    """A system's status frame in its fields, or None for another frame."""
    if len(bits) != 40 or not bits.startswith(STATUS86):
        return None
    source = int(bits[11:16], 2)
    return {"from": int(bits[6:11], 2), "source": SOURCES86.get(source, "%02x" % source),
            "sub": int(bits[16:20], 2), "mod": int(bits[20:24], 2),
            "data": (int(bits[24:32], 2), int(bits[32:40], 2))}


def describe(kind: str, value) -> str:
    """A byte or frame in words, as far as it is known."""
    if kind == DL80:
        return "%02x %s" % (value, DL80_NAMES.get(value, ""))
    text = "%d bits %s" % (len(value), value)
    if len(value) == 17 and value[0] == "0":
        to, key = int(value[1:9], 2), int(value[9:], 2)
        text += " (to %02x, key %02x)" % (to, key)
    status = dl86_status(value)
    if status:
        text += " (status: %s)" % status["source"]
    return text


# ---- the MasterDataTool v1: the kernel's infrared pins -------------------
# From linux/lirc.h.
LIRC_GET_FEATURES = 0x80046900
LIRC_SET_SEND_CARRIER = 0x40046913
LIRC_SET_REC_TIMEOUT = 0x40046918
LIRC_CAN_SEND_PULSE = 0x00000002
LIRC_CAN_REC_MODE2 = 0x00040000
MODE2_SPACE, MODE2_PULSE, MODE2_TIMEOUT = 0x00000000, 0x01000000, 0x03000000

# How long the wire is idle before the receiver calls it quiet. Its own
# default, set by the remote control map it is loaded with, is shorter than
# a DL'86 start or a DL'80 byte's idle units and the gap after them.
REC_TIMEOUT_US = 60000

# The pin that turns the v1's receive buffer on, low.
MDT1_RX_ENABLE_GPIO = 12


def _features(path: str) -> int:
    import fcntl
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        buf = bytearray(4)
        fcntl.ioctl(fd, LIRC_GET_FEATURES, buf)
        return struct.unpack("I", buf)[0]
    finally:
        os.close(fd)


def find_lirc(paths=None, features=_features) -> Tuple[Optional[str], Optional[str]]:
    """The receiving and the sending device among /dev/lirc*."""
    rx = tx = None
    for path in sorted(paths if paths is not None else glob.glob("/dev/lirc[0-9]*")):
        try:
            f = features(path)
        except OSError:
            continue
        if f & LIRC_CAN_SEND_PULSE and tx is None:
            tx = path
        elif f & LIRC_CAN_REC_MODE2 and rx is None:
            rx = path
    return rx, tx


def set_pin_low(gpio: int) -> None:
    """Drive a pin low, with whichever tool the system has."""
    for cmd in (["pinctrl", "set", str(gpio), "op", "dl"],
                ["raspi-gpio", "set", str(gpio), "op", "dl"]):
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=5)
            return
        except (OSError, subprocess.SubprocessError):
            continue
    log.warning("could not drive pin %d low: the receive buffer may stay off", gpio)


class LircPort:
    """The wire as the kernel's receiver and sender give it: timings in
    microseconds. What the sender puts on the wire comes back on the
    receiver, and is left out."""

    name = "MasterDataTool v1"

    def __init__(self, rx: Optional[str] = None, tx: Optional[str] = None,
                 enable_gpio: Optional[int] = MDT1_RX_ENABLE_GPIO):
        self.rx, self.tx, self.enable_gpio = rx, tx, enable_gpio
        self._on_timing: Optional[Callable[[Optional[bool], int], None]] = None
        self._quiet_until = 0.0
        self._lock = threading.Lock()

    def start(self, on_timing=None, on_frame=None) -> None:
        if self.rx is None or self.tx is None:
            rx, tx = find_lirc()
            self.rx, self.tx = self.rx or rx, self.tx or tx
        if self.enable_gpio is not None:
            set_pin_low(self.enable_gpio)
        self._on_timing = on_timing
        if self.rx:
            threading.Thread(target=self._read, daemon=True, name="datalink-rx").start()
        if not self.rx or not self.tx:
            log.warning("Datalink: no %s found among the infrared devices; the start-up file "
                        "needs the gpio-ir and gpio-ir-tx overlays",
                        "receiver" if not self.rx else "sender")
        log.info("Datalink on %s: receives on %s, sends on %s", self.name, self.rx, self.tx)

    def _read(self) -> None:
        import fcntl
        fd = os.open(self.rx, os.O_RDONLY)
        try:
            fcntl.ioctl(fd, LIRC_SET_REC_TIMEOUT, struct.pack("I", REC_TIMEOUT_US))
        except OSError as e:
            log.warning("Datalink receiver: could not set its timeout: %s", e)
        while True:
            try:
                data = os.read(fd, 4 * 64)
            except OSError as e:
                log.warning("Datalink receiver: %s", e)
                time.sleep(1.0)
                continue
            for (v,) in struct.iter_unpack("I", data[: len(data) - len(data) % 4]):
                mode, us = v & 0xFF000000, v & 0x00FFFFFF
                if time.monotonic() < self._quiet_until:
                    continue
                if mode == MODE2_PULSE:
                    self._on_timing(True, us)
                elif mode == MODE2_SPACE:
                    self._on_timing(False, us)
                elif mode == MODE2_TIMEOUT:
                    self._on_timing(None, us)

    def send_timings(self, durations: List[int]) -> None:
        if not self.tx:
            raise OSError("there is no Datalink sender")
        import fcntl
        with self._lock:
            fd = os.open(self.tx, os.O_WRONLY)
            try:
                fcntl.ioctl(fd, LIRC_SET_SEND_CARRIER, struct.pack("I", 0))
                self._quiet_until = time.monotonic() + sum(durations) / 1e6 + 0.05
                os.write(fd, struct.pack("%dI" % len(durations), *durations))
            finally:
                os.close(fd)

    def send(self, kind: str, value) -> None:
        self.send_timings(dl80_durations(value) if kind == DL80 else dl86_durations(value))


class Mdt2Port:
    """The wire through the v2's controller, which encodes and decodes it."""

    name = "MasterDataTool v2"

    def __init__(self, transport):
        self.transport = transport

    def start(self, on_timing=None, on_frame=None) -> None:
        self.transport.on_datalink = on_frame
        log.info("Datalink on %s", self.name)

    def send(self, kind: str, value) -> None:
        if kind == DL80:
            self.transport.send_dl80(value)
        else:
            self.transport.send_dl86(value)


class Datalink:
    """The wire to one product: a record player on DL'80, or a music system
    on DL'86. What goes each way is kept for the product's page."""

    def __init__(self, port, kind: str):
        if kind not in (DL80, DL86):
            raise ValueError("a Datalink product is on dl80 or dl86")
        self.port, self.kind = port, kind
        self.listeners: List[Callable[[str, object], None]] = []
        self.seen: "collections.deque" = collections.deque(maxlen=40)
        self._decoder = Dl80Decoder() if kind == DL80 else Dl86Decoder()

    def start(self) -> "Datalink":
        self.port.start(on_timing=self._timing, on_frame=self._frame)
        return self

    def _timing(self, low: Optional[bool], us: int) -> None:
        got = self._decoder.finish() if low is None else self._decoder.feed(low, us)
        for value in got:
            self._frame(self.kind, value)

    def _frame(self, kind: str, value) -> None:
        self._keep("in", kind, value)
        for fn in list(self.listeners):
            try:
                fn(kind, value)
            except Exception:      # noqa: BLE001
                log.exception("Datalink listener failed on %s", describe(kind, value))

    def _keep(self, way: str, kind: str, value) -> None:
        self.seen.append({"t": time.time(), "way": way, "kind": kind,
                          "value": value if kind == DL86 else "%02x" % value,
                          "text": describe(kind, value)})
        log.info("Datalink %s %s", "<<" if way == "in" else ">>", describe(kind, value))

    def send(self, kind: str, value) -> None:
        self.port.send(kind, value)
        self._keep("out", kind, value)

    def send80(self, code: int) -> None:
        self.send(DL80, code)

    def send86(self, bits: str) -> None:
        self.send(DL86, bits)

    def state(self) -> dict:
        return {"interface": self.port.name, "kind": self.kind, "seen": list(self.seen)}


def parse_frame(kind: str, text: str):
    """What the page asks to send: a byte in hex for DL'80; for DL'86 bits of
    0 and 1, or a Beo4 key in hex, as 17 bits to the music system."""
    text = (text or "").strip().lower().replace(" ", "")
    if kind == DL80:
        code = int(text[2:] if text.startswith("0x") else text, 16)
        dl80_durations(code)
        return code
    if kind == DL86:
        if len(text) > 2 and not set(text) - {"0", "1"}:
            dl86_durations(text)
            return text
        return dl86_key(int(text[2:] if text.startswith("0x") else text, 16))
    raise ValueError("dl80 or dl86")


def open_datalink(kind: str, interface: str, transport=None) -> Datalink:
    """The wire on the interface the product has."""
    if interface == "mdt2":
        if transport is None:
            from beo.masterlink.mdt2 import Mdt2Transport
            transport = Mdt2Transport(os.environ.get("BEO_ML_PORT", "/dev/serial0"))
            transport.start(lambda _tg: None)
        port = Mdt2Port(transport)
    else:
        port = LircPort()
    return Datalink(port, kind).start()


__all__ = ["BG_NEXT", "BG_PLAY", "BG_PLAYING", "BG_PREV", "BG_STANDBY", "BG_STANDBY_KEY",
           "BG_STARTED", "BG_STOPPED", "DL80",
           "DL86", "DL86_ALL", "Datalink", "Dl80Decoder", "Dl86Decoder", "LircPort",
           "Mdt2Port", "SYS_STANDBY", "describe", "dl86_status", "dl80_durations", "dl86_durations", "dl86_key",
           "find_lirc", "open_datalink", "parse_frame"]
