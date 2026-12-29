"""MasterLink telegrams: parse, build, checksum, and the payload decoders.

There is no official specification; the layout below is the one the bus
carries, with names from the interface vendor's public protocol notes.

Telegram layout:

    byte 00  TO           c0 video master, c1 audio master, c2 source center,
                          80 all, 83 all link devices, 06 link node (us)
    byte 01  FROM
    byte 02  01           always
    byte 03  TYPE         0a command, 0b request, 14 response, 2c display, 5e config
    byte 04  destination source (or 00)
    byte 05  origin source (or 00)
    byte 06  00           always
    byte 07  PAYLOAD TYPE
    byte 08  payload length
    byte 09  header flag  not a constant: 01 on requests, 02 on Beo4 presses,
                          the reply subtype on 0x08 answers, the lock step
                          on 0x5c
    byte 10..n-3  payload
    byte n-2 checksum     sum of all preceding bytes & 0xff
    byte n-1 00           end of telegram

The checksum and trailing 00 are part of `Telegram.raw`; `Telegram.body` is
everything before them.
"""
from __future__ import annotations

import enum
from dataclasses import dataclass

from beo.product.playback import PlayState
from typing import Optional

HEADER_LEN = 10
MIN_LEN = HEADER_LEN + 2

# Addresses
TO_ALL = 0x80
VIDEO_MASTER = 0xC0
AUDIO_MASTER = 0xC1
SOURCE_CENTER = 0xC2
LINK_NODE = 0x06          # the address we use when acting as a link room node

ADDR_NAMES = {0x80: "ALL", 0x81: "ALL AUDIO LINK", 0x82: "ALL VIDEO LINK",
              0x83: "ALL LINK DEVICES", 0xC0: "VIDEO MASTER", 0xC1: "AUDIO MASTER",
              0xC2: "SOURCE CENTER", 0x06: "LINK NODE", 0x01: "?", 0xF0: "MLGW"}

# Telegram types (byte 03)
CMD, REQ, RESP, DISPLAY = 0x0A, 0x0B, 0x14, 0x2C
TYPE_NAMES = {0x0A: "COMMAND", 0x0B: "REQUEST", 0x14: "RESPONSE", 0x2C: "DISPLAY", 0x5E: "CONFIG"}

# Payload types (byte 07)
PL_MASTER_PRESENT = 0x04
PL_DISTRIBUTED_SOURCE = 0x08
PL_BEO4_KEY = 0x0D
PL_STANDBY = 0x10
PL_RELEASE = 0x11
PL_MLGW_BEO4 = 0x20
PL_CLOCK = 0x40
PL_LINK_CONNECT_STATUS = 0x44
PL_LINK_CONNECT = 0x45
PL_NAK = 0x50
PL_LOCK_MANAGER = 0x5C
PL_DISTRIBUTION_REQUEST = 0x6C
PL_STATUS_INFO = 0x87

# Sources
SRC_CD, SRC_N_MUSIC, SRC_N_RADIO, SRC_RADIO = 0x8D, 0x7A, 0xA1, 0x6F
# Never seen in a telegram from a machine: the values the public gateway
# protocol lists for them.
SRC_A_MEM, SRC_A_AUX = 0x79, 0x97
# A video master's sources, from the same list and never seen either.
SRC_TV, SRC_V_MEM, SRC_DTV, SRC_DVD, SRC_V_AUX, SRC_PC = 0x0B, 0x15, 0x1F, 0x29, 0x33, 0x47

HEARTBEAT = bytes.fromhex("8001015e000000140001f500")


class Beo4(enum.IntEnum):
    """Beo4 key codes as they appear in the 0x20 / 0x0d telegrams."""
    DIGIT_0 = 0x00
    DIGIT_1 = 0x01
    DIGIT_2 = 0x02
    DIGIT_3 = 0x03
    DIGIT_4 = 0x04
    DIGIT_5 = 0x05
    DIGIT_6 = 0x06
    DIGIT_7 = 0x07
    DIGIT_8 = 0x08
    DIGIT_9 = 0x09
    STORE = 0x0B
    STANDBY = 0x0C
    SELECT = 0x13
    STEP_UP = 0x1E
    STEP_DOWN = 0x1F
    GOTO = 0x20
    EJECT = 0x2D
    REWIND = 0x32
    RETURN = 0x33
    WIND = 0x34
    PLAY = 0x35
    STOP = 0x36
    RECORD = 0x37
    SLEEP = 0x47
    VOLUME_UP = 0x60
    VOLUME_DOWN = 0x64
    KEY_RELEASE = 0x7E
    MUTE = 0x0D
    TV = 0x80
    RADIO = 0x81
    V_AUX = 0x82
    A_AUX = 0x83
    V_MEM = 0x85
    DVD = 0x86
    DTV = 0x8A
    PC = 0x8B
    A_MEM = 0x91
    CD = 0x92
    N_RADIO = 0x93      # same code as PHONO on older remotes
    N_MUSIC = 0x94
    CD2_JOIN = 0x97
    SHIFT_0 = 0xC0
    SHIFT_1_RANDOM = 0xC1
    SHIFT_3_REPEAT = 0xC3


# The bus reports play state as one byte. The byte is Master Link's; the state
# is the product's, and lives in beo.product so the app side and the BeoLink
# side read the same member instead of each being told separately.
#
#   0x01 covers stop AND pause: the audio master does not distinguish on the bus.
PLAY_STATE_FROM_BYTE = {
    0x00: PlayState.UNKNOWN,
    0x01: PlayState.STOP,
    0x02: PlayState.PLAY,
    0x03: PlayState.WIND,
    0x04: PlayState.REWIND,
    0x06: PlayState.STANDBY,
    0x07: PlayState.NO_MEDIA,   # "Load / No Media": an empty tray
}


def checksum(data: bytes) -> int:
    return sum(data) & 0xFF


def add_checksum(body: bytes) -> bytes:
    """body = everything up to and including the payload → complete telegram."""
    return bytes(body) + bytes([checksum(body), 0x00])


class TelegramError(ValueError):
    pass


@dataclass(frozen=True)
class Telegram:
    raw: bytes                     # complete: header + payload + checksum + 00

    # ---- construction --------------------------------------------------
    @classmethod
    def parse(cls, raw: bytes) -> "Telegram":
        raw = bytes(raw)
        if len(raw) < MIN_LEN:
            raise TelegramError("too short: %d bytes" % len(raw))
        if raw[-1] != 0x00:
            raise TelegramError("does not end in 00")
        if raw[-2] != checksum(raw[:-2]):
            raise TelegramError("bad checksum %02x, expected %02x" % (raw[-2], checksum(raw[:-2])))
        if len(raw) != MIN_LEN + raw[8]:
            raise TelegramError("length %d does not match payload length byte %d" % (len(raw), raw[8]))
        return cls(raw)

    @classmethod
    def is_complete(cls, raw: bytes) -> bool:
        try:
            cls.parse(raw)
            return True
        except TelegramError:
            return False

    @classmethod
    def build(cls, to: int, frm: int, typ: int, payload_type: int, payload: bytes = b"",
              *, dst_source: int = 0, src_source: int = 0, flag: int = 0x01) -> "Telegram":
        body = bytes([to, frm, 0x01, typ, dst_source, src_source, 0x00,
                      payload_type, len(payload), flag]) + bytes(payload)
        return cls(add_checksum(body))

    @classmethod
    def from_body_hex(cls, hexstr: str) -> "Telegram":
        """From the checksum-less hex form (header + payload only)."""
        return cls(add_checksum(bytes.fromhex(hexstr)))

    # ---- fields ----------------------------------------------------------
    @property
    def to(self) -> int: return self.raw[0]
    @property
    def frm(self) -> int: return self.raw[1]
    @property
    def typ(self) -> int: return self.raw[3]
    @property
    def dst_source(self) -> int: return self.raw[4]
    @property
    def src_source(self) -> int: return self.raw[5]
    @property
    def payload_type(self) -> int: return self.raw[7]
    @property
    def flag(self) -> int: return self.raw[9]
    @property
    def payload(self) -> bytes: return self.raw[HEADER_LEN:-2]
    @property
    def body(self) -> bytes: return self.raw[:-2]
    @property
    def hex(self) -> str: return self.raw.hex()
    @property
    def is_heartbeat(self) -> bool: return self.raw == HEARTBEAT

    def __str__(self) -> str:
        lock = decode_lock(self)
        return "%s -> %s %s pl=%02x%s %s" % (
            ADDR_NAMES.get(self.frm, "%02x" % self.frm), ADDR_NAMES.get(self.to, "%02x" % self.to),
            TYPE_NAMES.get(self.typ, "%02x" % self.typ), self.payload_type,
            " " + lock if lock else "", self.raw.hex(" "))


# What a 0x20 key press is aimed at: an audio product, a video product, and
# 0x0F every product.
DEST_AUDIO, DEST_VIDEO = 0x01, 0x00

# ---------------------------------------------------------------- builders
def beo4_press(key: int, *, source: int = SRC_CD, frm: int = LINK_NODE, to: int = AUDIO_MASTER,
               dest: int = DEST_AUDIO) -> Telegram:
    """A virtual Beo4 press, in the 0x20 form the MLGW uses.

    Layout:  c1 06 01 0a 00 00 00 20 05 02 | 00 <dest> 00 <source> <key> | CS 00
    As a source center (frm=0xC2) the wake press carries source=0x6f with the
    N.* keys; both forms wake the audio master. ``dest`` says what kind of
    product the key is meant for.
    """
    return Telegram.build(to, frm, CMD, PL_MLGW_BEO4,
                          bytes([0x00, dest & 0xFF, 0x00, source & 0xFF, int(key) & 0xFF]),
                          flag=0x02)


def link_room_source_request(source: int = SRC_CD, *, to: int = AUDIO_MASTER) -> Telegram:
    """Connect to a master's source, as a link room: the master switches to it,
    starts it and puts its sound on the ML pairs, and answers with 0x44.

    This, and not the source's key, is how a link room changes source: a key
    selects the source on the master and leaves a disc standing still.
    Without the sound on the pairs the ADC sees silence and, because the
    HiFiBerry card is clocked by the MDT, arecord delivers no samples at all.

        c1 06 01 0b 00 00 00 45 07 01 | 02 <source> 00 02 01 00 00

    02 is the audio link, 00 after the source asks for no channel or track
    of its own, 01 00 is audio on and video off.
    """
    return Telegram.build(to, LINK_NODE, REQ, PL_LINK_CONNECT,
                          bytes([0x02, source & 0xFF, 0x00, 0x02, 0x01, 0x00, 0x00]), flag=0x01)


# The class a product gives itself in the presence question: a link room.
CLASS_LINK = 0x0A


def master_present_question(to: int = AUDIO_MASTER, *, frm: int = LINK_NODE) -> Telegram:
    """Whether the master is there, asked before connecting to its source.
    The master answers with a 0x04 response of its own class.

        c1 06 01 0b 00 00 00 04 03 04 | 0a 01 00
    """
    return Telegram.build(to, frm, REQ, PL_MASTER_PRESENT, bytes([CLASS_LINK, 0x01, 0x00]), flag=0x04)


def link_connect_standby(to: int, link: bytes, *, frm: int = LINK_NODE) -> Telegram:
    """STANDBY (0x10) of the link to a source the master has just left: the
    answer to a 0x44 that says the source was disconnected. `link` is the
    three bytes that 0x44 carries for it (payload bytes 4-6), sent back as
    they came.

        c1 06 01 0a 00 00 00 10 03 03 | <three bytes>
    """
    return Telegram.build(to, frm, CMD, PL_STANDBY, bytes(link[:3]), flag=0x03)


@dataclass(frozen=True)
class LinkConnectStatus:
    """A master's 0x44 answer: CONNECTED (05) to a source, DISCONNECTED (07)
    from one as it goes to another, or REFUSED (09) with a reason."""
    signal: int
    source: int
    payload: bytes

    CONNECTED, DISCONNECTED, REFUSED = 0x05, 0x07, 0x09

    @property
    def link(self) -> bytes:
        """The three bytes a STANDBY of this link sends back."""
        return self.payload[4:7]

    @property
    def new_source(self) -> Optional[int]:
        """The source a DISCONNECTED names as the one the master went to,
        when it is the long form that carries it."""
        return self.payload[12] if len(self.payload) >= 13 else None

    @property
    def reason(self) -> bytes:
        """What a refusal gives as its reason."""
        return self.payload[2:4]


def decode_link_connect_status(t: Telegram) -> Optional[LinkConnectStatus]:
    """0x44 as a response: the signal is the header flag, the source the
    second payload byte."""
    if t.payload_type != PL_LINK_CONNECT_STATUS or t.typ != RESP or len(t.payload) < 2:
        return None
    return LinkConnectStatus(t.flag, t.payload[1], t.payload)


def release_audio_master(frm: int = LINK_NODE) -> Telegram:
    """RELEASE (0x11) with no source: the audio master lets go of everything and
    switches off, display included, whoever else listens. For a machine we
    have no link to: one that plays by itself, or a network source.

        c1 06 01 0a 00 00 00 11 00 01

    The source byte must be 00. With a source in it the RELEASE names that one
    source and the machine plays on. The video master's STANDBY for all
    sources only stops playback and leaves the display on.
    """
    return Telegram.build(AUDIO_MASTER, frm, CMD, PL_RELEASE, b"", flag=0x01)


def link_standby(to: int = AUDIO_MASTER, *, frm: int = LINK_NODE) -> Telegram:
    """RELEASE (0x11) of the link room: the master lets go of it, and switches
    off when nobody else listens.

        c1 06 01 0a 00 00 00 11 02 02 | 01 00       audio link, no video link
    """
    return Telegram.build(to, frm, CMD, PL_RELEASE, bytes([0x01, 0x00]), flag=0x02)


def source_control(key: int, source: int, *, to: int = AUDIO_MASTER, frm: int = LINK_NODE) -> Telegram:
    """A key for the source a link room is connected to.

        c1 06 01 0a 00 00 00 0d 02 01 | <source> <key>
    """
    return Telegram.build(to, frm, CMD, PL_BEO4_KEY, bytes([source & 0xFF, int(key) & 0xFF]), flag=0x01)


def request(payload_type: int, *, frm: int = LINK_NODE, to: int = AUDIO_MASTER) -> Telegram:
    """An empty 0x0b request. The audio master answers 0x08/0x0b/0x44 and NAKs the rest.

    Never send 0x44 with an empty payload to the audio master: it switches the
    source to RADIO.
    """
    return Telegram.build(to, frm, REQ, payload_type, b"", flag=0x01)


# ---------------------------------------------------------------- decoders
@dataclass(frozen=True)
class StatusInfo:
    """0x87 STATUS_INFO as the audio master broadcasts it (33 bytes for CD)."""
    source: int
    disc: Optional[int]
    track: Optional[int]        # None = 0xff = "not known yet" (carry the old value)
    state: PlayState
    changed_disc: bool
    changed_track: bool
    changed_state: bool
    media_loaded: bool

    @property
    def is_echo(self) -> bool:
        """The audio master repeats every status ~0.1 s later with change mask 0x00."""
        return not (self.changed_disc or self.changed_track or self.changed_state)


def decode_status_info(t: Telegram) -> Optional[StatusInfo]:
    """CD layout:

        idx 10  source          idx 15  change mask: 0x02 disc, 0x08 track, 0x20 state
        idx 17  disc 1..6       idx 19  track, 0xff = unknown
        idx 21  play state      idx 11  0x09 = media
    """
    if t.payload_type != PL_STATUS_INFO or len(t.raw) < 23:
        return None
    r = t.raw
    mask = r[15]
    state = PLAY_STATE_FROM_BYTE.get(r[21], PlayState.UNKNOWN)
    return StatusInfo(source=r[10],
                      disc=r[17] if r[10] == SRC_CD else None,
                      track=None if r[19] == 0xFF else r[19],
                      state=state,
                      changed_disc=bool(mask & 0x02), changed_track=bool(mask & 0x08),
                      changed_state=bool(mask & 0x20), media_loaded=r[11] == 0x09)


def _bcd(b: int) -> int:
    return (b >> 4) * 10 + (b & 0x0F)


@dataclass(frozen=True)
class Clock:
    hour: int
    minute: int
    second: int
    day: int
    month: int
    year: int      # two digits


def decode_clock(t: Telegram) -> Optional[Clock]:
    """0x40 CLOCK, BCD. The audio master broadcasts it and accepts it from a source center."""
    if t.payload_type != PL_CLOCK or len(t.raw) < 21:
        return None
    p = t.raw[9:21]
    return Clock(_bcd(p[4]), _bcd(p[5]), _bcd(p[6]), _bcd(p[8]), _bcd(p[9]), _bcd(p[10]))


def encode_clock(hour: int, minute: int, second: int, day: int, month: int, year2: int,
                 *, frm: int = SOURCE_CENTER) -> Telegram:
    """The clock telegram a source center sends every 30 minutes (fields are BCD)."""
    def bcd(v: int) -> int:
        return ((v // 10) << 4) | (v % 10)
    body = bytes.fromhex("80") + bytes([frm]) + bytes.fromhex("011400000040" + "0b0b0a0003") + \
        bytes([bcd(hour), bcd(minute), bcd(second), 0x00, bcd(day), bcd(month), bcd(year2)])
    return Telegram(add_checksum(body))


def decode_display(t: Telegram) -> Optional[str]:
    """0x2c DISPLAY: the audio master sends its display text three ASCII characters at a time."""
    if t.typ != DISPLAY or len(t.raw) < 14:
        return None
    return "".join(chr(b) if 32 <= b < 127 else "." for b in t.raw[11:14])


def decode_beo4(t: Telegram) -> Optional[tuple]:
    """(key, source) for a 0x20 (MLGW form) or 0x0d (link node form) key telegram."""
    if t.payload_type not in (PL_MLGW_BEO4, PL_BEO4_KEY) or len(t.raw) < 12:
        return None
    return t.raw[-3], t.raw[-4]


def decode_nak(t: Telegram) -> Optional[bytes]:
    """0x50: the audio master echoes the rejected request. Returns the echoed bytes."""
    if t.payload_type != PL_NAK:
        return None
    return t.raw[9:-2]


# The lock: one key on the bus, which a product must hold to change what is
# distributed or to control a source (another source, another track). The
# step travels in the header flag (byte 09) and the payload is a single 01.
# Whoever wants the key asks everyone, the holder hands it over, the new
# holder acknowledges; when nobody answers, the key is declared lost and a
# master makes a new one.
LOCK_REQUEST, LOCK_TRANSFER, LOCK_REFUSED, LOCK_NEW_MANAGER, LOCK_LOST = 0x01, 0x02, 0x03, 0x04, 0x05
LOCK_STEPS = {LOCK_REQUEST: "REQUEST_KEY", LOCK_TRANSFER: "KEY_TRANSFER",
              LOCK_REFUSED: "KEY_TRANSFER_IMPOSSIBLE", LOCK_NEW_MANAGER: "NEW_LOCK_MANAGER",
              LOCK_LOST: "KEY_LOST"}

_LOCK_TYPES = {LOCK_REQUEST: REQ, LOCK_TRANSFER: RESP, LOCK_REFUSED: RESP,
               LOCK_NEW_MANAGER: CMD, LOCK_LOST: CMD}


def lock_telegram(step: int, to: int, *, frm: int = LINK_NODE) -> Telegram:
    """One step of the lock: the request goes to everyone as a request, the
    holder's answer back as a response, the acknowledgement and the lost key
    as commands.

        80 06 01 0b 00 00 00 5c 01 01 | 01     REQUEST_KEY
        06 c1 01 14 00 00 00 5c 01 02 | 01     KEY_TRANSFER, 03 when it cannot be given
        c1 06 01 0a 00 00 00 5c 01 04 | 01     NEW_LOCK_MANAGER
    """
    return Telegram.build(to, frm, _LOCK_TYPES[step], PL_LOCK_MANAGER, b"\x01", flag=step)


def decode_lock(t: Telegram) -> Optional[str]:
    """0x5c: the lock step a telegram carries, by name, or its byte when unknown."""
    if t.payload_type != PL_LOCK_MANAGER:
        return None
    return LOCK_STEPS.get(t.flag, "LOCK_%02x" % t.flag)


def is_global_release(t: Telegram) -> bool:
    """A master's "all off" to everyone: `80 c1 01 0a 00 00 00 11 00 01`, or
    the same from the video master when the television switches everything
    off.

    The audio master sends it after a Beo4 STANDBY sent from the MLGW address
    (0xF0), and distribution stops at the same moment. A STANDBY sent from a
    link node (0x06) only produces RELEASE telegrams to the source center and
    the master keeps playing — a link room's standby is the link room's, not
    the master's.
    """
    return (t.to == TO_ALL and t.frm in (AUDIO_MASTER, VIDEO_MASTER) and t.typ == CMD
            and t.payload_type == PL_RELEASE)


def decode_distributed_source(t: Telegram) -> Optional[int]:
    """Answer to a 0x08 / 0x0b request:

        06 c1 01 14 00 00 00 08 00 04                    flag 04 = no distributed source
        06 c1 01 14 00 00 00 08 05 06 02 01 00 a1 01     flag 06 = has source; byte 13 = source

    Returns the source byte, 0 for "no source", None if this is not such an answer.
    """
    if t.payload_type != PL_DISTRIBUTED_SOURCE or t.typ != RESP:
        return None
    if t.flag == 0x04:
        return 0
    if t.flag == 0x06 and len(t.raw) >= 15:
        return t.raw[13]
    return None
