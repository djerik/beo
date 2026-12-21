"""A Beoremote One paired with the product over Bluetooth.

The remote is a Bluetooth LE keyboard to the Pi: once BlueZ has paired it,
the kernel makes it input devices named after it, and its buttons arrive as
ordinary key events. They go where the app's commands go, so the remote does
on this product what it does on a speaker of B&O's own: volume, mute, play
and pause, the next and previous track, the digits and GO of the machine's
own remote, MUSIC to switch on, a long MUSIC to join what plays elsewhere in
the house, and the power button for standby.

The remote takes the product only when the product offers the service it
looks for; ``remote_service.py`` offers it and pairs remotes.
"""

import json
import logging
import os
import struct
import threading
import time
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple

log = logging.getLogger("beo-adapter.remote")

# The name the remote gives itself, and so its input devices.
REMOTE_NAME = "BEORC"
DEVICES_FILE = "/proc/bus/input/devices"

# struct input_event: the time, then type, code and value.
EVENT = struct.Struct("llHHi")
EV_KEY = 1
PRESS, RELEASE, REPEAT = 1, 0, 2
# Held by this process alone, so that the power button does not also reach
# the system, which would switch the Pi off.
EVIOCGRAB = 0x40044590

# Linux key codes, as the kernel names them, for the remote's buttons.
KEY_MUTE, KEY_VOLUMEDOWN, KEY_VOLUMEUP, KEY_POWER = 113, 114, 115, 116
KEY_PAUSE, KEY_STOP = 119, 128
KEY_NEXTSONG, KEY_PLAYPAUSE, KEY_PREVIOUSSONG, KEY_STOPCD = 163, 164, 165, 166
KEY_PLAY = 207
KEY_UP, KEY_LEFT, KEY_RIGHT, KEY_DOWN = 103, 105, 106, 108
KEY_SELECT = 353
KEY_CHANNELUP, KEY_CHANNELDOWN = 402, 403
# The remote's digits and its own source buttons come as numbered buttons.
BTN_DIGIT_0 = 260
BTN_MUSIC = 271

ACTIONS: Dict[int, str] = {
    KEY_VOLUMEUP: "volume_up", KEY_VOLUMEDOWN: "volume_down", KEY_MUTE: "mute",
    KEY_POWER: "standby",
    KEY_PLAY: "play_pause", KEY_PLAYPAUSE: "play_pause",
    KEY_PAUSE: "pause", KEY_STOP: "pause", KEY_STOPCD: "pause",
    # P+ and P- step through the tracks or stations, as the arrows do.
    KEY_NEXTSONG: "next", KEY_RIGHT: "next", KEY_UP: "next", KEY_CHANNELUP: "next",
    KEY_PREVIOUSSONG: "prev", KEY_LEFT: "prev", KEY_DOWN: "prev", KEY_CHANNELDOWN: "prev",
    KEY_SELECT: "go",
    BTN_MUSIC: "music",
}
for _digit in range(10):
    ACTIONS[BTN_DIGIT_0 + _digit] = "digit_%d" % _digit

# Held down, these go on while the button is: the volume, as on a speaker.
REPEATS = ("volume_up", "volume_down")
# How far one step of the volume buttons moves the app's level.
VOLUME_STEP = 2
# MUSIC held at least this long joins what plays elsewhere.
HOLD_S = 1.0
# The centre button on a Beoremote One, as a listener product hands it on.
GO = 0x13
# How often the remote is looked for while it is away or asleep.
LOOK_S = 3.0


def remote_devices(text: str) -> List[str]:
    """The event devices of the remote, from the kernel's list of input
    devices."""
    found = []
    for block in text.split("\n\n"):
        if REMOTE_NAME not in block:
            continue
        for line in block.splitlines():
            if line.startswith("H: Handlers="):
                found += ["/dev/input/" + h for h in line.split("=", 1)[1].split()
                          if h.startswith("event")]
    return found


def key_events(data: bytes) -> List[Tuple[int, int]]:
    """(code, value) of each key event in what was read from a device."""
    out = []
    for at in range(0, len(data) - EVENT.size + 1, EVENT.size):
        _s, _us, typ, code, value = EVENT.unpack_from(data, at)
        if typ == EV_KEY:
            out.append((code, value))
    return out


class Remote:
    """What the remote's buttons do. The facade is the one the app reaches,
    handed in so that it can be stood in for."""

    def __init__(self, facade, clock: Callable[[], float] = time.monotonic,
                 playing_elsewhere: Optional[Callable[[], Optional[str]]] = None):
        self.facade = facade
        self.clock = clock
        self.playing_elsewhere = playing_elsewhere or (lambda: find_playing(facade))
        self._held: Dict[int, float] = {}

    def key(self, code: int, value: int) -> None:
        action = ACTIONS.get(code)
        if action is None:
            if value == PRESS:
                log.info("remote: button %d does nothing here", code)
            return
        if action == "music":
            # Told apart by how long it was held, so it acts when let go.
            if value == PRESS:
                self._held[code] = self.clock()
            elif value == RELEASE and code in self._held:
                held = self.clock() - self._held.pop(code)
                self._do("join" if held >= HOLD_S else "music")
            return
        if value == PRESS or (value == REPEAT and action in REPEATS):
            self._do(action)

    def _do(self, action: str) -> None:
        log.info("remote: %s", action)
        f = self.facade
        try:
            if action in ("volume_up", "volume_down"):
                level = f._volume["level"] + (VOLUME_STEP if action == "volume_up" else -VOLUME_STEP)
                f.set_volume(level=level)
            elif action == "mute":
                f.set_volume(muted=not f._volume["muted"])
            elif action == "standby":
                f.go_standby()
            elif action == "play_pause":
                f.playback_command("pause" if f._active["state"] == "started" else "play")
            elif action == "pause":
                f.playback_command("pause")
            elif action in ("next", "prev"):
                f.playback_command("skip" if action == "next" else "prev")
            elif action == "go":
                f.listener_key(GO)
            elif action.startswith("digit_"):
                f.listener_key(int(action[len("digit_"):]))
            elif action == "music":
                self._music()
            elif action == "join":
                self._join()
        except Exception:      # noqa: BLE001
            log.exception("remote: %s failed", action)

    def _music(self) -> None:
        """Switch on with the source the machine last played, as MUSIC does
        on a speaker; one that is on already is left as it is."""
        f = self.facade
        if f._power["value"] != "standby" or getattr(f._beolink_in, "listening_to", None):
            return
        if f._ml is not None:
            f.wake_last()
        else:
            f.playback_command("play")

    def _join(self) -> None:
        """Join what another product plays, as a speaker's own Join does."""
        f = self.facade
        if f._beolink_in is None:
            log.warning("remote: the product does not listen to others, so there is nothing to join")
            return
        jid = self.playing_elsewhere()
        if jid is None:
            log.info("remote: nothing plays elsewhere to join")
            return
        log.warning("remote: joining %s", jid)
        f._beolink_in.join(jid)


def find_playing(facade, timeout: float = 1.5) -> Optional[str]:
    """The jid of a product that plays a source of its own, or None. Each
    is asked what it plays, as the app asks; one that plays another's
    source names that one, which is the one to join."""
    own = getattr(facade, "SERIAL", "")
    for peer in facade.peers():
        ip, jid = peer.get("ipAddress"), peer.get("jid", "")
        if not ip:
            continue
        try:
            with urllib.request.urlopen("http://%s:8080/BeoZone/Zone/ActiveSources" % ip,
                                        timeout=timeout) as r:
                exp = json.load(r).get("primaryExperience") or {}
        except (OSError, ValueError):
            continue
        source = exp.get("source") or {}
        leader = (source.get("product") or {}).get("jid") or jid
        if source.get("id") and own not in leader:
            return leader
    return None


class RemoteInput:
    """Reads the remote's devices while it is there, and looks for it again
    when it goes, as it does whenever it sleeps."""

    def __init__(self, remote: Remote, devices_file: str = DEVICES_FILE):
        self.remote = remote
        self.devices_file = devices_file
        self._stop = threading.Event()
        self._reading: Dict[str, threading.Thread] = {}

    def start(self) -> "RemoteInput":
        threading.Thread(target=self._look, daemon=True, name="remote-look").start()
        return self

    def close(self) -> None:
        self._stop.set()

    def _look(self) -> None:
        told = False
        while not self._stop.is_set():
            try:
                with open(self.devices_file, encoding="utf-8", errors="replace") as f:
                    paths = remote_devices(f.read())
            except OSError:
                paths = []
            for path in paths:
                t = self._reading.get(path)
                if t is None or not t.is_alive():
                    if not told:
                        log.warning("remote: Beoremote One connected")
                        told = True
                    t = threading.Thread(target=self._read, args=(path,), daemon=True,
                                         name="remote-" + os.path.basename(path))
                    self._reading[path] = t
                    t.start()
            if not paths:
                told = False
            self._stop.wait(LOOK_S)

    def _read(self, path: str) -> None:
        import fcntl
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError as e:
            log.warning("remote: %s cannot be read (%s)", path, e)
            return
        try:
            try:
                fcntl.ioctl(fd, EVIOCGRAB, 1)
            except OSError as e:
                log.warning("remote: %s could not be held (%s); its keys reach the system too",
                            path, e)
            while not self._stop.is_set():
                try:
                    data = os.read(fd, EVENT.size * 64)
                except OSError:
                    break           # the remote went to sleep or out of reach
                if not data:
                    break
                for code, value in key_events(data):
                    self.remote.key(code, value)
        finally:
            os.close(fd)
