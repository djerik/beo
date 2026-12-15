"""The product's side of a Beoremote One, and pairing one.

A Beoremote One that has paired with a product looks for a service of the
product's own before it uses it. Without that service it gives up on the
product: its keys are never sent and it never connects again. With it, it
reads what the product is and which sources it has, and from then on its
buttons arrive as a keyboard's (``remote.py``).

The remote reads the service by handle, so the service sits at the handles a
product of B&O's own gives it, characteristic for characteristic. Only a few
of them say anything here; the others are there to keep the handles in
place, and are empty, as a product without a screen, a stand or speaker
groups leaves them.

Pairing goes through ``bluetoothctl``, as by hand: the remote is found while
it is open for pairing, BlueZ is told the connection parameters it can live
with, and the remote is paired, trusted and connected.
"""

import logging
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
from typing import Callable, Dict, List, Optional

log = logging.getLogger("beo-adapter.remote")

REMOTE_NAME = "BEORC"


def _uuid(n: int) -> str:
    return "%08x-0000-1000-1000-00805f9b34fb" % n


SERVICE_UUID = _uuid(0)
SERVICE_HANDLE = 0xffa5

# The characteristics the remote reads, by the number in their UUID.
VERSION, FEATURES, FEATURES_CHANGED = 0x01, 0x02, 0x03
TV_SOURCES, MUSIC_SOURCES, ACTIVE_SOURCE = 0x18, 0x19, 0x1a
SOURCE_CONTENT, SCENES, ACTIVE_SOURCE_CONTENT = 0x24, 0x2d, 0x2e

# Every characteristic of the service in handle order: the handle of its
# declaration (BlueZ places the value right after it), the number in its
# UUID and its properties. The two that notify get a configuration
# descriptor after their value, which BlueZ adds by itself.
LAYOUT = [
    (0xffa6, 0x30, ("read", "write", "notify")),
    (0xffa9, 0x1d, ("read",)),
    (0xffab, 0x1e, ("read", "write")),
    (0xffad, 0x1f, ("read", "write")),
    (0xffaf, 0x20, ("read",)),
    (0xffb1, 0x21, ("read", "write")),
    (0xffb3, 0x22, ("read", "write")),
    (0xffb5, 0x23, ("read", "write")),
    (0xffb7, SOURCE_CONTENT, ("read",)),
    (0xffb9, 0x25, ("read",)),
    (0xffbb, 0x26, ("read",)),
    (0xffbd, 0x27, ("read",)),
    (0xffbf, 0x28, ("read",)),
    (0xffc1, 0x29, ("read",)),
    (0xffc3, 0x2a, ("read",)),
    (0xffc5, 0x2b, ("read",)),
    (0xffc7, 0x2c, ("read",)),
    (0xffc9, SCENES, ("read",)),
    (0xffcb, ACTIVE_SOURCE_CONTENT, ("read", "write")),
    (0xffcd, VERSION, ("read",)),
    (0xffcf, FEATURES, ("read",)),
    (0xffd1, FEATURES_CHANGED, ("read", "indicate")),
    (0xffd4, 0x04, ("write",)),
    (0xffd6, 0x05, ("write",)),
    (0xffd8, 0x06, ("read", "write")),
    (0xffda, 0x07, ("read",)),
    (0xffdc, 0x08, ("read", "write")),
    (0xffde, 0x0d, ("read",)),
    (0xffe0, 0x0e, ("read", "write")),
    (0xffe2, 0x0f, ("read",)),
    (0xffe4, 0x10, ("read", "write")),
    (0xffe6, 0x11, ("read",)),
    (0xffe8, 0x12, ("read", "write")),
    (0xffea, 0x13, ("read",)),
    (0xffec, 0x14, ("read", "write")),
    (0xffee, 0x15, ("read", "write")),
    (0xfff0, 0x16, ("read",)),
    (0xfff2, 0x17, ("read", "write")),
    (0xfff4, TV_SOURCES, ("read",)),
    (0xfff6, MUSIC_SOURCES, ("read",)),
    (0xfff8, ACTIVE_SOURCE, ("read", "write")),
    (0xfffa, 0x1b, ("read",)),
    (0xfffc, 0x1c, ("read", "write")),
    (0xfffe, 0x2f, ("read",)),
]

# What a speaker of B&O's own says it is: music, no picture, no stand.
SPEAKER_FEATURES = bytes([0x10, 0xc0, 0x80, 0x80, 0x00, 0x02]) + bytes(10)
SERVICE_VERSION = b"2.0"
# The number a music product puts after each of its sources.
MUSIC_SOURCE_KIND = 7
# The active source, read and written, is a music source's place in the list
# counted from here; NO_SOURCE when none of them plays.
FIRST_MUSIC_SOURCE = 0x14
NO_SOURCE = 0xff


def text_list(items: List[str]) -> bytes:
    """A list the remote shows, one entry per line."""
    return "\n".join(i.replace("\n", " ") for i in items).encode()


def music_sources(names: List[str]) -> bytes:
    return text_list(["%s,%d" % (n.replace(",", " "), MUSIC_SOURCE_KIND) for n in names])


class ProductValues:
    """What each characteristic holds, from what the product has now.

    ``sources`` gives the product's sources as the page lists them: id, name
    and whether it plays. ``choose`` is given the id of the one picked on the
    remote."""

    def __init__(self, sources: Callable[[], List[Dict]],
                 choose: Callable[[str], object] = lambda source_id: None,
                 stations: Callable[[], List[str]] = lambda: []):
        self.sources = sources
        self.choose = choose
        self.stations = stations
        self.written: Dict[int, bytes] = {}

    def read(self, number: int) -> bytes:
        if number == ACTIVE_SOURCE:
            playing = [i for i, s in enumerate(self.sources()) if s.get("active")]
            return bytes([FIRST_MUSIC_SOURCE + playing[0] if playing else NO_SOURCE])
        if number in self.written:
            return self.written[number]
        if number == VERSION:
            return SERVICE_VERSION
        if number == FEATURES:
            return SPEAKER_FEATURES
        if number == FEATURES_CHANGED:
            return bytes(16)
        if number == MUSIC_SOURCES:
            return music_sources([s["name"] for s in self.sources()])
        if number == SOURCE_CONTENT:
            return text_list(self.stations())
        if number == ACTIVE_SOURCE_CONTENT:
            return b"\x00"
        return b""

    def write(self, number: int, value: bytes) -> None:
        log.info("remote: wrote %s to characteristic %#04x", value.hex() or "nothing", number)
        if number == ACTIVE_SOURCE:
            # The source picked in the remote's list; the product plays it,
            # and the remote reads back which one plays.
            sources = self.sources()
            place = value[0] - FIRST_MUSIC_SOURCE if value else -1
            if 0 <= place < len(sources):
                log.warning("remote: %s chosen", sources[place]["name"])
                self.choose(sources[place]["id"])
            return
        self.written[number] = value


class ProductService:
    """The service, served by BlueZ over D-Bus, from a thread of its own.

    BlueZ forgets the service when it restarts, as pairing makes it do, so
    it is registered again each time BlueZ comes back."""

    PATH = "/beo/remote"

    def __init__(self, values: ProductValues, alias: Callable[[], str]):
        self.values = values
        self.alias = alias
        self._registered = threading.Event()

    def start(self) -> "ProductService":
        threading.Thread(target=self._run, daemon=True, name="remote-service").start()
        return self

    def _run(self) -> None:
        try:
            import dbus
            import dbus.mainloop.glib
            import dbus.service
            from gi.repository import GLib
        except ImportError as e:
            log.warning("remote: no D-Bus for Python (%s); a Beoremote One will not "
                        "take this product", e)
            return
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        bus = dbus.SystemBus()
        app = _application(dbus, bus, self.PATH, self.values)

        def register():
            self._registered.clear()
            try:
                adapter = bus.get_object("org.bluez", "/org/bluez/hci0")
                props = dbus.Interface(adapter, "org.freedesktop.DBus.Properties")
                name = self.alias()
                if name:
                    props.Set("org.bluez.Adapter1", "Alias", dbus.String(name))
                dbus.Interface(adapter, "org.bluez.GattManager1").RegisterApplication(
                    app.path, {}, reply_handler=self._ok, error_handler=self._failed)
            except dbus.exceptions.DBusException as e:
                log.warning("remote: the service could not be offered: %s", e)
            return False

        def owner_changed(name, old, new):
            if name == "org.bluez" and new:
                GLib.timeout_add(1000, register)

        bus.add_signal_receiver(owner_changed, signal_name="NameOwnerChanged",
                                dbus_interface="org.freedesktop.DBus", arg0="org.bluez")
        register()
        GLib.MainLoop().run()

    def _ok(self) -> None:
        self._registered.set()
        log.info("remote: the service for a Beoremote One is offered")

    def _failed(self, e) -> None:
        log.warning("remote: BlueZ did not take the service: %s", e)


def _application(dbus, bus, path: str, values: ProductValues):
    """The D-Bus objects BlueZ reads the service from."""
    om, props_if = "org.freedesktop.DBus.ObjectManager", "org.freedesktop.DBus.Properties"
    service_if, chrc_if = "org.bluez.GattService1", "org.bluez.GattCharacteristic1"

    class Properties(dbus.service.Object):
        def props(self):
            raise NotImplementedError

        @dbus.service.method(props_if, in_signature="ss", out_signature="v")
        def Get(self, iface, name):
            return self.props()[iface][name]

        @dbus.service.method(props_if, in_signature="s", out_signature="a{sv}")
        def GetAll(self, iface):
            return self.props()[iface]

        @dbus.service.method(props_if, in_signature="ssv")
        def Set(self, iface, name, value):
            pass

    class Characteristic(Properties):
        def __init__(self, index, handle, number, flags):
            self.path = "%s/service0/char%d" % (path, index)
            self.handle, self.number, self.flags = handle, number, flags
            dbus.service.Object.__init__(self, bus, self.path)

        def props(self):
            return {chrc_if: {"Service": dbus.ObjectPath(path + "/service0"),
                              "UUID": _uuid(self.number),
                              "Flags": dbus.Array(self.flags, signature="s"),
                              "Handle": dbus.UInt16(self.handle)}}

        @dbus.service.method(chrc_if, in_signature="a{sv}", out_signature="ay")
        def ReadValue(self, options):
            offset = int(options.get("offset", 0))
            return dbus.Array(values.read(self.number)[offset:], signature="y")

        @dbus.service.method(chrc_if, in_signature="aya{sv}")
        def WriteValue(self, value, options):
            values.write(self.number, bytes(value))

        @dbus.service.method(chrc_if)
        def StartNotify(self):
            pass

        @dbus.service.method(chrc_if)
        def StopNotify(self):
            pass

    class Service(Properties):
        def __init__(self):
            self.path = path + "/service0"
            dbus.service.Object.__init__(self, bus, self.path)
            self.chrcs = [Characteristic(i, *row) for i, row in enumerate(LAYOUT)]

        def props(self):
            return {service_if: {"UUID": SERVICE_UUID, "Primary": True,
                                 "Handle": dbus.UInt16(SERVICE_HANDLE)}}

    class Application(dbus.service.Object):
        def __init__(self):
            self.path = path
            dbus.service.Object.__init__(self, bus, path)
            self.service = Service()

        @dbus.service.method(om, out_signature="a{oa{sa{sv}}}")
        def GetManagedObjects(self):
            out = {self.service.path: self.service.props()}
            for c in self.service.chrcs:
                out[c.path] = c.props()
            return out

    return Application()


# --------------------------------------------------------------- pairing
MAC = re.compile(r"([0-9A-F]{2}(?::[0-9A-F]{2}){5})", re.I)
# bluetoothctl colours its event tags even into a pipe, with the markers
# readline puts around a colour.
ANSI = re.compile(r"\x01|\x02|\x1b\[[0-9;]*m")


def parse_paired(text: str) -> List[str]:
    """The addresses of the remotes in ``bluetoothctl devices``."""
    return [m.group(1).upper() for line in text.splitlines()
            if line.startswith("Device") and REMOTE_NAME in line
            for m in [MAC.search(line)] if m]


def parse_info(address: str, text: str) -> Dict:
    """One remote as the app knows it, from ``bluetoothctl info``."""
    battery = re.search(r"Battery Percentage: 0x[0-9a-f]+ \((\d+)\)", text)
    return {"address": address, "name": "Beoremote One",
            "connected": "Connected: yes" in text,
            "batteryLevel": int(battery.group(1)) if battery else 0}


def seen_advertising(line: str, remotes=()) -> Optional[str]:
    """The address in a line of ``bluetoothctl scan`` that shows a remote
    advertising now, or None. A device BlueZ knew already appears only with
    its signal strength, so ``remotes`` are the addresses known as remotes."""
    line = ANSI.sub("", line)
    m = MAC.search(line)
    if not m or not ("[NEW]" in line or "[CHG]" in line):
        return None
    address = m.group(1).upper()
    if REMOTE_NAME in line or (address in remotes and "RSSI" in line):
        return address
    return None


class Pairing:
    """Pairs and forgets remotes. One pairing at a time; its progress is
    in ``state``: idle, searching, pairing, paired or failed."""

    SEARCH_S = 120

    def __init__(self, run: Callable = subprocess.run, popen: Callable = subprocess.Popen):
        self.run = run
        self.popen = popen
        self.state = "idle"
        self.address: Optional[str] = None
        self._lock = threading.Lock()

    def _ctl(self, args: List[str], timeout: float = 30) -> str:
        try:
            done = self.run(args, capture_output=True, text=True, timeout=timeout)
            return done.stdout or ""
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("remote: %s failed: %s", " ".join(args[:2]), e)
            return ""

    def remotes(self) -> List[Dict]:
        text = self._ctl(["bluetoothctl", "paired-devices"])
        return [parse_info(a, self._ctl(["bluetoothctl", "info", a])) for a in parse_paired(text)]

    def forget(self, address: str) -> bool:
        address = address.upper()
        if address not in parse_paired(self._ctl(["bluetoothctl", "paired-devices"])):
            return False
        self._ctl(["bluetoothctl", "remove", address])
        log.warning("remote: %s forgotten", address)
        return True

    def start(self, done: Optional[Callable[[str], None]] = None) -> bool:
        """Begin looking for a remote open for pairing; False when a pairing
        is already under way. ``done`` hears how it ended."""
        with self._lock:
            if self.state in ("searching", "pairing"):
                return False
            self.state, self.address = "searching", None

        def pair():
            self._pair()
            if done:
                done(self.state)

        threading.Thread(target=pair, daemon=True, name="remote-pairing").start()
        return True

    def _pair(self) -> None:
        # The remote takes a connection only now and then; each failed
        # attempt is followed at once by the next, on the remote's next
        # advertisement, until the time is up.
        deadline = time.monotonic() + self.SEARCH_S
        while True:
            left = deadline - time.monotonic()
            address = self._search(left) if left > 0 else None
            if address is None:
                log.warning("remote: no Beoremote One open for pairing was seen")
                self.state = "failed"
                return
            self.state, self.address = "pairing", address
            said = self._ask_to_pair(address)
            if "Paired: yes" in self._ctl(["bluetoothctl", "info", address]):
                self._ctl(["bluetoothctl", "trust", address])
                self._ctl(["bluetoothctl", "--timeout", "10", "connect", address], timeout=20)
                self.state = "paired"
                log.warning("remote: %s paired", address)
                return
            why = [line for line in said.splitlines() if "pair" in line.lower()]
            log.info("remote: %s did not pair (%s); looking on", address,
                     why[-1].strip() if why else "no answer")
            self.state = "searching"
            time.sleep(0.2)

    def _ask_to_pair(self, address: str, seconds: int = 15) -> str:
        """One attempt, ended by its answer: bluetoothctl stays until its
        timeout even after it has failed, and the remote's next chance would
        be gone by then."""
        try:
            line_buffered = ["stdbuf", "-oL"] if shutil.which("stdbuf") else []
            command = ["bluetoothctl", "--timeout", str(seconds), "pair", address]
            pair = self.popen(line_buffered + command,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError as e:
            log.warning("remote: could not pair: %s", e)
            return ""
        said = []
        try:
            for line in pair.stdout:
                line = ANSI.sub("", line)
                said.append(line)
                if "Failed to pair" in line or "Pairing successful" in line:
                    break
        finally:
            pair.terminate()
        return "".join(said)

    def _search(self, seconds: float) -> Optional[str]:
        """The next remote seen advertising that is not paired already: a
        paired one advertises to come back, and is forgotten only when asked."""
        remotes = set(parse_paired(self._ctl(["bluetoothctl", "devices"])))
        paired = set(parse_paired(self._ctl(["bluetoothctl", "paired-devices"])))
        try:
            # Line by line: into a pipe, bluetoothctl holds its output back
            # until it ends.
            line_buffered = ["stdbuf", "-oL"] if shutil.which("stdbuf") else []
            command = ["bluetoothctl", "--timeout", str(int(seconds) + 1), "scan", "on"]
            scan = self.popen(line_buffered + command,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError as e:
            log.warning("remote: could not look for a remote: %s", e)
            return None
        try:
            for line in scan.stdout:
                address = seen_advertising(line, remotes)
                if address and address not in paired:
                    return address
        finally:
            scan.terminate()
        return None


# ------------------------------------------------------------ the app's API
def app_remote(item: Dict) -> Dict:
    """A paired remote in the app's own shape: it names a remote by the
    name the remote gives itself, followed by its serial number."""
    return {"address": item["address"], "name": REMOTE_NAME, "serialNumber": "",
            "appVersion": "", "dbVersion": "", "batteryLevel": item["batteryLevel"],
            "connected": item["connected"],
            "lastSeen": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "updated": []}


class AppApi:
    """The three requests the app makes about remotes: the list, pairing
    (it makes the product visible and waits to be told the list changed)
    and forgetting one."""

    def __init__(self, pairing: Pairing, changed: Callable[[], None]):
        self.pairing = pairing
        self.changed = changed

    def remotes(self, request, path: str) -> None:
        if request.command == "GET":
            return request._send({"items": [app_remote(r) for r in self.pairing.remotes()]})
        if request.command == "DELETE":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(request.path).query)
            address = (query.get("deviceAddress") or [""])[0]
            if not self.pairing.forget(address):
                return request._send({}, 404)
            self.changed()
            return request._send({}, 200)
        return request._send({}, 405)

    def visibility(self, request, path: str) -> None:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(request.path).query)
        if (query.get("on") or ["true"])[0].lower() == "true":
            self.pairing.start(done=self._done)
        return request._send({}, 200)

    def _done(self, state: str) -> None:
        if state == "paired":
            self.changed()
