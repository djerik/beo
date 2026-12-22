"""Inputs behind a switch: one converter, several sockets in front of it.

A sound card can have more inputs than converters, with a switch in front
that picks the one heard. On a MasterDataTool the bus's audio pairs and the
Datalink socket go into the same converter. An input is then named by the
card and how its switches are to stand, after a bar each:

    plughw:CARD=sndrpihifiberry,DEV=0|ADC Left Capture Source=VINL4[SE]
        |ADC Right Capture Source=VINR4[SE]

on one line. A switch is a mixer control of the card's, by its name and the value to
set; or, where the card's driver has none, a register of the converter's,
``i2c:<bus>:<address>:<register>=<value>``. Each is set when the input is
opened, and put back as it stood when it is closed, so the input the card
had before is heard again.
"""
from __future__ import annotations

import logging
import re
import subprocess
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger("beo-adapter.switches")

Run = Callable[[List[str]], str]


def _run(cmd: List[str]) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=5).stdout


def split(device: str) -> Tuple[str, List[str]]:
    """The card and its switches."""
    parts = [p.strip() for p in (device or "").split("|")]
    return parts[0], [p for p in parts[1:] if "=" in p]


def card_of(device: str) -> str:
    """The card a device is on, as amixer takes it."""
    m = re.search(r"CARD=([^,|]+)", device)
    if m:
        return m.group(1)
    m = re.match(r"(?:plug)?hw:(\w+)", device)
    return m.group(1) if m else "0"


class Switches:
    """The switches of one input: set, and put back."""

    def __init__(self, device: str, run: Run = _run):
        self.card_device, self.items = split(device)
        self.card = card_of(self.card_device)
        self.run = run
        self._before: List[str] = []

    def _get(self, item: str) -> Optional[str]:
        name = item.split("=", 1)[0]
        if name.startswith("i2c:"):
            _, bus, addr, reg = name.split(":")
            return "%s=%s" % (name, self.run(["i2cget", "-f", "-y", bus, addr, reg]).strip())
        out = self.run(["amixer", "-c", self.card, "sget", name])
        m = re.search(r"Item0: '([^']*)'", out)
        return "%s=%s" % (name, m.group(1)) if m else None

    def _set(self, item: str) -> None:
        name, value = item.split("=", 1)
        if name.startswith("i2c:"):
            _, bus, addr, reg = name.split(":")
            self.run(["i2cset", "-f", "-y", bus, addr, reg, value, "b"])
        else:
            self.run(["amixer", "-c", self.card, "-q", "sset", name, value])

    def apply(self) -> None:
        self._before = []
        for item in self.items:
            try:
                before = self._get(item)
                self._set(item)
                if before:
                    self._before.append(before)
            except Exception as e:      # noqa: BLE001
                log.warning("could not set %s on %s: %s", item, self.card, e)
        if self.items:
            log.info("%s set to %s", self.card, ", ".join(self.items))

    def restore(self) -> None:
        for item in reversed(self._before):
            try:
                self._set(item)
            except Exception as e:      # noqa: BLE001
                log.warning("could not put %s back on %s: %s", item, self.card, e)
        self._before = []


class SwitchedInput:
    """A capture with its switches set while it runs."""

    def __init__(self, capture, switches: Switches):
        self.capture, self.switches = capture, switches
        self.format = getattr(capture, "format", None)

    def start(self) -> "SwitchedInput":
        self.switches.apply()
        self.capture.start()
        return self

    def stop(self) -> None:
        self.capture.stop()
        self.switches.restore()

    def read_block(self):
        return self.capture.read_block()

    def __getattr__(self, name):
        return getattr(self.capture, name)


def card_switches(card: str, run: Run = _run) -> List[Dict[str, object]]:
    """The switches a card's driver has: its mixer controls that pick an
    input, with the values each can take and where it stands."""
    try:
        out = run(["amixer", "-c", card, "contents"])
    except Exception:      # noqa: BLE001
        return []
    controls, cur = [], None
    for line in out.splitlines():
        m = re.match(r"numid=\d+,iface=MIXER,name='([^']*)'", line)
        if m:
            cur = {"name": m.group(1), "items": [], "enum": False, "value": None}
            controls.append(cur)
            continue
        if cur is None:
            continue
        if "type=ENUMERATED" in line:
            cur["enum"] = True
        m = re.match(r"\s*; Item #(\d+) '([^']*)'", line)
        if m:
            cur["items"].append(m.group(2))
        m = re.match(r"\s*: values=(\d+)", line)
        if m and cur["enum"] and cur["items"]:
            i = int(m.group(1))
            cur["value"] = cur["items"][i] if i < len(cur["items"]) else None
    return [{"name": c["name"], "items": c["items"], "value": c["value"]}
            for c in controls if c["enum"] and re.search(r"input|source|mux|select", c["name"], re.I)]


# How a MasterDataTool's converter is set to its Datalink socket, its
# fourth input, whether a record player or a music system is on it; the
# third is a line input of its own. By the driver's controls where it has
# them, and else by the converter's input registers.
MDT_ADC = "1:0x4a"
_SOCKET = (("ADC Left Capture Source", "VINL4[SE]"), ("ADC Right Capture Source", "VINR4[SE]"),
           "0x48")
DATALINK_INPUTS = {"system": _SOCKET, "beogram": _SOCKET}


def datalink_input(card_device: str, which: str, switches: List[Dict[str, object]]) -> str:
    """The card's input from the Datalink socket, for a music system or a
    record player."""
    left, right, register = DATALINK_INPUTS[which]
    have = {c["name"]: c["items"] for c in switches}
    if left[1] in have.get(left[0], ()) and right[1] in have.get(right[0], ()):
        items = ["%s=%s" % left, "%s=%s" % right]
    else:
        items = ["i2c:%s:0x06=%s" % (MDT_ADC, register), "i2c:%s:0x07=%s" % (MDT_ADC, register)]
    return "|".join([card_device] + items)


__all__ = ["DATALINK_INPUTS", "SwitchedInput", "Switches", "card_of", "card_switches",
           "datalink_input", "split"]
