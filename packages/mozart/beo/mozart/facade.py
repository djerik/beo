#!/usr/bin/env python3
"""
What the Bang & Olufsen app talks to: a Mozart product over REST, WebSocket
and mDNS.

What the product is comes from the ProductProfile the application passes to
run(): a plain speaker by default, or for instance a Beolab 8 with a Classics
Adapter attached, for which the app runs its adapter check to completion and
exposes CD 1-6 as sources. What the app requires of each answer is in
docs/app-protocol.md; comments below point at it by section.

Every request is logged so unhandled endpoints show up as UNHANDLED.

Only run this on your own LAN against your own app.
Requires: zeroconf
"""
import argparse
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
from http.server import ThreadingHTTPServer

from zeroconf import Zeroconf, ServiceInfo

from beo.product.identity import SERIAL_FILE, load_serial
from beo.product.playback import Volume

from .profile import ProductProfile

from .ws import NotificationServer

LOG_PATH = os.environ.get("BEO_LOG", os.path.join(os.path.expanduser("~"), "beo-mozart.log"))
log = logging.getLogger("beo.mozart.facade")
CRLF = b'\r\n'

# ---- Bonjour ----------------------------------------------------------------
# The app browses four fixed service types; this is the Mozart one, and
# _mozart._tcp. is not among them (docs/app-protocol.md §1).
SERVICE_TYPE = "_bangolufsen._tcp.local."

# The app's liveness ping; it marks the product offline without an answer
# here (docs/app-protocol.md §1).
PING_PORT = 8080
# The port the REST API is served on, and the page with it.
HTTP_PORT = 80

# State changes to the app (docs/app-protocol.md §8).
WS_PORT = 9339

notifier = NotificationServer(WS_PORT)

# ---- Emulated identity ------------------------------------------------------
# The type number decides which product the app renders; the item number gates
# the Classics Adapter check. Why a Beolab 8 carrying the adapter's item
# number: docs/app-protocol.md §2.
#
# What this product is, in one object. The default is a plain speaker; an
# application replaces it wholesale by passing profile= to run(). Everything
# derived from it is set in _apply_profile below, so a replacement takes effect
# everywhere at once.
PROFILE: ProductProfile = ProductProfile()

TYPE_NUMBER = PROFILE.type_number
ITEM_NUMBER = PROFILE.item_number

# The serial is the third field of the jid, and the jid is the app's primary key
# for this product. It is derived once from the machine and persisted, never
# randomised: see beo.product.identity for why, and for the band it sits in.
SERIAL = load_serial()
# Must be a value the peers recognise, and must agree with /BeoDevice. Making
# it internally consistent instead killed the connection.
PRODUCT_TYPE = PROFILE.product_type
PROXY_ML_TYPE = PROFILE.proxy_masterlink_type
FRIENDLY = PROFILE.friendly
# Must parse as a .NET System.Version, or the app crashes outright
# (docs/app-protocol.md §1).
FIRMWARE = PROFILE.firmware

# What the other products are told the product is, where that differs from
# what the app sees: type number, item number and product type. Empty means
# the app's. A product the app knows by one jid and the others by another
# cannot be shown by the app as one group. NL_JID_TOO says whether the jid
# changes with them, or only the fields that describe the product do.
NL_TYPE_NUMBER = ""
NL_ITEM_NUMBER = ""
NL_PRODUCT_TYPE = ""
NL_JID_TOO = True


def set_networklink_identity(type_number: str = "", item_number: str = "",
                             product_type: str = "", jid_too: bool = True) -> None:
    """What the other products are told the product is; empty keeps the app's."""
    global NL_TYPE_NUMBER, NL_ITEM_NUMBER, NL_PRODUCT_TYPE, NL_JID_TOO
    NL_TYPE_NUMBER, NL_ITEM_NUMBER = type_number, item_number
    NL_PRODUCT_TYPE, NL_JID_TOO = product_type, jid_too


def nl_type_number() -> str:
    return NL_TYPE_NUMBER or TYPE_NUMBER


def nl_item_number() -> str:
    return NL_ITEM_NUMBER or ITEM_NUMBER


def nl_product_type() -> str:
    return NL_PRODUCT_TYPE or PRODUCT_TYPE


def nl_jid() -> str:
    """The jid the other products know the product by."""
    if NL_JID_TOO:
        type_number, item_number = nl_type_number(), nl_item_number()
    else:
        type_number, item_number = TYPE_NUMBER, ITEM_NUMBER
    return f"{type_number}.{item_number}.{SERIAL}@products.bang-olufsen.com"
def _real_mac():
    """The machine's own MAC.

    An invented address meant we presented one hardware id over mDNS and a
    different one on the BeoLink side: two devices, seen from outside.
    """
    n = uuid.getnode()
    return ":".join(f"{(n >> b) & 0xFF:02X}" for b in range(40, -8, -8))


MAC = _real_mac()
# Set from the product name and the serial. It must be the SAME name the
# BeoLink side announces, or we appear on the network as two hosts.
HOSTNAME = PROFILE.host_prefix + "-" + SERIAL + ".local."

# Still read in a few places that are about playing a disc rather than about
# describing the product. Those belong with the backend and move next.
CD_COUNT = getattr(PROFILE, "DISC_COUNT", 0)
CLASSICS_PREFIX = getattr(PROFILE, "PREFIX", "")

# Which disc and track is playing. A REST snapshot that never changes is
# indistinguishable from a product that ignores you, so activation updates this
# and announces it over the WebSocket.
#
# "source" is the slot of the plain source the machine is on, or None while it
# is on its discs.
_active = {"cd": 1, "track": 1, "progress": 0, "state": "idle", "source": None}

TRACK_SECONDS = 240

# Who else is on the network: asked of the application, never configured and
# never cached (docs/app-protocol.md §9).
def _no_peers():
    return []


_peers_provider = _no_peers


def set_peers_provider(fn):
    """Give the facade a way to ask who is out there. fn() -> [dict].

    Each dict carries jid, friendlyName, ipAddress, productType and
    audioTransport. An empty list is a valid answer and means nobody has been
    heard from yet.
    """
    global _peers_provider
    _peers_provider = fn or _no_peers


def peers():
    """Everyone currently known, asked fresh every time.

    Never cached here: a product that was switched off a minute ago must stop
    being offered, and a product switched on must appear without a restart.
    """
    try:
        return list(_peers_provider() or [])
    except Exception:                                   # noqa: BLE001
        log.exception("the peer directory failed; reporting nobody")
        return []


# The other products in the configuration the network shares, as the
# application reads it: fn() -> [dict], each in /BeoZone/System/Products form.
def _no_system_products():
    return []


_system_products_provider = _no_system_products


def set_system_products_provider(fn):
    """Give the facade the network's configuration to answer for. A product
    answers for every product in it, and one that lists only itself is
    reported as missing the others."""
    global _system_products_provider
    _system_products_provider = fn or _no_system_products


def system_products():
    """Ourselves first, as we are, then every other product in the
    configuration, online if it has been heard from."""
    own_jid = nl_jid()
    own = {
        "jid": own_jid,
        "friendlyName": FRIENDLY,
        "online": True,
        "source": beozone_sources(),
        "integrate": False,
        "borrowSource": False,
        "irReroute": "none",
    }
    try:
        others = list(_system_products_provider() or [])
    except Exception:                                   # noqa: BLE001
        log.exception("the configuration failed; answering for ourselves only")
        others = []
    heard = {p.get("jid") for p in peers()}
    return [own] + [dict(p, online=p.get("jid") in heard)
                    for p in others if p.get("jid") != own_jid]


def peer_by_jid(jid):
    for p in peers():
        if p.get("jid") == jid:
            return p
    return {}


def _following():
    """The jid of the product this one listens to, or None."""
    return getattr(_beolink_in, "listening_to", None)


def _following_state():
    """started, paused or stopped, as the followed product's progress says."""
    said = getattr(_beolink_in, "source_state", "")
    return {"pause": "paused", "stop": "stopped"}.get(said, "started")


def shown_state():
    """The playback state the app is shown: the followed product's while
    this one listens, the machine's otherwise."""
    return _following_state() if _following() else _active.get("state", "idle")


def following_changed():
    """This product has begun or ended listening to another, or what that
    one plays has changed: the app hears the source, state and track again.
    The app takes a Mozart product to be a follower only while its source
    is of the type beolink, and drops the leader on any other source."""
    shown = current_source()
    notifier.send("WebSocketEventSourceChange", shown)
    notifier.send("WebSocketEventPlaybackSource", shown)
    announce_track()


def audio_leader():
    """The product the group's sound comes from: the one this product
    listens to, or this product as soon as anyone listens to it; NO_CONTENT
    with neither. The app finds a listener's group by asking the listener
    for its leader, so a listener that answers nothing is in no group, however
    well the sound arrives."""
    heard = _following()
    if heard:
        peer = peer_by_jid(heard)
        return {"jid": heard, "friendlyName": peer.get("friendlyName", ""),
                "audioTransport": peer.get("audioTransport") or OUR_TRANSPORT}
    if _beolink_listeners:
        return {"jid": nl_jid(), "friendlyName": FRIENDLY,
                "audioTransport": OUR_TRANSPORT}
    return NO_CONTENT

# ---- the way out to the real BeoSound 9000 -------------------------------
# What the app asks for goes out on Master Link as a virtual Beo4 key press,
# through the MasterLink backend. The telegram forms live in beo.masterlink.
_ml = None                      # an MlBackend, or None without a machine


class MlBackend:
    """What the facade needs from the MasterLink side. An application
    implements it on top of beo.masterlink and passes it to run()."""

    # Whether a machine answers a key with what it then plays. Without one
    # the facade steps the track itself.
    answers = True

    def press(self, key):
        """key: "play" "stop" "skip" "prev" "cd" "standby" "goto" or a digit."""

    def select_disc(self, n):
        pass

    def goto_track(self, n):
        pass

    def select_source(self, slot=None):
        """Switch the machine to the source in this slot, or on no slot to
        its first, the one it is switched on to."""

    def request_audio(self):
        return False

    def volume(self, level):
        """The app set the volume to this level (0..maximum)."""

    def volume_is(self, level):
        """The machine stands at this level now; nothing is to be sent."""

    def show_on_display(self, lines):
        """Lines for the machine's display while it plays its discs; none
        and it shows its own."""

    def display_style(self, first_line_only, scroll_step_s):
        """Only the first line on the display, the disc and track or the
        station; and a wider line moved a character every step, or with no
        step left standing cut to the display."""

    def link_rooms(self):
        """The link rooms found on the bus, and whether a search runs; with
        no bus there is nothing to search."""
        return {"bus": False, "searching": False, "rooms": []}

    def find_link_rooms(self):
        """Ask the bus who is there, beside the request."""
        return False

    def switch_on_link_room(self, address, source):
        """Switch the link room at this address on to a source."""
        raise ValueError("there is no bus to send it on")


def set_ml_backend(backend):
    global _ml
    _ml = backend
    _apply_display()


# What the machine's display is sent, chosen on the product's page: "full",
# where it plays then the artist and title, or "place", where it plays alone;
# and how a line wider than the display moves, by seconds a character.
DISPLAY_FILE = os.environ.get("BEO_DISPLAY_FILE", "/etc/beo/display")
DISPLAY_TEXTS = ("full", "place")
DISPLAY_SCROLLS = {"off": None, "slow": 0.4, "normal": 0.2, "fast": 0.1}
DISPLAY_DEFAULT = {"text": "full", "scroll": "normal"}


def display():
    """The display's choices, and whether there is a display to send to."""
    chosen = dict(DISPLAY_DEFAULT)
    try:
        with open(DISPLAY_FILE, encoding="utf-8") as f:
            kept = json.load(f)
        if kept.get("text") in DISPLAY_TEXTS:
            chosen["text"] = kept["text"]
        if kept.get("scroll") in DISPLAY_SCROLLS:
            chosen["scroll"] = kept["scroll"]
    except (OSError, ValueError, AttributeError):
        pass
    return dict(chosen, available=_ml is not None)


def set_display(text=None, scroll=None):
    """Change what the display is sent, now, and keep the choice."""
    if text is not None and text not in DISPLAY_TEXTS:
        raise ValueError("text")
    if scroll is not None and scroll not in DISPLAY_SCROLLS:
        raise ValueError("scroll")
    chosen = display()
    chosen = {"text": text or chosen["text"], "scroll": scroll or chosen["scroll"]}
    try:
        with open(DISPLAY_FILE, "w", encoding="utf-8") as f:
            json.dump(chosen, f)
    except OSError as e:
        log.warning("     -> the display's choice is not kept across a restart (%s)", e)
    _apply_display(chosen)
    log.info("     -> display: %s, scrolling %s", chosen["text"], chosen["scroll"])
    return dict(chosen, available=_ml is not None)


def _apply_display(chosen=None):
    if _ml is None:
        return
    chosen = chosen or display()
    try:
        _ml.display_style(chosen["text"] == "place", DISPLAY_SCROLLS[chosen["scroll"]])
    except Exception:       # noqa: BLE001
        log.exception("the display's choice could not be applied")


def ml_send(*keys, gap=0.35):
    """Send one or more Beo4 keys to the 9000. Silent no-op without a machine."""
    if _ml is None:
        return
    for key in keys:
        try:
            _ml.press(key if isinstance(key, str) else int(key))
            log.info("     -> ML: Beo4 %s", key)
        except Exception as e:
            log.warning("     -> ML: could not send %s (%s)", key, e)
            return


# The source the machine last played, kept across a restart: the slot of a
# source the app is shown as a menu item, or empty for the discs.
LAST_SOURCE_FILE = os.environ.get("BEO_LAST_SOURCE_FILE", "/etc/beo/last-source")
_last_source = None


def last_source():
    """The slot the machine last played, "" for the discs, None when unknown."""
    global _last_source
    if _last_source is None:
        try:
            with open(LAST_SOURCE_FILE, encoding="utf-8") as f:
                _last_source = f.read().strip()
        except OSError:
            return None
    return _last_source


def _remember_source():
    """Keep the source that plays now, when it is another than the last."""
    global _last_source
    slot = _active["source"] or ""
    if slot == _last_source:
        return
    _last_source = slot
    try:
        with open(LAST_SOURCE_FILE, "w", encoding="utf-8") as f:
            f.write(slot + "\n")
    except OSError as e:
        log.info("     -> the last source is not kept across a restart (%s)", e)


def wake_last():
    """Switch the machine on with the source it last played, as a product of
    B&O's own does. A source switched off since, or none known, gives the
    discs where the app is shown them, and else the first source there is."""
    # The discs are kept as "", and as CD where the app is shown CD instead.
    slot = last_source() or "CD"
    plain = plain_source(slot)
    if plain is None and not CD_COUNT and PROFILE.plain_sources:
        plain = PROFILE.plain_sources[0]
    if plain is None:
        ml_select_discs()
        _active["source"] = None
        return
    log.info("     -> switching on with %s", plain.name)
    if _ml is not None:
        threading.Thread(target=_ml.select_source, args=(plain.slot,), daemon=True).start()
    apply_ml_source(plain.slot, from_machine=False)


def ml_select_discs():
    """Bring the machine to its first source, its discs. Silent no-op
    without a machine."""
    if _ml is None:
        return
    try:
        _ml.select_source()
        log.info("     -> ML: to its first source")
    except Exception as e:
        log.warning("     -> ML: could not bring the machine to its first source (%s)", e)


def ml_select_source(slot):
    """Bring the machine to this source, unless it plays it already: asked
    again, a machine starts the source over. True when the machine was
    brought to it here, so that whoever asked knows the machine is theirs to
    switch off. Silent no-op without a machine."""
    if _ml is None:
        return False
    # The discs are kept as no source at all, and are the CD slot.
    if (_active["source"] or "CD") == slot and _active["state"] == "started":
        log.info("     -> ML: already playing %s", slot)
        return False
    try:
        _ml.select_source(slot)
        log.info("     -> ML: brought to %s", slot)
        return True
    except Exception as e:
        log.warning("     -> ML: could not bring the machine to %s (%s)", slot, e)
        return False


def plain_source(slot):
    """The product's plain source in a slot, or None: for the discs too."""
    for source in PROFILE.plain_sources:
        if source.slot == slot:
            return source
    return None


def ml_select_disc(n):
    """Change to disc n. A bare digit does it while the 9000 listens on CD; the
    standby, CD, digit route is the fallback. Both live in masterlink.MusicSystem."""
    log.info("     -> ML: changing to disc %d", n)
    if _ml is not None:
        _ml.select_disc(int(n))


# Whoever the app has told us to expand to. The app reads the result out of
# our own listener list, so it has to be remembered (docs/app-protocol.md §9).
_beolink_listeners: list[str] = []

# Starts in standby: the bus does not say whether a silent 9000 is on, and a
# product shown as "on" gets a standby press from the app's power button. The
# first status telegram with a playing/stopped state flips it
# (docs/app-protocol.md §5).
_power = {"value": "standby"}

# The volume a machine starts at when it is switched on is stored in the
# machine, and the machine does not say what it is. So the app's "default
# volume" is where the owner states it, and it is kept across restarts.
VOLUME_FILE = os.environ.get("BEO_VOLUME_FILE", "/etc/beo/volume-default")


def _stored_default(fallback=30):
    try:
        with open(VOLUME_FILE, encoding="utf-8") as f:
            return int(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return fallback


# level/maximum/default/muted, and no "range": followers are scaled against
# maximum.
_volume = {"level": 30, "maximum": 100, "default": _stored_default(), "muted": False}


def volume_state():
    return {"level": {"level": _volume["level"]}, "maximum": {"level": _volume["maximum"]},
            "default": {"level": _volume["default"]}, "muted": {"muted": _volume["muted"]}}


# Whoever turns the level into sound on an output of the product's own. A
# machine is told through its backend instead, in the steps it takes.
_volume_listener = None


def set_volume_listener(listener):
    """listener(level, muted) is told where the volume stands, now and at
    every change."""
    global _volume_listener
    _volume_listener = listener
    listener(_volume["level"], _volume["muted"])


def _volume_changed():
    notifier.send("WebSocketEventVolume", volume_state())
    if _volume_listener is not None:
        _volume_listener(_volume["level"], _volume["muted"])


def set_volume(level=None, muted=None):
    changed = False
    if level is not None and int(level) != _volume["level"]:
        _volume["level"] = max(0, min(int(level), _volume["maximum"]))
        changed = True
        if _ml is not None:
            _ml.volume(_volume["level"])
    if muted is not None and bool(muted) != _volume["muted"]:
        _volume["muted"] = bool(muted)
        changed = True
    if changed:
        _volume_changed()
    return volume_state()


def set_default_volume(level):
    """The level the machine starts at, as the owner states it in the app."""
    _volume["default"] = max(0, min(int(level), _volume["maximum"]))
    try:
        os.makedirs(os.path.dirname(VOLUME_FILE), exist_ok=True)
        with open(VOLUME_FILE, "w", encoding="utf-8") as f:
            f.write("%d\n" % _volume["default"])
    except OSError as e:
        log.warning("     -> the default volume is not kept across a restart (%s)", e)
    log.info("     -> default volume %d", _volume["default"])


# The products that play along whenever this one is switched on, by jid.
# The owner picks them on the product's page, and the choice outlives a
# restart, like the default volume.
PLAY_ON_FILE = os.environ.get("BEO_PLAY_ON_FILE", "/etc/beo/play-on")
# How long a chosen product is waited for after the switch-on: the network
# may not have named it yet when the service has just started.
PLAY_ON_WAIT_S = 20.0


def _stored_play_on():
    try:
        with open(PLAY_ON_FILE, encoding="utf-8") as f:
            return [line.strip() for line in f if line.strip()]
    except OSError:
        return []


_play_on: list[str] = _stored_play_on()


def play_on():
    """The jids of the products that play along when this one comes on."""
    return list(_play_on)


def set_play_on(jids):
    """Which products play along from now on, kept on disk."""
    wanted = []
    for jid in jids:
        jid = str(jid).strip()
        if jid and jid not in wanted:
            wanted.append(jid)
    _play_on[:] = wanted
    try:
        with open(PLAY_ON_FILE, "w", encoding="utf-8") as f:
            f.write("".join(jid + "\n" for jid in wanted))
    except OSError as e:
        log.warning("     -> the products that play along are not kept across a restart (%s)", e)
    log.info("     -> plays along when switched on: %s", ", ".join(wanted) or "nobody")
    return wanted


# Whether what the machine plays is named from its sound. The owner switches
# it on the product's page; that choice outlives a restart and goes before
# BEO_RECOGNITION, which only says what a new product starts with.
RECOGNITION_FILE = os.environ.get("BEO_RECOGNITION_FILE", "/etc/beo/recognition")


def _said_on(text):
    return str(text).strip().lower() in ("1", "on", "yes", "true")


def recognition_wanted():
    """Whether recognition is to run: the page's choice, else the configuration's."""
    try:
        with open(RECOGNITION_FILE, encoding="utf-8") as f:
            return _said_on(f.read())
    except OSError:
        return _said_on(os.environ.get("BEO_RECOGNITION", "off"))


def recognition():
    """What the page shows: whether it is wanted, whether it runs, whether it
    hears the machine now, and whether it can run here at all."""
    status = {"running": False, "listening": False, "available": False}
    if _beolink_out is not None and hasattr(_beolink_out, "recognition_status"):
        status.update(_beolink_out.recognition_status())
    return dict(status, enabled=recognition_wanted())


def set_recognition(on):
    """Switch recognition on or off now, and keep the choice."""
    on = bool(on)
    try:
        with open(RECOGNITION_FILE, "w", encoding="utf-8") as f:
            f.write("on\n" if on else "off\n")
    except OSError as e:
        log.warning("     -> recognition is not kept %s across a restart (%s)", "on" if on else "off", e)
    if _beolink_out is not None and hasattr(_beolink_out, "set_recognition"):
        _beolink_out.set_recognition(on)
    log.info("     -> recognition %s", "on" if on else "off")
    return recognition()


def _bring_in_on_switch_on():
    """The product has come on: the products chosen to play along are brought
    in the way the app's expand brings one in, each in a thread of its own.

    Not while this product listens to another: the sound is that one's then,
    and there is nothing of ours to share. A product the network has not
    named yet is asked for again until PLAY_ON_WAIT_S has passed, or the
    product has gone back to standby.
    """
    if not _play_on or _beolink_out is None:
        return
    heard = getattr(_beolink_in, "listening_to", None)
    if heard:
        log.info("     -> listening to %s, so nobody is brought in", heard)
        return

    def bring_in():
        request_ml_audio()
        waiting = list(_play_on)
        deadline = time.monotonic() + PLAY_ON_WAIT_S
        while True:
            waiting = [jid for jid in waiting if _beolink_out.add(jid) is False]
            if not waiting or time.monotonic() >= deadline or _power["value"] != "on":
                break
            time.sleep(2.0)
        for jid in waiting:
            log.warning("     -> %s should play along but cannot be reached", jid)

    threading.Thread(target=bring_in, name="play-on", daemon=True).start()


def beolink_volume():
    """The product's own level, mute and top, as another product asks for
    them: a source that shows the group's volumes reads ours from here."""
    return Volume(int(_volume["level"]), bool(_volume["muted"]), 0, int(_volume["maximum"]))


def machine_switched_on():
    """The machine has just come on, so it stands at the volume it starts at.

    This is the one moment its volume is known without it saying so; from
    here the steps sent to it are counted.
    """
    _volume["level"] = _volume["default"]
    if _ml is not None:
        _ml.volume_is(_volume["level"])
    _volume_changed()


def set_power(value):
    if _power["value"] == value:
        return
    if value == "on":
        machine_switched_on()
    _power["value"] = value
    log.info("     -> power %s", value)
    notifier.send("WebSocketEventPowerState", {"value": value})
    # Power decides whether there is a source to show (current_source), so
    # the app hears about the source right after the power state.
    source = current_source()
    notifier.send("WebSocketEventSourceChange", source)
    notifier.send("WebSocketEventPlaybackSource", source)
    # After the source, so the app has one to draw the group around.
    if value == "on":
        _bring_in_on_switch_on()


def go_standby(from_app=True):
    """Standby: stop every BeoLink listener, put the 9000 in standby, leave
    whatever we were listening to, tell the app."""
    if _beolink_out is not None:
        try:
            _beolink_out.clear()
        except Exception as e:      # noqa: BLE001
            log.warning("     -> could not clear listeners: %s", e)
    _beolink_listeners.clear()
    if from_app:
        ml_send("standby")
    if _beolink_in is not None:
        try:
            _beolink_in.leave()
        except Exception as e:      # noqa: BLE001
            log.warning("     -> could not leave the group: %s", e)
    _active["state"] = "stopped"
    _active["progress"] = 0
    notifier.send("WebSocketEventPlaybackState", {"value": "stopped"})
    set_power("standby")


def websocket_snapshot():
    """Every state the app renders from, for a client that has just connected.

    Same payloads as the change events, in the order a product sends them.
    The listeners are replayed as expand results: the app adds a follower
    per `expand` and would otherwise show the group as empty.
    """
    import uuid as _uuid
    source = current_source()
    events = [
        ("WebSocketEventPowerState", dict(_power)),
        ("WebSocketEventVolume", volume_state()),
        ("WebSocketEventSourceChange", source),
        ("WebSocketEventPlaybackSource", source),
        ("WebSocketEventPlaybackState", {"value": shown_state()}),
        ("WebSocketEventPlaybackMetadata", now_metadata()),
        ("WebSocketEventPlaybackProgress", {"id": str(_active["track"]),
                                            "progress": _active["progress"],
                                            "totalDuration": TRACK_SECONDS}),
    ]
    for jid in list(_beolink_listeners):
        events.append(("WebSocketEventBeolinkJoinResult",
                       {"jid": jid, "status": "joined", "type": "expand",
                        "error": "ok", "requestID": str(_uuid.uuid4())}))
    return events


notifier.on_connect = websocket_snapshot


def announce_track():
    """Tell the app what is playing now: state, metadata and progress."""
    notifier.send("WebSocketEventPlaybackState", {"value": shown_state()})
    notifier.send("WebSocketEventPlaybackMetadata", now_metadata())
    notifier.send("WebSocketEventPlaybackProgress",
                  {"id": str(_active["track"]), "progress": _active["progress"],
                   "totalDuration": TRACK_SECONDS})


def apply_ml_source(source, state="started", from_machine=True):
    """The machine is on the plain source in this slot.

    Said by the machine, or by the app's own choice until the machine answers.
    Only the machine's word says it is on. A slot the product has no source
    for is left alone: there is nothing to show the app for it.
    """
    if plain_source(source) is None:
        log.warning("     -> ML: on %s, which this product does not show", source)
        return
    changed = source != _active["source"] or state != _active["state"]
    _active.update(source=source, state=state, progress=0)
    _remember_source()
    global _pending_cd
    _pending_cd = None
    if changed:
        log.info("     -> %s: %s, %s", "ML" if from_machine else "app", source, state)
        shown = current_source()
        notifier.send("WebSocketEventSourceChange", shown)
        notifier.send("WebSocketEventPlaybackSource", shown)
        announce_track()
    if from_machine and state in ("started", "paused"):
        set_power("on")


def apply_ml_state(cd=None, track=None, state=None):
    """The 9000's real state, from the MasterLink side (masterlink.MusicSystem via
    ml_bridge, or the private POST /api/v1/_ml/state). Never guessed.
    state: "started" | "paused" | "stopped"
    """
    cd = int(cd if cd is not None else _active["cd"])
    track = int(track if track is not None else _active["track"])
    state = state or _active["state"]
    if not 1 <= cd <= CD_COUNT:
        raise ValueError("cd %d udenfor 1..%d" % (cd, CD_COUNT))
    changed = (cd != _active["cd"] or track != _active["track"] or state != _active["state"])
    if track != _active["track"] or cd != _active["cd"]:
        _active["progress"] = 0
    source_changed = cd != _active["cd"] or _active["source"] is not None
    changed = changed or source_changed
    _active.update(cd=cd, track=max(1, track), state=state, source=None)
    _remember_source()
    global _pending_cd
    if source_changed:
        _pending_cd = None          # the machine has answered; its disc is the disc
    if source_changed:
        notifier.send("WebSocketEventSourceChange",
                      mozart_source(active_content_uri(), "CD %d" % cd, "classicsAdapter"))
    if changed:
        log.info("     -> ML: CD %d, track %d, %s", cd, track, state)
        announce_track()
        _show_recognized()
    if state in ("started", "paused"):
        set_power("on")
    if changed:
        _listeners_follow_state()
    return {"ok": True, "cd": cd, "track": track, "state": state}


def _listeners_follow_state():
    """The products that play our sound hear whether it plays or pauses, so
    a pause stays a pause with them, whoever asked for it."""
    if _beolink_out is None:
        return
    try:
        _beolink_out.set_state("play" if _active["state"] == "started" else "pause")
    except Exception as e:                              # noqa: BLE001
        log.warning("     -> the listeners were not told the state: %s", e)


# The transport keys a listener sends through the tunnel, by their code.
# Beo4 has no pause key: on a CD player STOP is what pauses it.
LISTENER_KEYS = {0x35: "play", 0x36: "pause", 0x1E: "skip", 0x1F: "prev"}
# GO on a Beo4, and the centre button on a Beoremote One, which has no GO.
LISTENER_GO = (0x20, 0x13)
# How long the digits of a track number may be apart, after GO. A machine
# takes them at a remote's pace, and a second digit makes a two-digit track.
TRACK_DIGITS_S = 2.0

_track_entry = {"digits": "", "at": 0.0, "timer": None}
_track_entry_lock = threading.Lock()


def listener_key(code):
    """A key pressed on a product that plays our sound, handed to us as the
    machine's own keys are. It goes the way the app's command goes.

    On the discs a digit alone is a disc, and GO followed by one or two
    digits is a track on it. On any other source a digit is that source's:
    a station on the radio.
    """
    if 0 <= code <= 9 and _active["source"] is not None:
        with _track_entry_lock:
            _track_entry["digits"], _track_entry["at"] = "", 0.0
        log.info("     -> digit %d, from a listener, for %s", code, _active["source"])
        if _ml is not None:
            try:
                _ml.press(str(code))
            except Exception as e:                      # noqa: BLE001
                log.warning("     -> ML: digit %d not sent (%s)", code, e)
        return
    if code in LISTENER_GO:
        with _track_entry_lock:
            _track_entry["digits"], _track_entry["at"] = "", time.monotonic()
        log.info("     -> GO, from a listener: the digits that follow are a track")
        return
    if 0 <= code <= 9 and _track_entry_digit(code):
        return
    command = LISTENER_KEYS.get(code)
    if command is None:
        # The digit keys name a disc, as they do on the machine's own remote.
        if 1 <= code <= CD_COUNT:
            log.info("     -> CD %d, from a listener", code)
            choose_disc(code)
            return
        log.info("     -> key 0x%02x from a listener is not a transport key; nothing done", code)
        return
    log.info("     -> %s, from a listener", command)
    playback_command(command)


def _track_entry_digit(digit):
    """A digit while a track number is being entered: True when it was taken
    as one. The number goes to the machine after the second digit, or when
    no digit follows within the pause a remote's own digits allow."""
    with _track_entry_lock:
        if time.monotonic() - _track_entry["at"] > TRACK_DIGITS_S:
            return False
        _track_entry["digits"] += str(digit)
        _track_entry["at"] = time.monotonic()
        timer = _track_entry["timer"]
        if timer is not None:
            timer.cancel()
        if len(_track_entry["digits"]) >= 2:
            _track_entry["timer"] = None
            number = _track_entry["digits"]
        else:
            _track_entry["timer"] = threading.Timer(TRACK_DIGITS_S, _track_entry_done)
            _track_entry["timer"].daemon = True
            _track_entry["timer"].start()
            return True
    _go_to_track(int(number))
    return True


def _track_entry_done():
    with _track_entry_lock:
        number, _track_entry["digits"], _track_entry["timer"] = _track_entry["digits"], "", None
        _track_entry["at"] = 0.0
    if number:
        _go_to_track(int(number))


def _go_to_track(n):
    with _track_entry_lock:
        _track_entry["digits"], _track_entry["at"] = "", 0.0
    if n < 1:
        log.info("     -> track 0 from a listener: nothing done")
        return
    log.info("     -> track %d, from a listener", n)
    if _ml is None:
        _active["track"] = n
        _active["progress"] = 0
        _active["state"] = "started"
        announce_track()
        return
    try:
        _ml.goto_track(n)
    except Exception as e:                              # noqa: BLE001
        log.warning("     -> ML: could not go to track %d (%s)", n, e)


def choose_disc(wanted, uri=None):
    """Make the machine play this disc, as the app's pick of it does; ``uri``
    is the content uri the app named it by, when it did."""
    # With a machine attached the disc is whatever it reports. Claiming it
    # changed here reads as flicker when the status corrects it.
    _active["state"] = "started"
    _active["source"] = None
    _remember_source()
    if _ml is not None:
        set_pending_cd(wanted)
        log.info("     -> CD %d chosen (the machine is on CD %d)", wanted, _active["cd"])
        threading.Thread(target=ml_select_disc, args=(wanted,), daemon=True).start()
    else:
        # No machine attached: behave as before so the emulator is still
        # useful on its own.
        _active["cd"] = wanted
        _active["track"] = 1
        _active["progress"] = 0
        log.info("     -> now playing CD %d, track 1 of %d", _active["cd"],
                 TRACKS_PER_DISC)
    notifier.send("WebSocketEventSourceChange",
                  mozart_source(uri or active_content_uri(), f"CD {_active['cd']}", "classicsAdapter"))
    announce_track()
    _listeners_follow_state()


def playback_command(command):
    """play | pause | stop | skip | prev, from the app or from a listener.
    The HTTP status the app is answered with.

    Those five are all the app knows; anything else is 404, never a made-up
    state (docs/app-protocol.md §5).
    """
    cd = _active["cd"]
    n = TRACKS_PER_DISC

    if command in ("play", "pause", "stop"):
        _active["state"] = {"play": "started", "pause": "paused",
                            "stop": "stopped"}[command]
        log.info("     -> %s (CD %d, track %d)", command, cd, _active["track"])
        notifier.send("WebSocketEventPlaybackState",
                      {"value": _active["state"]})
        # Beo4 has no Pause: on a CD player STOP is what pauses it, which is
        # why both map to the same key here rather than to an invented one.
        ml_send({"play": "play", "pause": "stop", "stop": "stop"}[command])
        _listeners_follow_state()
        return 200

    if command in ("skip", "prev"):
        if _ml is not None and _ml.answers:
            # Do not guess the new track: the 9000 never says how many a
            # disc has. Send the key and let the status telegram answer
            # (docs/app-protocol.md §6).
            ml_send("skip" if command == "skip" else "prev")
            _active["progress"] = 0
            _active["state"] = "started"
            log.info("     -> %s sent to the 9000; the track number comes "
                     "back from the machine", command)
            _listeners_follow_state()
            return 200

        # No machine attached: keep the emulator usable on its own.
        step = 1 if command == "skip" else -1
        _active["track"] = (_active["track"] - 1 + step) % n + 1
        _active["progress"] = 0
        _active["state"] = "started"
        log.info("     -> %s -> CD %d, track %d/%d", command, cd,
                 _active["track"], n)
        announce_track()
        _listeners_follow_state()
        return 200

    log.warning("     -> unknown command %r (the app knows only "
                "play/pause/stop/skip/prev)", command)
    return 404

# Set when the BeoLink audio side is enabled. Without it expand and unexpand
# behave as they always did: the app gets its 200, and no sound goes anywhere.
_beolink_out = None

# Set when the product can itself listen to another. Without it join and leave
# are acknowledged and nothing follows.
_beolink_in = None


def set_beolink_in(listening):
    """Give the facade the listening side: an object with join(jid, on_result),
    leave() and listening_to, the jid it follows or None. on_result(joined) is
    called once the outcome is known."""
    global _beolink_in
    _beolink_in = listening


# Paths the application answers itself, by prefix. The app never asks for
# them, so they cannot shadow a route it relies on.
_served = {}


def serve(prefix, handler):
    """handler(request, path) answers every request at or under ``prefix``
    in full, through the BaseHTTPRequestHandler it is given; request.command
    is the verb, and a write's body is request.body. A response that never
    ends, such as a stream, holds only its own connection."""
    _served[prefix.rstrip("/")] = handler


# "wired" or "wireless", the only two values the app knows. Decided from which
# interface carries our LAN address.
OUR_TRANSPORT = "wired"

# What recognition has named, by (disc, track): title and artist, and album
# and cover once the release is known. Nothing here is guessed.
_recognized = {}

# The address the product's own copy of a cover is given under, from the
# address it was found at: "" while it is being fetched, and the address
# itself when there is no copy.
cover_address = lambda url: url

# Who is given the product's copy of a picture over http ("copy") and who the
# address it was found at ("origin"), by receiver: the app, a remote reading
# BeoZone, and the products listening. Experimental: it is there to find out
# which of them show a picture over http, and how much sooner it comes. The
# app fetches pictures over https only. Kept like recognition: the page's
# choice outlives a restart and goes before BEO_COVERS.
COVER_RECEIVERS = ("app", "remote", "listeners")
COVERS_FILE = os.environ.get("BEO_COVERS_FILE", "/etc/beo/covers")


def parse_covers(text):
    """{receiver: "origin"|"copy"} from "app:copy,listeners:origin", every
    receiver not named at origin. ValueError for anything else."""
    chosen = {r: "origin" for r in COVER_RECEIVERS}
    for part in str(text or "").replace(";", ",").split(","):
        if not part.strip():
            continue
        receiver, _, how = part.partition(":")
        receiver, how = receiver.strip().lower(), how.strip().lower()
        if receiver not in COVER_RECEIVERS or how not in ("origin", "copy"):
            raise ValueError("%r is not receiver:origin or receiver:copy" % part.strip())
        chosen[receiver] = how
    return chosen


def _covers_text(chosen):
    return ",".join("%s:%s" % (r, chosen[r]) for r in COVER_RECEIVERS)


def covers():
    """Who is given what: the page's choice, else the configuration's."""
    try:
        with open(COVERS_FILE, encoding="utf-8") as f:
            return parse_covers(f.read())
    except (OSError, ValueError):
        pass
    try:
        return parse_covers(os.environ.get("BEO_COVERS", ""))
    except ValueError as e:
        log.warning("BEO_COVERS: %s; every receiver gets the address a picture was found at", e)
        return parse_covers("")


def set_covers(chosen):
    """Change who is given what now, and keep the choice."""
    chosen = parse_covers(_covers_text(dict(parse_covers(""), **{
        r: str(v).strip().lower() for r, v in dict(chosen).items()})))
    try:
        with open(COVERS_FILE, "w", encoding="utf-8") as f:
            f.write(_covers_text(chosen) + "\n")
    except OSError as e:
        log.warning("     -> the covers setting is not kept across a restart (%s)", e)
    log.info("     -> covers: %s", _covers_text(chosen))
    notifier.send("WebSocketEventPlaybackMetadata", now_metadata())
    return chosen


def cover_for(receiver, url):
    """The address a receiver is given a picture under."""
    if not url:
        return ""
    return cover_address(url) if covers().get(receiver) == "copy" else url


def own_address(path):
    """The address another product reaches one of this product's pages at,
    "" off the network."""
    try:
        ip = get_lan_ip()
    except OSError:
        return ""
    port = "" if HTTP_PORT == 80 else ":%d" % HTTP_PORT
    return "http://%s%s%s" % (ip, port, path)


def cover_kept():
    """A cover has come: the app and the other products are told again."""
    if _active["source"] is None and recognized(_active["cd"], _active["track"]):
        notifier.send("WebSocketEventPlaybackMetadata", now_metadata())


def set_recognized(cd, track, shown):
    """A track has been named, or named better. The app and the machine's
    display hear of it at once when it is the track that plays."""
    _recognized[(int(cd), int(track))] = dict(shown)
    if (cd, track) == (_active["cd"], _active["track"]) and _active["source"] is None:
        notifier.send("WebSocketEventPlaybackMetadata", now_metadata())
        _show_recognized()


def forget_recognized(cd=None):
    """What was named for one disc, or for all, no longer holds."""
    for key in [k for k in _recognized if cd is None or k[0] == cd]:
        del _recognized[key]
    if cd is None or cd == _active["cd"]:
        notifier.send("WebSocketEventPlaybackMetadata", now_metadata())
        _show_recognized()


# Whether the machine's display shows text of ours on its discs. It keeps the
# last text it was sent, through track changes, until something else is sent.
_display_ours = False


def _place_line(cd, track):
    """Disc and track in the display's twelve characters."""
    line = "CD %d TRACK %d" % (cd, track)
    return line if len(line) <= 12 else line.replace("CD ", "CD", 1)


def _show_recognized():
    """The machine's display goes through where the track is, its artist and
    its title, as it goes through a network source's name, artist and title.
    Text sent to it stays through track changes, so its own disc and track
    are not shown again: the first line takes their place. A track nothing
    is known of gets that line alone, once text has been sent; left alone,
    the display would go on showing the track before."""
    global _display_ours
    if _ml is None:
        return
    lines = []
    if _active["source"] is None:
        heard = recognized(_active["cd"], _active["track"])
        place = _place_line(_active["cd"], _active["track"])
        if heard:
            lines = [place] + [x for x in (heard.get("artist"), heard.get("title")) if x]
        elif _display_ours:
            lines = [place]
    _display_ours = bool(lines)
    try:
        _ml.show_on_display(lines)
    except Exception:       # noqa: BLE001
        log.exception("the display could not be told what plays")


def recognized(cd, track):
    return _recognized.get((cd, track))


def _without_digits(text):
    return " ".join("".join(c for c in text if not c.isdigit()).split()).strip(" -·")


# The machine says neither what a disc holds nor how many tracks; a disc is
# its number and a track its place on it, until recognition names them.
TRACKS_PER_DISC = 12


def cd_metadata(cd, track):
    """MozartPlaybackContentMetadata for a disc/track.

    `id` must be unique per track, not per disc, and the only digits in
    `title` must be the disc number (docs/app-protocol.md §6).
    """
    album, artist, track_title, art = f"CD {cd}", "", "", []
    source = "classicsAdapter"
    heard = recognized(cd, track)
    if heard:
        track_title = " – ".join(x for x in (heard.get("artist"), heard.get("title")) if x)
        artist, album = heard.get("artist") or artist, heard.get("album") or album
        cover = cover_for("app", heard.get("cover") or "")
        if cover:
            # The app draws its own disc for a source named classicsAdapter
            # and shows the cover for any other (docs/app-protocol.md §7).
            art, source = [cover] * 2, "cd"

    # The app reads every digit in the title as the disc number; a digit in the
    # track name crashes the player.
    safe = _without_digits(track_title)
    title = f"CD {cd} · {safe}" if safe else f"CD {cd}"
    uid = cd * 100 + track                      # unique across discs
    return {
        "albumName": album, "artistName": artist, "title": title,
        "track": track, "trackCount": TRACKS_PER_DISC,
        "totalDuration": TRACK_SECONDS, "totalDurationSeconds": TRACK_SECONDS,
        # The first entry is the one the app shows.
        "art": ([{"key": "512x512", "size": "large", "type": "image",
                  "hasLocalImage": False, "url": art[0]},
                 {"key": "256x256", "size": "medium", "type": "image",
                  "hasLocalImage": False, "url": art[1]}] if art else []),
        "bitdepth": 16, "bitrate": 1411, "samplerate": 44100,
        "containerName": "", "encoding": "pcm", "genre": "", "id": uid,
        "inputChannels": "2", "outputChannels": "2", "isExplicit": False,
        "organization": "", "queueId": "00000000-0000-0000-0000-000000000000",
        "remoteLeader": {"audioTransport": "", "friendlyName": "", "jid": ""},
        "remoteSource": "", "source": source,
        "sourceInternalId": f"cd{cd}-{track}",
        "tags": [], "uri": f"{CLASSICS_PREFIX}{cd}",
    }


def now_metadata():
    """What is playing, for the app: the disc and track, or the plain source.

    A plain source of the machine's carries the same fields with nothing in
    them: the machine says which source it is on and not what plays there.
    One of the product's own, a station, says what it is told.
    """
    meta = cd_metadata(_active["cd"], _active["track"])
    if _following():
        told = getattr(_beolink_in, "playing", None) or {}
        art = told.get("image", "")
        meta.update(albumName=told.get("station", ""), artistName=told.get("artist", ""),
                    title=_without_digits(told.get("title", "") or told.get("station", "")),
                    track=0, trackCount=0, id=0,
                    art=[{"key": "512x512", "size": "large", "type": "image",
                          "hasLocalImage": False, "url": art}] if art else [],
                    remoteLeader=audio_leader(), source="beolink",
                    sourceInternalId="", uri="")
        return meta
    plain = plain_source(_active["source"])
    if plain is None and CD_COUNT:
        return meta
    # A product without discs has no disc to fall back on: with no source on
    # it says nothing is playing.
    told = plain_playing(plain.slot) if plain else {}
    if plain is not None and plain.kind == "netRadio":
        # A station as the app shows one: what it says plays now as the title
        # and its name under it, which the app takes from the organization
        # when there is no artist.
        name = told.get("name") or plain.name
        logo = cover_for("app", told.get("art", ""))
        meta.update(albumName=name, artistName="", organization=name,
                    title=told.get("live") or name,
                    track=0, trackCount=0, id=0,
                    art=[{"key": key, "size": size, "type": "image", "hasLocalImage": False,
                          "url": logo} for key, size in _art_sizes(plain)] if logo else [],
                    source=plain.kind, sourceInternalId=plain.slot.lower(), uri="")
        return meta
    art = cover_for("app", told.get("art", ""))
    meta.update(albumName=told.get("name", "") if told.get("live") else "",
                artistName=told.get("artist", ""),
                title=_without_digits(told.get("title", "")) or told.get("name")
                or (plain.name if plain else ""),
                track=0, trackCount=0, id=0,
                art=[{"key": key, "size": size, "type": "image", "hasLocalImage": False,
                      "url": art} for key, size in _art_sizes(plain)] if art else [],
                source=plain.kind if plain else "",
                sourceInternalId=plain.slot.lower() if plain else "", uri="")
    return meta


def _art_sizes(plain):
    """The picture's sizes as the app reads them for a source of this type: a
    network radio's picture by the keys of three sizes, the rest by the large."""
    if plain is not None and plain.kind == "netRadio":
        return (("512x512", "large"), ("256x256", "medium"), ("128x128", "small"))
    return (("512x512", "large"),)


# What plays on a source of the product's own, by slot: the station's name and
# picture, and the artist and title it says, as {name, artist, title, live, art}.
_plain_playing = {}


def plain_playing(slot):
    return _plain_playing.get(slot, {})


def set_plain_playing(slot, **told):
    """What plays on a source of the product's own; the app and the other
    products hear of it when it is the one that plays."""
    if _plain_playing.get(slot) == told:
        return
    _plain_playing[slot] = dict(told)
    if _active["source"] == slot:
        notifier.send("WebSocketEventPlaybackMetadata", now_metadata())


# A source of the machine's, by its code on the bus, that is one of the
# product's own sources played into the machine through it: fn(code) is True
# when the product has taken it on.
own_bus_source = lambda code: False

# True while one of the product's own sources plays that does not go into the
# machine: the machine switching off then leaves it playing, as a Master Link
# source center's source plays on until whoever uses it lets go of it.
own_unrouted = lambda: False


def progress_ticker():
    """Advance playback one second at a time and announce it.

    The app shows --:-- until progress is non-zero, whatever the duration
    says (docs/app-protocol.md §6).
    """
    beat = 0
    while True:
        time.sleep(1)
        # Listeners have to see a living source. Without a steady progress
        # notification nothing confirms to the speaker that it is still playing.
        beat += 1
        if _beolink_out is not None and beat % 2 == 0:
            _beolink_out.progress()
        if _active.get("state") != "started" or _active["source"] is not None:
            continue
        _active["progress"] += 1
        if _active["progress"] >= TRACK_SECONDS:
            # End of track: roll onto the next one, wrapping within the disc.
            n = TRACKS_PER_DISC
            _active["track"] = _active["track"] % n + 1
            _active["progress"] = 0
            log.info("     -> track ended, continuing with track %d/%d",
                     _active["track"], n)
            notifier.send("WebSocketEventPlaybackMetadata",
                          cd_metadata(_active["cd"], _active["track"]))
        notifier.send("WebSocketEventPlaybackProgress",
                      {"id": str(_active["track"]),
                       "progress": _active["progress"],
                       "totalDuration": TRACK_SECONDS})


def active_content_uri():
    return f"{CLASSICS_PREFIX}{_active['cd']}"


# The disc the app asked for while the 9000 is still changing to it. A change
# takes up to a few seconds by a bare digit and ~7 s by the standby route, and
# the app reads content/active 2 s after asking, once; answering with the old
# disc there leaves two discs marked as playing.
_pending_cd = None          # (disc, time.monotonic() deadline)
PENDING_DISC_S = 15.0


def set_pending_cd(disc):
    global _pending_cd
    _pending_cd = (int(disc), time.monotonic() + PENDING_DISC_S)


def pending_cd():
    """The pending disc, or None once the machine has answered or time is up."""
    global _pending_cd
    if _pending_cd is not None and time.monotonic() < _pending_cd[1]:
        return _pending_cd[0]
    _pending_cd = None
    return None


def active_or_pending_content_uri():
    cd = pending_cd()
    return f"{CLASSICS_PREFIX}{cd if cd is not None else _active['cd']}"

# Remote-menu item ids are GUIDs, lowercase and hyphenated, never numbers
# (docs/app-protocol.md §5).
REMOTE_CA_ID = getattr(PROFILE, "REMOTE_SOURCE_ID", "")


# ---- Mozart API payloads ----------------------------------------------------
def product_info():
    """GET api/v1/product/info  -> MozartProductInformation

    Every field is dereferenced unconditionally by the app, so a thinner
    response throws inside it (docs/app-protocol.md §5).
    """
    return {
        "apple": {"homeApp": False},
        "bootloader": {"version": FIRMWARE},
        "componentVersions": {"items": [{"component": "SW", "version": FIRMWARE}]},
        "encryptionInfo": {"algorithm": "", "keyLength": 0, "publicKey": ""},
        # Empty: the product has no front-end processor and no touch panel,
        # and the About page leaves out a row with no version.
        "fep": {"version": ""},
        "name": {"friendlyName": FRIENDLY},
        "pcbRevisions": {"items": []},
        "powerDelivery": {"version": "1.0"},
        "production": {
            "hardwareRevision": "-",
            "itemNumber": ITEM_NUMBER,
            # Only the interface the product is on: the other's row says "-".
            "macAddresses": {"macAddresses": [
                {"name": "ethernet" if OUR_TRANSPORT == "wired" else "wlansta", "mac": MAC},
            ]},
            "productDefaultName": PROFILE.product_default_name,
            "productionSite": "emulator",
            "productionTimestamp": "2024-01-01T00:00:00Z",
            "serialNumber": SERIAL,
            "typeNumber": TYPE_NUMBER,
            "wifiCountryCode": "DK",
        },
        "touch": {"version": ""},
        # Present but empty: a speaker, not a TV, and nothing throws walking in.
        "tv": {"edid": {"name": "", "year": 0},
               "lge": {"country": "", "countryGroup": "", "deviceId": "",
                       "firmwareVersion": "", "language": "", "screenSize": 0,
                       "webOsDialect": ""}},
    }


def network_status():
    """GET api/v1/network -> MozartNetworkStatus

    The app's About page reads the address from the interface activeInterface
    names, and the wifi quality from wireless.networkInfo even on a cable; a
    missing wireless object throws inside it and leaves the page empty.
    """
    try:
        ip = get_lan_ip()
    except OSError:
        ip = ""
    on = OUR_TRANSPORT if ip else "none"
    return {
        "activeInterface": on,
        "wired": {"isActive": on == "wired",
                  "ipInfo": {"ipAddress": ip if on == "wired" else "", "isDhcp": True}},
        "wireless": {"isActive": on == "wireless", "autoPowerSave": False,
                     "ipInfo": {"ipAddress": ip if on == "wireless" else "", "isDhcp": True},
                     "networkInfo": {"ssid": "", "quality": "none"}},
    }


def content_items(start_with=""):
    """GET api/v1/content?startWith=... -> dict<string, MozartContentItem>

    What there is to browse is the product's business, not the protocol's.
    """
    return PROFILE.content_items(start_with)


def active_content():
    """GET api/v1/content/active -> MozartContentItemWithId {id, content}

    Not the flat item the browse list holds: the item sits under content, and
    an app that reads content.contentUri finds nothing in a flat answer.
    """
    uri = active_or_pending_content_uri()
    item = content_items()[uri]
    return {"id": uri,
            "content": {k: item[k] for k in ("contentUri", "label", "categories", "source")
                        if k in item}}


# Labels the app has renamed via PUT api/v1/remote/{id}; a real product
# persists them (docs/app-protocol.md §3).
_remote_labels: dict[str, str] = {}


def remote_menu():
    """GET api/v1/remote  -> dict<string, MozartRemoteMenuItem>

    Where the player's source list comes from, not playback/sources. The root
    must be labelled MUSIC and the tree must be walkable from a root
    (docs/app-protocol.md §5).
    """
    return PROFILE.remote_items(_remote_labels)


def playback_sources():
    """GET api/v1/playback/sources -> MozartSourceArray {items: [MozartSource]}

    The field names are the DTO's: id and name, not sourceId and friendlyName
    (docs/app-protocol.md §5).
    """
    jid = f"{TYPE_NUMBER}.{ITEM_NUMBER}.{SERIAL}@products.bang-olufsen.com"
    return {"items": [mozart_source(sid, name, kind)
                      for sid, name, kind in PROFILE.source_entries(jid)]}


# Sentinel: answer 404 rather than an empty 200. A 404 is a feature the product
# does not have; an empty 200 is a crash in the app (docs/app-protocol.md §4).
NOT_FOUND = object()

# Sentinel: answer 204. The app's client accepts one success code per endpoint,
# and for audioleader that is 200 or 204, never 404 (docs/app-protocol.md §4).
NO_CONTENT = object()


# How /BeoZone/Zone/Sources lists the machine: "one" source for the discs, or
# one per slot of the machine, "slots", named by the slot as a converter
# names them.
ZONE_SOURCES = "one"


# The names the owner gave the machine's sources, by slot.
SOURCE_NAMES = {}


# Where an unnamed disc's number goes in what other products are told plays.
# A screen shows the artist, a dash and the album: "artist" and "album" put it
# there, "both" puts the disc as the artist and the track as the album, "none"
# leaves both empty, and "station" tells it the way a radio is told, the disc
# as the station and the track as what plays now.
DISC_LABEL = "artist"


def disc_words(cd, track, receiver="listeners"):
    """(name, artist, album, cover) of a disc's track, for other products."""
    heard = recognized(cd, track) or {}
    label = f"CD {cd}" if cd else ""
    return (heard.get("title") or (f"Track {track}" if track else ""),
            heard.get("artist") or (label if DISC_LABEL in ("artist", "both") else ""),
            heard.get("album") or (label if DISC_LABEL == "album"
                                   else f"Track {track}" if DISC_LABEL == "both" and track else ""),
            cover_for(receiver, heard.get("cover") or ""))


def disc_station(cd, track):
    """(station, live description) of a disc's track told as a radio."""
    heard = recognized(cd, track) or {}
    name = heard.get("title") or (f"Track {track}" if track else "")
    artist = heard.get("artist")
    return (f"CD {cd}" if cd else ""), (f"{artist} - {name}" if artist else name)


def _notify_listeners_changed():
    """Make the app fetch /api/v1/beolink/listeners again.

    The join event can only add listeners; this notification is the only way
    to remove one, and without it unexpand hangs (docs/app-protocol.md §8).
    """
    notifier.send("WebSocketEventNotification",
                  {"value": "beolinkListeners", "code": ""})


def _expand_joined(jid):
    """A listener is playing our source: remember it and tell the app.

    The join result's fields are enums, and `type` must be "expand": the
    default, join, makes the app clear its listener list instead
    (docs/app-protocol.md §8).
    """
    if jid not in _beolink_listeners:
        _beolink_listeners.append(jid)
    notifier.send("WebSocketEventBeolinkJoinResult",
                  {"jid": jid, "status": "joined", "type": "expand",
                   "error": "ok", "requestID": str(uuid.uuid4())})
    # To expand is to play: a group whose leader is paused is not drawn.
    if _active["state"] != "started":
        _active["state"] = "started"
        notifier.send("WebSocketEventPlaybackState",
                      {"value": _active["state"]})
        notifier.send("WebSocketEventPlaybackSource", current_source())


def listener_joined(jid):
    """A product began playing our sound by itself, as one does for a source
    it has borrowed or joined: the app draws it as it draws an expand."""
    _expand_joined(jid)


def listener_left(jid):
    """A product stopped playing our sound by itself: it leaves the list the
    app draws, and the app is made to fetch the list again."""
    if jid in _beolink_listeners:
        _beolink_listeners.remove(jid)
        _notify_listeners_changed()


def expand_to(jid):
    """Bring a listener in, as the app's expand asks. False when the jid
    cannot be reached."""
    # The machine must put audio on the bus first, or we stream silence.
    request_ml_audio()
    # The app is told "joined" only when it is true: at once without a
    # BeoLink side, otherwise when the stream runs (docs/app-protocol.md §9).
    if _beolink_out is None:
        _expand_joined(jid)
    elif _beolink_out.add(jid) is False:
        log.warning("     -> %s cannot be reached", jid)
        return False
    elif not hasattr(_beolink_out, "on_expand_result"):
        _expand_joined(jid)
    return True


def unexpand(jid):
    """Let a listener go, as the app's unexpand asks."""
    log.warning("     -> the app removes listener %s", jid)
    if jid in _beolink_listeners:
        _beolink_listeners.remove(jid)
    if _beolink_out is not None:
        _beolink_out.remove(jid)
    _notify_listeners_changed()


def _expand_result(jid, joined):
    """What became of an expand the BeoLink side accepted, told from its thread.

    A failure is answered with silence: the app's own 25 s timer then reports
    it, and a `failed` event would disturb the join flow's bookkeeping instead
    (docs/app-protocol.md §8).
    """
    if joined:
        _expand_joined(jid)
    else:
        log.warning("     -> expanding to %s failed; the app reports the error "
                    "itself when its wait times out", jid)


def _join_result(jid, request_id, joined):
    """What became of a join the app asked for, told from the listening side.

    `type` is "join" and `jid` is the product we now follow: that is what
    makes the app draw us as its follower. A failure is answered with
    silence, as for expand: the app's own timer reports it.
    """
    if not joined:
        log.warning("     -> joining %s failed; the app reports the error "
                    "itself when its wait times out", jid)
        return
    notifier.send("WebSocketEventBeolinkJoinResult",
                  {"jid": jid, "status": "joined", "type": "join",
                   "error": "ok", "requestID": request_id})


def playback_state():
    """GET api/v1/playback/state -> MozartPlaybackState

    Nothing is playing, but every sub-object the app may walk into is present.
    """
    return {
        "state": {"value": shown_state()},
        "source": current_source(),
        "progress": {"id": str(_active["track"]), "progress": _active["progress"],
                     "totalDuration": TRACK_SECONDS},
        "metadata": now_metadata(),
    }


def mozart_source(sid, name, type_value):
    """MozartSource — `type` is an object with a `value`, not a bare string."""
    return {"id": sid, "name": name, "type": {"value": type_value},
            "isEnabled": True, "isPlayable": True,
            "isMultiroomAvailable": True, "isSeekable": False}


def source_is_active():
    """Is there a source to show, or is the machine off?

    Standby is not "CD". A selection the
    app has just made counts as active until the machine answers, so the
    player does not flicker to "no source" meanwhile.
    """
    return (_power["value"] == "on" or _active["state"] in ("started", "paused")
            or pending_cd() is not None)


def current_source():
    """The active source as the app should see it right now.

    With nothing active the type is `unknown`, which the player renders as
    "No source". It is still a complete MozartSource, because the app
    dereferences id and name.
    """
    heard = _following()
    if heard:
        return mozart_source("beolink", peer_by_jid(heard).get("friendlyName", ""), "beolink")
    if not source_is_active():
        return mozart_source("", "", "unknown")
    plain = plain_source(_active["source"])
    if plain is not None:
        # A name and nothing to browse, of the type it plays as.
        return mozart_source(plain.kind, plain.name, plain.kind)
    return mozart_source(active_content_uri(), f"CD {_active['cd']}", "classicsAdapter")


def source_choices():
    """The machine's sources as the product's page offers them: the discs as
    one, under the name the app knows it by, then the plain ones; and which
    of them plays now. The ids are the ones the app selects by, so the page
    picks a source the way the app does."""
    active = source_is_active()
    plain = plain_source(_active["source"]) if active else None
    items = []
    if REMOTE_CA_ID:
        items.append({"id": REMOTE_CA_ID, "name": _remote_labels.get(REMOTE_CA_ID, "CD"),
                      "active": active and plain is None})
    for s in PROFILE.plain_sources:
        items.append({"id": s.item_id, "name": _remote_labels.get(s.item_id, s.name),
                      "active": plain is not None and plain.slot == s.slot})
    return items


def trigger_content(uri):
    """A disc chosen by its content uri, which ends in the disc's number;
    False when there is no such disc."""
    disc = uri.rsplit("/", 1)[-1]
    if not disc.isdigit() or not 1 <= int(disc) <= CD_COUNT:
        log.warning("     -> unknown content uri %r", uri)
        return False
    choose_disc(int(disc), uri)
    return True


def resume_discs():
    """The machine's own CD source: resume whatever disc is loaded.
    The machine may be off, on another source of its own or on a network
    source, so it is told; on a disc that is playing the key changes
    nothing."""
    _active["source"] = None
    _remember_source()
    ml_select_discs()
    _active["state"] = "started"
    log.info("     -> source CD selected, continuing on CD %d track %d",
             _active["cd"], _active["track"])
    notifier.send("WebSocketEventSourceChange",
                  mozart_source(active_content_uri(),
                                f"CD {_active['cd']}", "classicsAdapter"))
    announce_track()


def activate_source(source_id):
    """A source chosen by id, as the app, the page and a remote choose one.
    Two kinds of id arrive: a content uri ending in the disc number, or a
    menu item's id, the discs' own among them (docs/app-protocol.md §5).
    False when the id is none of ours."""
    disc = source_id.rsplit("/", 1)[-1]
    if disc.isdigit():
        return trigger_content(source_id)

    plain = next((s for s in PROFILE.plain_sources if s.item_id == source_id), None)
    if plain is not None:
        log.info("     -> source %s selected", plain.name)
        if _ml is not None:
            threading.Thread(target=_ml.select_source, args=(plain.slot,), daemon=True).start()
        apply_ml_source(plain.slot, from_machine=False)
        return True

    if source_id == REMOTE_CA_ID:
        resume_discs()
        return True

    log.warning("     -> unknown source id %s", source_id)
    return False


def _apply_profile(profile):
    """Point every derived name at a new product.

    The facade keeps these as module-level names because every route reads them
    directly; this is the one place that sets them, so they cannot drift apart.
    """
    global PROFILE, TYPE_NUMBER, ITEM_NUMBER, PRODUCT_TYPE, PROXY_ML_TYPE, FRIENDLY, FIRMWARE
    global HOSTNAME, CD_COUNT, CLASSICS_PREFIX, REMOTE_CA_ID
    PROFILE = profile
    TYPE_NUMBER = profile.type_number
    ITEM_NUMBER = profile.item_number
    PRODUCT_TYPE = profile.product_type
    PROXY_ML_TYPE = profile.proxy_masterlink_type
    FRIENDLY = profile.friendly
    FIRMWARE = profile.firmware
    HOSTNAME = profile.host_prefix + "-" + SERIAL + ".local."
    _volume["maximum"] = profile.volume_maximum
    for name in ("level", "default"):
        _volume[name] = min(_volume[name], _volume["maximum"])
    CD_COUNT = getattr(profile, "DISC_COUNT", 0)
    CLASSICS_PREFIX = getattr(profile, "PREFIX", "")
    REMOTE_CA_ID = getattr(profile, "REMOTE_SOURCE_ID", "")
    for path in [k for k in GET_ROUTES if k == "/api/v1/classics-adapter"]:
        del GET_ROUTES[path]
    GET_ROUTES.update(profile.extra_routes(MAC))


def get_lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    finally:
        s.close()


def connect_ml():
    """Report which MasterLink backend is in use.

    Optional on purpose: the facade has to keep working on a laptop with no
    BeoSound 9000 attached.
    """
    if _ml is None:
        log.warning("ML:   no MasterLink backend - the app's commands never reach the 9000")
    else:
        log.info("ML:   backend %s", type(_ml).__name__)


def request_ml_audio():
    """Ask the machine to put audio on the bus. Without it there is nothing to send."""
    if _ml is None:
        log.warning("ML:   no MasterLink backend - cannot request audio on the bus")
        return False
    try:
        _ml.request_audio()
        # The backend decides how: a source of the product's own asks nobody.
        log.warning("ML:   sound asked for (%s)", _active["source"] or "the discs")
        return True
    except Exception as e:
        log.warning("ML:   the link-room request failed (%s)", e)
        return False


_mdns = None


ADDRESS_CHECK_S = 10.0


def _follow_address(ip):
    """The app only opens its WebSocket again on a Bonjour "found", which
    needs a "lost" before it. So each time the product comes back on the
    network, or comes on it with another address, it says goodbye first and
    then announces itself at the address it has now."""
    lost = False
    while True:
        time.sleep(ADDRESS_CHECK_S)
        try:
            now = get_lan_ip()
        except OSError:
            lost = True
            continue
        if now == ip and not lost:
            continue
        lost = False
        if _mdns is None:
            return
        zc, info = _mdns
        try:
            zc.unregister_service(info)
            time.sleep(1.0)
            info.addresses = [socket.inet_aton(now)]
            zc.register_service(info, cooperating_responders=True)
            ip = now
            log.info("mDNS: goodbye and announced again at %s", now)
        except Exception as e:      # noqa: BLE001
            log.warning("mDNS: not announced again at %s: %s", now, e)


# Keeps a name the app gives the product for the next start, set by the
# application; False from it means the name cannot be kept.
_save_name = None

# Whether the owner lets the product send usage data, as the app's setup asks.
_user_data_upload = {"allowed": False}


def set_name_saver(fn):
    global _save_name
    _save_name = fn


def rename(name):
    """The app names the product. What the app reads and the name field of the
    mDNS record change at once; the record's own name, the host name and what
    other products are told follow at the next start. False when the name
    cannot be kept."""
    global FRIENDLY, _mdns
    name = (name or "").strip()
    if not name or (_save_name is not None and _save_name(name) is False):
        return False
    FRIENDLY = name
    log.info("     -> the app names the product %r", name)
    if _mdns is not None:
        zc, info = _mdns
        props = dict(info.properties)
        props[b"fn"] = name.encode()
        try:
            renamed = ServiceInfo(info.type, info.name, addresses=info.addresses,
                                  port=info.port, properties=props, server=info.server)
            zc.update_service(renamed)
            _mdns = (zc, renamed)
        except Exception as e:      # noqa: BLE001
            log.warning("mDNS: the new name is not announced until the next start: %s", e)
    return True


def shutdown_mdns():
    """The mDNS goodbye (TTL 0) for our record, once. Called from the SIGTERM
    handler BEFORE the process exits: without it the app keeps the record,
    never sees the product go away, and never reconnects after a restart."""
    global _mdns
    if _mdns is None:
        return
    zc, info = _mdns
    _mdns = None
    try:
        zc.unregister_service(info)
        zc.close()
        log.info("stopped, mDNS goodbye sent")
    except Exception as e:      # noqa: BLE001
        log.warning("mDNS goodbye failed: %s", e)


def run(argv=None, ml_backend=None, beolink_out_factory=None, profile=None):
    """Start the Mozart facade.

    ml_backend: an MlBackend. beolink_out_factory: callable(jid, name, peers,
    device=...) -> object with add/remove/clear/progress/listeners.
    The facade has none of its own: without one, --beolink has no sound.
    profile: a ProductProfile saying what product this is. The default is a
    plain speaker, so an application with real hardware behind it passes its
    own. It is applied before the arguments are parsed, so the defaults the
    command line shows are the profile's.
    """
    global TYPE_NUMBER, ITEM_NUMBER, SERIAL, _beolink_out
    if profile is not None:
        _apply_profile(profile)
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default=None, help="IP to advertise (default: auto LAN IP)")
    ap.add_argument("--port", type=int, default=80,
                    help="REST API port. The app requests http://{ip} with no "
                         "port, so this must be 80 for the app to reach it")
    ap.add_argument("--name", default=None,
                    help="what the product is called in the app and on the network. "
                         "Left out, it is the profile's own name")
    ap.add_argument("--typenumber", default=TYPE_NUMBER,
                    help="mDNS TXT 'tn' — must be a type compiled into the app. "
                         "4600/116 (the real Classics Adapter) are NOT and get "
                         "discarded as 'Unknown product'")
    ap.add_argument("--itemnumber", default=ITEM_NUMBER,
                    help="mDNS TXT 'in' — 1454530 is what gates the Classics Adapter check")
    ap.add_argument("--serial", default=SERIAL, metavar="NNNNNNNN",
                    help="mDNS TXT 'sn' and the jid's third field. Default: %s, from %s "
                         "or derived from the machine id. Changing it makes the app see a "
                         "different product." % (SERIAL, SERIAL_FILE))
    ap.add_argument("--beolink", action="store_true",
                    help="let the app's expand start a REAL BeoLink stream to "
                         "the speaker. Without it expand answers 200 and no "
                         "sound goes anywhere")
    ap.add_argument("--beolink-jid", default=None,
                    help="the identity we present on the BeoLink plane. The "
                         "default is the product's own jid, so the app side and "
                         "the audio side are ONE product; a speaker accepts "
                         "that without objection. Set it "
                         "only to recreate the old split arrangement")
    ap.add_argument("--beolink-device", default="hw:0,0")
    ap.add_argument("--airplay", action="store_true",
                    help="send the audio over AirPlay instead of BeoLink. "
                         "The BeoLink audio plane expects membership in the "
                         "speakers' cloud-managed device list, which cannot be "
                         "written locally; AirPlay is open, and the speaker "
                         "reports playback itself")
    a = ap.parse_args(argv)

    TYPE_NUMBER, ITEM_NUMBER, SERIAL = a.typenumber, a.itemnumber, a.serial
    # One product, one name, in every record (docs/app-protocol.md §2).
    global FRIENDLY, HOSTNAME
    if a.name:
        FRIENDLY = a.name
    # A host name takes letters, digits and hyphens only; a name that leaves
    # nothing of those falls back to the profile's.
    host = re.sub(r"[^A-Za-z0-9]+", "-", a.name or "").strip("-") or PROFILE.host_prefix
    HOSTNAME = host + "-" + SERIAL + ".local."
    ip = a.ip or get_lan_ip()
    global OUR_TRANSPORT, HTTP_PORT
    HTTP_PORT = a.port
    try:
        with open("/proc/net/route") as f:
            ifaces = {l.split()[0] for l in f.read().splitlines()[1:] if l.split()}
        OUR_TRANSPORT = "wireless" if any(i.startswith("wl") for i in ifaces) else "wired"
    except OSError:
        pass
    if ml_backend is not None:
        set_ml_backend(ml_backend)
    connect_ml()

    if a.airplay:
        raise SystemExit('--airplay is not supported')
    elif a.beolink:
        BeolinkOut = beolink_out_factory or _no_beolink_out
        # One product, one jid, or the app cannot assemble the group
        # (docs/app-protocol.md §2).
        beolink_jid = (a.beolink_jid
                       or nl_jid())
        if a.beolink_jid:
            log.warning("BeoLink jid %s differs from the Mozart jid — the app will "
                        "not be able to show the group", a.beolink_jid)
        _beolink_out = BeolinkOut(beolink_jid, FRIENDLY, peers(),
                                  device=a.beolink_device,
                                  product_type=nl_product_type())
        if hasattr(_beolink_out, "on_expand_result"):
            _beolink_out.on_expand_result = _expand_result

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname).1s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(LOG_PATH, encoding="utf-8")],
    )

    zc = Zeroconf()
    props = {b"tn": TYPE_NUMBER, b"in": ITEM_NUMBER, b"sn": SERIAL,
             b"fn": FRIENDLY, b"fv": FIRMWARE, b"wa": MAC}
    info = ServiceInfo(
        SERVICE_TYPE,
        f"{a.name}.{SERVICE_TYPE}",
        addresses=[socket.inet_aton(ip)],
        port=a.port,
        properties=props,
        # One host name, shaped like a real product's (docs/app-protocol.md §1).
        server=HOSTNAME,
    )
    # Announce like a product that has just rebooted, and wait out our own
    # stale record instead of dying (docs/app-protocol.md §1).
    from zeroconf import NonUniqueNameException
    for attempt in range(1, 16):
        try:
            # Skip the conflict probe: the name is ours by construction.
            zc.register_service(info, cooperating_responders=True)
            break
        except NonUniqueNameException:
            if attempt == 15:
                raise
            log.warning("mDNS: '%s' is still announced by someone (a previous instance?); "
                        "retrying in 2 s (%d/15)", a.name, attempt)
            time.sleep(2.0)
    global _mdns
    _mdns = (zc, info)
    log.info("mDNS: %s '%s' at %s:%d", SERVICE_TYPE, a.name, ip, a.port)
    if not a.ip:
        threading.Thread(target=_follow_address, args=(ip,), name="mdns-address", daemon=True).start()
    log.info("  TXT: tn=%s in=%s sn=%s fn='%s'", TYPE_NUMBER, ITEM_NUMBER, SERIAL, FRIENDLY)

    # Port 80 for the REST API and 8080 for the liveness ping, both required
    # (docs/app-protocol.md §1).
    ports = [a.port] + ([PING_PORT] if a.port != PING_PORT else [])
    servers = []
    for p in ports:
        srv = ThreadingHTTPServer(("0.0.0.0", p), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)

    notifier.start()
    threading.Thread(target=progress_ticker, daemon=True).start()
    log.info("HTTP: Mozart api/v1 + legacy BeoZone on ports %s",
             ", ".join(str(p) for p in ports))
    log.info("Logging to %s. Watch for 'content trigger modified' x6 = success.", LOG_PATH)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        for srv in servers:
            srv.shutdown()
        shutdown_mdns()


def _no_beolink_out(*args, **kwargs):
    """Stands in when the application hands in no BeoLink audio side. The
    facade still runs: the app sees the product and the machine is controlled,
    but "expand to" produces no audio."""
    log.error("no BeoLink audio side was handed in: expand and unexpand answer without sound")
    return None


# Imported last, because these read the facade's names as they load.
from .beozone import BeoNotify, beozone_sources  # noqa: E402
from .static import GET_ROUTES  # noqa: E402
from .http import Handler  # noqa: E402

# The stream hangs on this module's notifier, so it is made where that is.
beonotify = BeoNotify()
notifier.after_send.append(beonotify.changed)


def main():
    run()


if __name__ == "__main__":
    main()
