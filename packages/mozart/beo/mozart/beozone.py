"""The older surfaces a product still answers: /BeoDevice, /BeoZone and the
notification stream other products and remotes follow."""
from __future__ import annotations

import datetime
import json
import queue
import threading
import urllib.parse

from . import facade


# What a converter lists the source in a slot as, and the remote key it lists
# with it.
_SLOT_TYPES = {"CD": ("CD", 146), "RADIO": ("RADIO", 129),
               "AUX_A": ("A.AUX", 131), "A_MEM": ("A.MEM", 145),
               "TV": ("TV", 128), "DTV": ("SAT", 138), "DVD": ("DVD", 134),
               "V_MEM": ("V.MEM", 133), "V_AUX": ("V.AUX", 130), "PC": ("PC", 139),
               "N_RADIO": ("N.RADIO", 147), "N_MUSIC": ("N.MUSIC", 148)}


def beozone_sources():
    """Our sources, in the form /BeoZone/Zone/Sources uses.

    One entry per source type, not per disc; the shape is a product's own
    (docs/app-protocol.md §10). A name the owner gave a source comes first.
    The discs are there only on a product that shows them; a product that
    shows its sources as a menu lists those.
    """
    jid = facade.nl_jid()
    plain = [(s.slot, facade.SOURCE_NAMES.get(s.slot, _SLOT_TYPES.get(s.slot, (s.slot,))[0]))
             for s in facade.PROFILE.plain_sources]
    if not facade.CD_COUNT:
        named = plain
    elif facade.ZONE_SOURCES == "slots":
        named = [("CD", facade.SOURCE_NAMES.get("CD", "CD"))] + plain
    else:
        named = [("CD", facade.SOURCE_NAMES.get("CD", "Beosound 9000"))]
    return [_beozone_source(jid, slot, name) for slot, name in named]


def _beozone_source(jid, slot, name):
    sid = f"{slot}:{jid}"
    kind, command = _SLOT_TYPES.get(slot, (slot, None))
    return {
        "id": sid,
        "friendlyName": name,
        "sourceType": {"type": kind},
        "category": "MUSIC",
        "inUse": True,
        "profile": "",
        "borrowed": False,
        "linkable": True,
        "recommendedIrMapping": [] if command is None else [
            {"format": 0, "unit": 0, "command": command},
            {"format": 11, "unit": 0, "command": command}],
        "contentProtection": {"schemeList": ["NONE"]},
        "embeddedBinary": {"schemeList": []},
        "product": {"jid": jid, "friendlyName": facade.FRIENDLY},
        "jid": jid,
        "_capabilities": {"editable": ["friendlyName"]},
        "_links": {"self": {"href": "./" + urllib.parse.quote(sid, safe="")}},
    }


def activate_zone_source(source_id):
    """A source chosen by its BeoZone id; False when it is none of ours."""
    chosen = next((s for s in beozone_sources() if s["id"] == source_id), None)
    if chosen is None:
        facade.log.warning("     -> unknown source id %r", source_id)
        return False
    slot = chosen["id"].split(":", 1)[0]
    if slot == "CD":
        facade.resume_discs()
        return True
    return facade.activate_source(facade.plain_source(slot).item_id)


# ---- the notification stream other products and remotes follow ------------
# A remote's join screen, another product's Link screen and a home controller
# learn what a product plays from this stream: the source and who listens to
# it, what plays, whether it plays, and the volume, each as it changes. The
# forms are the ones a product of B&O's own sends (docs/app-protocol.md §10).
NOTIFY_KEEPALIVE_S = 10


# What the stream says when it says it plays: the app's words are not these.
NOTIFY_STATES = {"started": "play", "paused": "pause", "stopped": "stop", "idle": "stop"}


def _notify_now():
    return datetime.datetime.now().isoformat(timespec="microseconds")


def _notify_source():
    """(source, state, kind of now-playing) for what the product plays, or
    None when it plays nothing of its own."""
    if facade._active["state"] not in ("started", "paused"):
        return None
    jid = facade.nl_jid()
    plain = facade.plain_source(facade._active["source"])
    if plain is None:
        source = {"id": f"CD:{jid}", "friendlyName": "CD", "sourceType": {"type": "CD"},
                  "category": "MUSIC"}
        playing = "NOW_PLAYING_NET_RADIO" if facade.DISC_LABEL == "station" else "NOW_PLAYING_STORED_MUSIC"
    else:
        source = {"id": f"{plain.slot}:{jid}", "friendlyName": plain.slot,
                  "sourceType": {"type": plain.slot}, "category": plain.slot}
        playing = "NOW_PLAYING_NET_RADIO"
    source.update(inUse=True, profile="", linkable=True,
                  product={"jid": jid, "friendlyName": facade.FRIENDLY})
    return source, NOTIFY_STATES[facade._active["state"]], playing


class BeoNotify:
    """Everybody reading the notification stream, and what each was last
    told, so that only what changed is sent."""

    def __init__(self):
        self._lock = threading.Lock()
        self._readers = []
        self._told = {}
        self._since = {}

    def open(self):
        """A new reader, and everything it has to know to begin with."""
        q = queue.Queue(maxsize=256)
        with self._lock:
            self._readers.append(q)
            now = self.state()
            self._told = dict(now)
        first = [now["source"], now["playing"], now["progress"], now["volume"],
                 ("SOFTWARE_UPDATE_STATE", "device", {"state": "idle"})]
        return q, first

    def close(self, q):
        with self._lock:
            if q in self._readers:
                self._readers.remove(q)

    def changed(self, *_):
        """Something may have changed: whatever has, every reader is told."""
        with self._lock:
            if not self._readers:
                self._told = {}
                return
            now = self.state()
            out = []
            for key in ("source", "playing", "progress", "volume"):
                if now[key] == self._told.get(key):
                    continue
                if key == "source" and self._same_source(now[key], self._told.get(key)):
                    # The same source with listeners come or gone.
                    exp = dict(now[key][2]["primaryExperience"])
                    exp.pop("_capabilities", None)
                    out.append(("SOURCE_EXPERIENCE_CHANGED", "source", {"primaryExperience": exp}))
                else:
                    out.append(now[key])
            self._told = dict(now)
            readers = list(self._readers)
        for item in out:
            for q in readers:
                try:
                    q.put_nowait(item)
                except queue.Full:
                    pass

    @staticmethod
    def _same_source(a, b):
        try:
            return a[2]["primary"] == b[2]["primary"]
        except (TypeError, KeyError, IndexError):
            return False

    def state(self):
        """What the stream would say now, by what it is about."""
        jid = facade.nl_jid()
        volume = ("VOLUME", "renderer", {"speaker": {
            "level": facade._volume["level"], "muted": facade._volume["muted"],
            "range": {"minimum": 0, "maximum": facade._volume["maximum"]}}})
        found = _notify_source()
        if found is None:
            self._since.clear()
            return {"source": ("SOURCE", "source", {}),
                    "playing": ("NOW_PLAYING_ENDED", "playing", {}),
                    "progress": ("PROGRESS_INFORMATION", "playing", {"state": "stop"}),
                    "volume": volume}
        source, state, playing = found
        since = self._since.setdefault(source["id"], _notify_now())
        exp = {"source": source, "listener": list(facade._beolink_listeners) + [jid],
               "lastUsed": since, "state": state,
               "_capabilities": {"supportedNotifications": [
                   {"type": t, "kind": k} for t, k in (
                       ("SOURCE", "source"), ("SOURCE_EXPERIENCE_CHANGED", "source"),
                       ("NOW_PLAYING_ENDED", "playing"), ("PROGRESS_INFORMATION", "playing"),
                       (playing, "playing"))]}}
        if playing == "NOW_PLAYING_STORED_MUSIC":
            cd, track = facade._active["cd"], facade._active["track"]
            item = f"cd{cd}-{track}"
            name, artist, album, cover = facade.disc_words(cd, track)
            images = ([{"url": cover, "size": "large", "mediatype": "image/jpeg"}]
                      if cover else [])
            now_playing = {"name": name,
                           "duration": facade.TRACK_SECONDS, "trackId": item, "trackImage": images,
                           "artist": artist, "artistImage": [],
                           "album": album, "albumImage": images,
                           "playQueueItemId": item}
            progress = {"state": state, "position": facade._active["progress"],
                        "totalDuration": facade.TRACK_SECONDS, "playQueueItemId": item}
        elif facade.plain_source(facade._active["source"]) is None:
            cd, track = facade._active["cd"], facade._active["track"]
            item = f"cd{cd}-{track}"
            station, live = facade.disc_station(cd, track)
            now_playing = {"name": station, "genre": "", "country": "", "languages": "",
                           "image": [], "liveDescription": live, "stationId": f"cd{cd}",
                           "playQueueItemId": item}
            progress = {"state": state, "position": facade._active["progress"], "playQueueItemId": item}
        else:
            item = facade._active["source"].lower()
            plain = facade.plain_source(facade._active["source"])
            told = facade.plain_playing(plain.slot)
            art = facade.cover_address(told.get("art", "")) if told.get("art") else ""
            now_playing = {"name": told.get("name") or plain.name, "genre": "", "country": "",
                           "languages": "",
                           "image": [{"url": art, "size": "large", "mediatype": "image/jpeg"}]
                           if art else [],
                           "liveDescription": told.get("live", ""), "stationId": item,
                           "playQueueItemId": item}
            progress = {"state": state, "position": 0, "playQueueItemId": item}
        return {"source": ("SOURCE", "source",
                           {"primary": source["id"], "primaryJid": jid, "primaryExperience": exp}),
                "playing": (playing, "playing", now_playing),
                "progress": ("PROGRESS_INFORMATION", "playing", progress),
                "volume": volume}


def notify_line(item):
    """One notification as the stream carries it."""
    kind_type, kind, data = item
    return (json.dumps({"notification": {"timestamp": _notify_now(), "type": kind_type,
                                         "kind": kind, "data": data}}) + "\r\n\r\n").encode()


# ---- Legacy BeoZone/BeoDevice (kept so older discovery paths still answer) ---
def beodevice():
    device = {
        # Must agree with productType in the _beoremote announcement.
        "productId": {"productType": facade.nl_product_type(), "typeNumber": facade.nl_type_number(),
                      "serialNumber": facade.SERIAL, "itemNumber": facade.nl_item_number()},
        "productFamily": "mozart",
        "productFriendlyName": {"productFriendlyName": facade.FRIENDLY},
        "software": {"version": facade.FIRMWARE},
        "hardware": {"version": "S53", "type": facade.nl_type_number(), "item": facade.nl_item_number(),
                     "serial": facade.SERIAL, "mac": facade.MAC},
        "profiles": [{"name": "lineInSettingsProfile", "version": 1}],
    }
    # The icon a Moment draws for us, as a BeoLink Converter NL/ML sends it:
    # the field alone changes, type, item and product type stay as they are.
    if facade.PROXY_ML_TYPE:
        device["proxyMasterLinkType"] = facade.PROXY_ML_TYPE
    return {"beoDevice": device}


def beozone_speaker():
    """The product's own volume, read by a product listening to this one to show it."""
    return {"level": int(facade._volume["level"]), "muted": bool(facade._volume["muted"]),
            "range": {"minimum": 0, "maximum": int(facade._volume["maximum"])}}


def _editable(key, value):
    """One field of the volume, editable through a PUT to the same path."""
    return {key: value, "_capabilities": {"editable": [key]},
            "_links": {"/relation/modify": {"href": "./"}}}


BEOZONE_SPEAKER = "/BeoZone/Zone/Sound/Volume/Speaker"


# The transport as these surfaces name it, and the app's word for each.
BEOZONE_STREAM = {"Play": "play", "Pause": "pause", "Forward": "skip", "Backward": "prev", "Stop": "stop"}


LEGACY_ROUTES = {
    "/BeoDevice": beodevice,
    "/BeoZone/Zone/Sound/Volume": lambda: {"volume": {"speaker": beozone_speaker()}},
    BEOZONE_SPEAKER: lambda: {"speaker": beozone_speaker()},
    BEOZONE_SPEAKER + "/Muted": lambda: _editable("muted", bool(facade._volume["muted"])),
}
