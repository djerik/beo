"""What differs between one music system and the next, as data.

A music system is driven the same way whatever it is: keys in, the machine's
own status out. What is its own is which sources it has, how many discs, and
the timings of the few sequences that had to be measured on it. A profile says
those, and says whether they were measured or assumed.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from .codec import (AUDIO_MASTER, Beo4, DEST_AUDIO, DEST_VIDEO, SRC_A_AUX, SRC_A_MEM, SRC_CD,
                    SRC_DTV, SRC_DVD, SRC_N_MUSIC, SRC_N_RADIO, SRC_PC, SRC_RADIO, SRC_TV,
                    SRC_V_AUX, SRC_V_MEM, VIDEO_MASTER)


@dataclass(frozen=True)
class Source:
    """One source of a music system: the slot it is known by, the byte that
    names it in a telegram, and the key that selects it. `label` is what the
    remote and the converter call it where that is not the slot; `measured`
    says whether its byte has been seen from a real machine. `address` is
    the master the source is on, and so the one its keys are sent to."""

    key: str
    code: int
    select: Beo4
    label: str = ""
    measured: bool = True
    address: int = AUDIO_MASTER

    @property
    def name(self) -> str:
        return self.label or self.key

    @property
    def dest(self) -> int:
        """What kind of product a key for this source is aimed at."""
        return DEST_VIDEO if self.address == VIDEO_MASTER else DEST_AUDIO


@dataclass(frozen=True)
class DiscSelection:
    """How a machine with several discs is brought to one of them.

    A bare digit is tried first. When it goes unanswered the machine is taken
    off the source and brought back, standby, source key, digit, which opens
    the window in which a digit means disc. Every number is the machine's
    own, so none of them has a default.
    """

    count: int
    digit_timeout_s: float          # a bare digit's wait for the new disc
    standby_delay_s: float          # standby, then the source key
    digit_delay_s: float            # the source key, then the digit
    confirm_timeout_s: float        # the standby route's wait for the new disc


@dataclass(frozen=True)
class MusicSystemProfile:
    """One music system, or a television on the bus as its video master.
    `verified` says whether it has been run against the real machine. The
    first source is the one the queued operations are confirmed on; `discs`
    is None for a machine that has no discs to choose between."""

    key: str
    name: str
    verified: bool
    sources: Tuple[Source, ...]
    discs: Optional[DiscSelection] = None
    # Sources the machine has that only play when something is plugged in:
    # offered, switched off until the owner switches them on.
    extra: Tuple[Source, ...] = ()

    @property
    def main(self) -> Source:
        return self.sources[0]

    def source(self, key: str) -> Optional[Source]:
        """The source in a slot, whatever the case the slot is written in."""
        for s in self.sources:
            if s.key == key.upper():
                return s
        return None

    def source_coded(self, code: Optional[int]) -> Optional[Source]:
        """The source a telegram's source byte names, if it is one of ours."""
        for s in self.sources:
            if s.code == code:
                return s
        return None


CD = Source("CD", SRC_CD, Beo4.CD)
RADIO = Source("RADIO", SRC_RADIO, Beo4.RADIO)
# A.AUX's slot is the one a converter lists it under to other products; no
# list with A.MEM in it has been seen, so its slot is only its name.
A_MEM = Source("A_MEM", SRC_A_MEM, Beo4.A_MEM, "A.MEM", measured=False)
A_AUX = Source("AUX_A", SRC_A_AUX, Beo4.A_AUX, "A.AUX", measured=False)

# Every source an audio master can put on the bus, in the remote's order.
AUDIO_SOURCES = (RADIO, A_MEM, CD, A_AUX)

# The sources a Source Center puts on the bus when the audio master asks it
# for them. Selected by their key at the master, like its own.
N_RADIO = Source("N_RADIO", SRC_N_RADIO, Beo4.N_RADIO, "N.RADIO")
N_MUSIC = Source("N_MUSIC", SRC_N_MUSIC, Beo4.N_MUSIC, "N.MUSIC")
NETWORK_SOURCES = (N_RADIO, N_MUSIC)


def _video(key: str, code: int, select: Beo4, label: str = "") -> Source:
    return Source(key, code, select, label, measured=False, address=VIDEO_MASTER)


TV = _video("TV", SRC_TV, Beo4.TV)
DTV = _video("DTV", SRC_DTV, Beo4.DTV)
DVD = _video("DVD", SRC_DVD, Beo4.DVD)
V_MEM = _video("V_MEM", SRC_V_MEM, Beo4.V_MEM, "V.MEM")
V_AUX = _video("V_AUX", SRC_V_AUX, Beo4.V_AUX, "V.AUX")
PC = _video("PC", SRC_PC, Beo4.PC)

# Every source a video master can put on the bus that a key selects, in the
# remote's order.
VIDEO_SOURCES = (TV, DTV, DVD, V_MEM, V_AUX, PC)

CD_AND_RADIO = (CD, RADIO)

BS9000 = MusicSystemProfile(
    "bs9000", "BeoSound 9000", True, CD_AND_RADIO,
    DiscSelection(count=6, digit_timeout_s=3.0, standby_delay_s=3.5, digit_delay_s=0.3,
                  confirm_timeout_s=10.0),
    extra=(A_AUX,))

# Written from what these machines are, and not from the bus: one disc, and
# the two sources each of them has. Any further source one of them has is left
# out until its byte has been seen in a telegram.
BS3000 = MusicSystemProfile("bs3000", "BeoSound 3000", False, CD_AND_RADIO)
BS3200 = MusicSystemProfile("bs3200", "BeoSound 3200", False, CD_AND_RADIO)
BS4 = MusicSystemProfile("bs4", "BeoSound 4", False, CD_AND_RADIO)
BC2 = MusicSystemProfile("bc2", "BeoCenter 2", False, CD_AND_RADIO)

# A television as the video master: its own tuner, and what may be plugged
# into it switched off until the owner says it is there.
BEOVISION = MusicSystemProfile("beovision", "BeoVision", False, (TV,), extra=VIDEO_SOURCES[1:])

# A music system from before Master Link, told the same Beo4 keys over
# Datalink '86: CD and radio, and the tape deck when one is there.
BEOSYSTEM = MusicSystemProfile("beosystem", "BeoSystem on Datalink", False, CD_AND_RADIO,
                               extra=(A_MEM,))

PROFILES: Dict[str, MusicSystemProfile] = {p.key: p for p in (BS9000, BS3000, BS3200, BS4, BC2,
                                                               BEOVISION, BEOSYSTEM)}
