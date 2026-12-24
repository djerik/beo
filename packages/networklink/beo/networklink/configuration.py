"""The configuration a network of products shares, and a product's entry in it.

One document, held by a leader the products elect among themselves and
announce as ``_beoconfig._tcp``. Under ``Devices#1`` it has one entry per
product, named by the jid. A source streams only to a listener it finds
there, and offers only those as listeners, so the entry is what makes a
product part of the network.

A product enrols by sending its own entry to the leader in an ``Insert``. The
leader stamps the revision, stores it and passes it on to every subscriber;
an Insert sent to a product that is not the leader changes nothing. An entry
the document lists under ``<deleted>`` is brought back only by an Insert whose
every value carries a revision above any in the document; without one the
leader answers ``accepted`` and leaves the document as it was. A product that
is away when the document is rebuilt is deleted from it.

Every product also answers for the whole document on its BeoZone surface, one
product per entry; a product that lists only itself is reported as missing
the others. ``Mirror`` keeps a copy fresh for that.

The document is a tree of ``<item name=...>`` with ``<data>`` at the leaves.
A list repeats its name: ``Scheme#1``, ``Scheme#1_1``, ``Scheme#1_2``. An
empty value is an item named ``^emptyValue`` holding ``true``. Dots in an
item's name are written ``%2E``.
"""
from __future__ import annotations

import html
import logging
import re
import socket
import threading
import time
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

from beo.product.identity import ProductIdentity

from .beocore import Session
from .sources import SourceDescriptor

log = logging.getLogger("beo.networklink.configuration")

NS = "beocore.configuration.1"
SERVICE = "_beoconfig._tcp.local."

# What a listener says it can receive: the three protection schemes, and the
# one version of the stream there is.
RENDER_SCHEMES = ("NONE", "DECIMATE", "PROPRIETARY")
EXPERIENCES = ("join", "expand")
# How long the product takes from stream to sound, as the products in the
# network state it for themselves.
RENDER_DELAY_MS = 86


def key(name: str) -> str:
    """An item name as the document writes it."""
    return name.replace(".", "%2E")


def item(name: str, *children: str, data=None) -> str:
    body = "".join(children)
    if data is not None:
        body = "<data>%s</data>" % escape(str(data)) + body
    return '<item name="%s">%s</item>' % (key(name), body)


def empty() -> str:
    return item("^emptyValue", data="true")


def many(name: str, values: Sequence[str]) -> str:
    """A list: the same name, numbered from the second on."""
    return "".join(item(name if i == 0 else "%s_%d" % (name, i), data=v)
                   for i, v in enumerate(values))


def _schemes(values: Sequence[str]) -> str:
    return item("Schemes#1", many("Scheme#1", values)) if values else empty()


def source_entry(src: SourceDescriptor, ident: ProductIdentity, index: int,
                 slot: Optional[str] = None) -> str:
    """One source, under the slot a listener knows it by, or under ``slot``."""
    codes = "".join(
        item("IrCode#1" if i == 0 else "IrCode#1_%d" % i,
             item("Format#1", data=m.format), item("Unit#1", data=m.unit),
             item("Command#1", data=m.command))
        for i, m in enumerate(src.keys))
    return item(
        slot or src.beocore_identifier,
        item("Name#1", data=src.name),
        item("SourceType#1", item("Type#1", data=src.source_type)),
        item("Category#1", data=src.category),
        item("InUse#1", data="true" if src.in_use else "false"),
        item("Profile#1", empty()),
        item("Linkable#1", data="true" if src.linkable else "false"),
        item("ContentProtection#1", _schemes((src.protection,))),
        item("EmbeddedBinary#1", _schemes(src.embedded_binary)),
        # The jid inside a source's id is written with its dots written out,
        # as the item names are: that is the form every product writes, and
        # a product that borrows the source looks for that form.
        item("UniqueSourceId#1", item("Source#1", data=src.key),
             item("Jid#1", data=key(ident.full_jid()))),
        item("RecommendedIrMappings#1", codes or empty()),
        item("Index#1", data=index),
        item("ProductName#1", data=ident.name))


def _slots(sources: Iterable[SourceDescriptor]) -> List[Tuple[SourceDescriptor, str]]:
    """Each source with the item it is written under. A product's own source
    whose slot a source of the machine already has, as B&O Radio's RADIO
    beside the machine's RADIO, goes under its key: two items of one name
    are one node to the leader, which refuses the whole entry when the two
    differ in form."""
    out, used = [], set()
    for s in sources:
        slot = s.beocore_identifier if s.beocore_identifier not in used else s.key
        used.add(slot)
        out.append((s, slot))
    return out


def device_entry(ident: ProductIdentity, sources: Iterable[SourceDescriptor], *,
                 wireless: bool = True, render_delay_ms: int = RENDER_DELAY_MS) -> str:
    """A product's whole entry, in the order a product writes its own."""
    return item(
        ident.full_jid(),
        item("Name#1", data=ident.name),
        item("Macs#1", item("Mac#1", data=ident.mac.upper())),
        item("Sources#1", *(source_entry(s, ident, i, slot)
                            for i, (s, slot) in enumerate(_slots(sources)))),
        item("ConnectionType#1", data="WIRELESS" if wireless else "WIRED"),
        item("RenderDelayMs#1", data=render_delay_ms),
        item("Render#1",
             item("Fps#1", item("ContentProtection#1", _schemes(RENDER_SCHEMES)),
                  item("StreamingVersions#1", item("Ver#1", data=1))),
             item("Multiroom#1", item("SupportedExperiences#1",
                                      many("SupportedExperience#1", EXPERIENCES)))),
        item("EmbeddedBinary#1", empty()),
        item("Fps#1", item("StreamingVersions#1", item("Ver#1", data=1))),
        item("RoleList#1", item("Roles#1", item("Role#1", data="integratedMaster"))),
        item("Integrate#1", item("Role#1", data="none"), item("Jid#1", empty())))


def insert_request(entry_xml: str, revision: Optional[int] = None) -> str:
    """The iq body that enrols an entry. Without a revision the leader stamps
    one; with one, every value carries it, as the leader passes an Insert on."""
    if revision is not None:
        entry_xml = entry_xml.replace(
            "</data>", '</data><item name="_revision"><data>%d</data></item>' % revision)
    return ("<Insert xmlns='%s'><config>%s</config><version>1</version></Insert>"
            % (NS, item("Devices#1", entry_xml)))


def highest_revision(document: str) -> int:
    """The highest revision anywhere in the document, deletions included."""
    return max((int(r) for r in re.findall(r'_revision"><data>(\d+)</data>', document)), default=0)


def subscribe_request() -> str:
    """Ask for the whole document, and for every change after it."""
    return ("<_notification-subscribe xmlns='%s'><configuration><revision>0</revision>"
            "</configuration></_notification-subscribe>" % NS)


def enrolled(document: str, jid: str) -> bool:
    """Whether the document has an entry for this jid (a deletion mark is not one)."""
    devices = document.split("<deleted>", 1)[0]
    return '<item name="%s">' % key(jid) in devices


def own_entry(document: str, jid: str) -> str:
    """Our entry's text in the document, or an empty string."""
    devices = document.split("<deleted>", 1)[0]
    head = '<item name="%s">' % key(jid)
    start = devices.find(head)
    if start < 0:
        return ""
    following = re.search(r'<item name="\d+%2E\d+%2E\d+@', devices[start + len(head):])
    return devices[start:start + len(head) + following.start()] if following else devices[start:]


def leaves(entry_xml: str) -> dict:
    """Every value in an entry under its path, the leader's revision stamps
    left out: what the entry says, in a form two entries can be compared in."""
    out, stack = {}, []
    for m in re.finditer(r'<item name="([^"]+)">|</item>|<data>([^<]*)</data>', entry_xml):
        if m.group(0) == "</item>":
            if stack:
                stack.pop()
        elif m.group(0).startswith("<data>"):
            if stack and stack[-1] != "_revision":
                out["/".join(stack)] = m.group(2)
        else:
            stack.append(m.group(1))
    return out


def entry_differs(document: str, jid: str, entry_xml: str) -> bool:
    """Whether our entry in the document says something else than the one we
    write now: a source renamed, a jid in another form. Only what we write
    counts. The leader stamps revisions into what it stores and adds fields
    of its own, and an insert never takes away what an earlier one wrote, so
    the stored entry always has more; sending it again changes none of that."""
    stored = leaves(own_entry(document, jid))
    return any(stored.get(path) != value for path, value in leaves(entry_xml).items())


def _changed_leaves(these: Dict[str, str], others: Dict[str, str]) -> str:
    """The leaves of one entry the other does not have as they are, for the log."""
    out = ["%s=%s" % (p, v) for p, v in sorted(these.items()) if others.get(p) != v]
    return "; ".join(out) or "nothing"


def deleted_revision(document: str, jid: str) -> Optional[int]:
    """The revision at which the document deleted this jid's entry, or None."""
    deleted = document.partition("<deleted>")[2]
    m = re.search(r'<item name="%s"><data>(\d+)</data>' % re.escape(key(jid)), deleted)
    return int(m.group(1)) if m else None


def entries(document: str) -> Dict[str, Dict[str, str]]:
    """Every entry under Devices#1, by jid: its values under their paths
    inside the entry, with names and values as they read, not as written."""
    devices = document.split("<deleted>", 1)[0]
    start = devices.find('<item name="Devices#1">')
    if start < 0:
        return {}
    out: Dict[str, Dict[str, str]] = {}
    for path, value in leaves(devices[start:]).items():
        parts = path.split("/")
        if len(parts) < 3 or parts[0] != "Devices#1":
            continue
        jid = parts[1].replace("%2E", ".")
        inner = "/".join(p.replace("%2E", ".") for p in parts[2:])
        out.setdefault(jid, {})[inner] = html.unescape(value).replace("%2E", ".")
    return out


def _listed(values: Dict[str, str], name: str) -> List[str]:
    """A list's values in order: name, name_1, name_2 ..."""
    found = []
    for path, value in values.items():
        m = re.fullmatch(r"%s(?:_(\d+))?" % re.escape(name), path)
        if m:
            found.append((int(m.group(1) or 0), value))
    return [v for _, v in sorted(found)]


def _schemes_of(values: Dict[str, str], name: str) -> List[str]:
    return _listed(values, name + "/Schemes#1/Scheme#1")


EDITABLE = ["integrate", "borrowSource", "borrowPriority", "irReroute"]
IR_REROUTE = ["none", "light", "control", "lightAndControl"]


def beozone_source(values: Dict[str, str], jid: str) -> dict:
    """One source of an entry, in the form /BeoZone/System/Products gives it."""
    codes = {}
    for path, value in values.items():
        m = re.fullmatch(r"RecommendedIrMappings#1/(IrCode#1(?:_\d+)?)/(Format|Unit|Command)#1", path)
        if m:
            codes.setdefault(m.group(1), {})[m.group(2).lower()] = int(value)
    order = sorted(codes, key=lambda n: int(n.partition("_")[2] or 0))
    source_type = {"type": values.get("SourceType#1/Type#1", "")}
    if "SourceType#1/Connector#1" in values:
        source_type["connector"] = int(values["SourceType#1/Connector#1"])
    return {
        "id": "%s:%s" % (values.get("UniqueSourceId#1/Source#1", ""), jid),
        "friendlyName": values.get("Name#1", ""),
        "sourceType": source_type,
        "category": values.get("Category#1", ""),
        "inUse": values.get("InUse#1") == "true",
        "profile": values.get("Profile#1", ""),
        "linkable": values.get("Linkable#1") == "true",
        "recommendedIrMapping": [{"format": codes[n].get("format", 0),
                                  "unit": codes[n].get("unit", 0),
                                  "command": codes[n].get("command", 0)} for n in order],
        "contentProtection": {"schemeList": _schemes_of(values, "ContentProtection#1")},
        "embeddedBinary": {"schemeList": _schemes_of(values, "EmbeddedBinary#1")},
    }


def beozone_product(jid: str, values: Dict[str, str], *, online: bool = True) -> dict:
    """One entry as a product in /BeoZone/System/Products: its sources in the
    order the entry numbers them. Linking, integration and IR rerouting are
    settings of the product answering, and this product has none of them."""
    slots: Dict[str, Dict[str, str]] = {}
    for path, value in values.items():
        if path.startswith("Sources#1/"):
            slot, _, rest = path[len("Sources#1/"):].partition("/")
            slots.setdefault(slot, {})[rest] = value
    ordered = sorted(slots.values(), key=lambda v: int(v.get("Index#1") or 0))
    href = "./" + jid.replace("@", "%40")
    return {
        "jid": jid,
        "friendlyName": values.get("Name#1", ""),
        "online": online,
        "source": [beozone_source(v, jid) for v in ordered],
        "integrate": False,
        "borrowSource": False,
        "irReroute": "none",
        "_capabilities": {"editable": list(EDITABLE), "value": {"irReroute": list(IR_REROUTE)}},
        "_links": {"/relation/delete": {"href": href}, "/relation/modify": {"href": href}},
    }


def find_leader(seconds: float = 8.0) -> Optional[Tuple[str, str]]:
    """(ip, jid) of whoever holds the configuration now, or None.

    It changes several times a day, so it is looked up each time it is needed.
    """
    from zeroconf import ServiceBrowser, Zeroconf
    found = []

    class Listener:
        def add_service(self, zc, typ, name):
            info = zc.get_service_info(typ, name, 3000)
            if not info or not info.addresses:
                return
            jid = (info.properties.get(b"jid") or b"").decode()
            if jid:
                found.append((socket.inet_ntoa(info.addresses[0]), jid))
        update_service = add_service

        def remove_service(self, *a):
            pass

    zc = Zeroconf()
    browser = None
    try:
        browser = ServiceBrowser(zc, SERVICE, Listener())
        deadline = time.time() + seconds
        while not found and time.time() < deadline:
            time.sleep(0.2)
    finally:
        # The browser's thread outlives the Zeroconf unless it is cancelled,
        # and one is left behind at every look.
        if browser is not None:
            browser.cancel()
        zc.close()
    return found[0] if found else None


def ask(ident: ProductIdentity, ip: str, jid: str, body: str, *, timeout: float = 30,
        session_factory: Callable[..., Session] = Session) -> Optional[str]:
    """One request to the leader on a session of its own: it stops answering
    a session that has written to it."""
    session = session_factory(ident, ip, peer_jid=jid, name="networklink-configuration")
    session.open()
    try:
        # The leader learns what we are from its own question to us, which
        # follows the stream header; a request that overtakes it may go
        # unanswered.
        time.sleep(2.0)
        return session.request(body, timeout=timeout)
    finally:
        session.close()


PRESENT, ENROLLED, REWRITTEN, RESTORED = "present", "enrolled", "rewritten", "restored"
NO_LEADER, NO_ANSWER, REFUSED = "no leader", "no answer", "refused"


def ensure_enrolled(ident: ProductIdentity, entry_xml: str, *,
                    leader: Callable[[], Optional[Tuple[str, str]]] = find_leader,
                    session_factory: Callable[..., Session] = Session) -> str:
    """See that the product has an entry, writing it only if it has none.

    The document is read first. An entry that is already there is left as it
    is, whatever it says: this adds a product, it does not edit one, and it
    never removes anything. The one exception is our own entry when it no
    longer says what we write now, as after a rename or a change of form:
    that entry is ours to correct, and it is sent again whole.
    """
    who = leader()
    if who is None:
        return NO_LEADER
    ip, leader_jid = who
    jid = ident.full_jid()
    document = ask(ident, ip, leader_jid, subscribe_request(), timeout=40,
                   session_factory=session_factory)
    if document is None:
        return NO_ANSWER
    present = enrolled(document, jid)
    if present and not entry_differs(document, jid, entry_xml):
        return PRESENT
    gone = None if present else deleted_revision(document, jid)
    revision = None
    if gone is not None:
        revision = max(highest_revision(document), gone) + 1
        log.warning("%s was deleted from the configuration held by %s at revision %d; sending its "
                    "entry at revision %d", jid, leader_jid, gone, revision)
    elif present:
        stored, written = leaves(own_entry(document, jid)), leaves(entry_xml)
        log.warning("%s is in the configuration held by %s but not as written now; sending its "
                    "entry again. Only stored: %s. Only written: %s", jid, leader_jid,
                    _changed_leaves(stored, written), _changed_leaves(written, stored))
    else:
        log.warning("%s is not in the configuration held by %s; sending its entry", jid, leader_jid)
    reply = ask(ident, ip, leader_jid, insert_request(entry_xml, revision),
                session_factory=session_factory)
    if reply is None:
        return NO_ANSWER
    if "<accepted>1</accepted>" not in reply:
        log.error("the leader did not accept the entry: %s", reply[:400])
        return REFUSED
    if gone is not None:
        return RESTORED
    return REWRITTEN if present else ENROLLED


class Mirror:
    """A copy of the document, read from the leader and read again when the
    leader says it changed, and every so often besides: the leader changes,
    and a notification sent while we were away is not sent again."""

    REFRESH_S = 300.0
    RETRY_S = 60.0
    SETTLE_S = 5.0

    def __init__(self, ident: ProductIdentity, *,
                 leader: Callable[[], Optional[Tuple[str, str]]] = find_leader,
                 session_factory: Callable[..., Session] = Session,
                 on_own_missing: Optional[Callable[[], None]] = None):
        self.ident = ident
        self._leader, self._session_factory = leader, session_factory
        # Told once each time our entry goes from the document.
        self.on_own_missing = on_own_missing
        self.document = ""
        self.held_by = ""
        self._own_state = None
        self._changed = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> "Mirror":
        self._thread = threading.Thread(target=self._run, name="configuration-mirror", daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self._stop.set()
        self._changed.set()

    def changed(self) -> None:
        """The leader says the document changed."""
        self._changed.set()

    def entries(self) -> Dict[str, Dict[str, str]]:
        return entries(self.document)

    def refresh(self) -> bool:
        who = self._leader()
        if who is None:
            log.info("configuration: no product holds it now")
            return False
        ip, leader_jid = who
        reply = ask(self.ident, ip, leader_jid, subscribe_request(), timeout=40,
                    session_factory=self._session_factory)
        if not reply or "<Subscribe>" not in reply:
            log.info("configuration: no answer from %s", leader_jid)
            return False
        self.document, self.held_by = reply, leader_jid
        self._report_own()
        return True

    def _report_own(self) -> None:
        """Say so once when our own entry comes or goes: without it no source
        offers us, and no other product shows our sources."""
        jid = self.ident.full_jid()
        gone = deleted_revision(self.document, jid)
        state = ("present" if enrolled(self.document, jid)
                 else "deleted" if gone is not None else "absent")
        if state == self._own_state:
            return
        self._own_state = state
        if state != "present" and self.on_own_missing is not None:
            self.on_own_missing()
        count = len(entries(self.document))
        if state == "present":
            log.info("configuration held by %s: %d products, ours among them", self.held_by, count)
        elif state == "deleted":
            log.warning("configuration held by %s: %d products; ours was deleted at revision %d",
                        self.held_by, count, gone)
        else:
            log.warning("configuration held by %s: %d products, ours not among them",
                        self.held_by, count)

    def _run(self) -> None:
        while not self._stop.is_set():
            self._changed.clear()
            try:
                ok = self.refresh()
            except Exception as e:                      # noqa: BLE001
                log.warning("configuration: reading it failed: %s", e)
                ok = False
            self._changed.wait(self.REFRESH_S if ok else self.RETRY_S)
            # A change comes as several notifications; one read covers them.
            self._stop.wait(self.SETTLE_S)


__all__ = ["NS", "SERVICE", "Mirror", "entries", "deleted_revision", "beozone_product",
           "beozone_source", "device_entry", "source_entry", "insert_request",
           "subscribe_request", "enrolled", "own_entry", "leaves", "entry_differs", "item", "key",
           "find_leader", "ask", "ensure_enrolled", "PRESENT", "ENROLLED", "REWRITTEN", "RESTORED", "highest_revision",
           "NO_LEADER", "NO_ANSWER", "REFUSED"]
