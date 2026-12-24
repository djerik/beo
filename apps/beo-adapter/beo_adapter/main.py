"""beo-adapter service entry point.

    python -m beo_adapter.main                                  everything from the configuration
    python -m beo_adapter.main --machine bs9000 --ml /dev/ttyUSB0 --beolink
    python -m beo_adapter.main --machine none                   a plain speaker, nothing behind it
    python -m beo_adapter.main --machine bs9000 --ml none       the 9000's product, with no bus attached
    python -m beo_adapter.main --machine none --beolink --listen on --speaker-device plughw:CARD=Headphones,DEV=0
                                                                a speaker other products play to

Everything after the adapter's own options is passed to the facade
(beo.mozart.facade.run), so --name, --ip, --port, --beolink-jid and --beolink-device all work.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys

_OFF = ("none", "no", "off")


def _configure_logging(level: str) -> None:
    from beo.mozart import facade
    handlers = [logging.StreamHandler()]
    try:
        handlers.append(logging.FileHandler(facade.LOG_PATH, encoding="utf-8"))
    except OSError as e:
        print("no file log at %s: %s" % (facade.LOG_PATH, e), file=sys.stderr)
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO),
                        format="%(asctime)s %(levelname).1s %(name)s %(message)s", handlers=handlers)


def _backend_off() -> bool:
    return os.environ.get("BEO_BACKEND", "").strip().lower() in _OFF


def _default_machine() -> str:
    """Which classic product is behind this one, according to the configuration.

    BEO_MACHINE names it. A configuration written before that setting existed
    has only BEO_BACKEND, and the only machine there was then is a BeoSound
    9000, so that is what a missing BEO_MACHINE means on a bus.
    """
    from .icons import configured_machine
    return configured_machine(os.environ)


def _default_ml_interface() -> str:
    """Which MasterLink interface is on the Pi: mdt1 unless the configuration
    says otherwise, as every configuration from before the setting existed
    was written for one."""
    return os.environ.get("BEO_ML_INTERFACE", "").strip().lower() or "mdt1"


def _default_ml_port() -> str:
    """Where the bus is, according to the installed configuration. A v1 is a
    USB serial port; a v2 sits on the Pi's own UART."""
    if _backend_off():
        return "none"
    return os.environ.get("BEO_ML_PORT") or ("/dev/serial0" if _default_ml_interface() == "mdt2" else "/dev/ttyUSB0")


def _default_log_level() -> str:
    return os.environ.get("BEO_LOG_LEVEL") or "INFO"


def _settings_from_environment(rest):
    """Fill in what the configuration says, without overriding the command line.

    The service is started with no arguments at all: everything comes from
    /etc/beo/product.env, so the unit file is the same on every installation.
    A human running it by hand can still say anything and be obeyed.
    """
    out = list(rest)
    name = os.environ.get("BEO_NAME", "").strip()
    if name and not any(a == "--name" or a.startswith("--name=") for a in out):
        out += ["--name", name]
    capture = os.environ.get("BEO_CAPTURE_DEVICE", "").strip()
    if capture and not any(a == "--beolink-device" or a.startswith("--beolink-device=") for a in out):
        out += ["--beolink-device", capture]
    if os.environ.get("BEO_BEOLINK", "").strip() in ("1", "true", "yes", "on"):
        if "--beolink" not in out:
            out.append("--beolink")
    return out


def _save_name(name: str) -> bool:
    """Keep a name the app gives the product, held to what the product's page
    accepts, so the next start announces it."""
    from . import admin
    try:
        changes = admin.changes_for({"BEO_NAME": name})
        if changes:
            admin.write_env(changes)
    except (ValueError, OSError) as e:
        logging.getLogger("beo-adapter").warning("the name %r is not kept: %s", name, e)
        return False
    return True


def offered_sources(machine, own_set) -> tuple:
    """What the other products are offered: the machine's sources, or a
    networked product's own, with the product's own under their names."""
    from . import own_sources
    from .machines import sources_for
    mine = {d.key: d for d in own_sources.descriptors(own_set)}
    return tuple(mine.pop(s.key, s) for s in sources_for(machine)) + tuple(mine.values())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--machine", default=_default_machine(),
                    help="the classic product behind this one (BEO_MACHINE in the "
                         "configuration): bs9000, another of beo_adapter.machines.MACHINES, "
                         "or none for a plain speaker. It decides both how the bus is "
                         "spoken to and what the app draws")
    ap.add_argument("--beside", default=os.environ.get("BEO_BESIDE", ""),
                    help="what else is on the bus (BEO_BESIDE in the configuration), comma "
                         "by comma: beovision, a television as the video master, whose "
                         "sources the product shows too; linkroom, a link room")
    ap.add_argument("--ml", default=_default_ml_port(),
                    help="MasterLink serial port (BEO_ML_PORT in the configuration; MDT v1: "
                         "/dev/ttyUSB0, v2: /dev/serial0). 'none' = no bus attached: the "
                         "machine's product is shown, and commands go nowhere")
    ap.add_argument("--ml-interface", default=_default_ml_interface(),
                    help="which MasterLink interface is on the port (BEO_ML_INTERFACE in the "
                         "configuration): mdt1, a MasterDataTool v1 on USB, or mdt2, a "
                         "MasterDataTool v2 on the Pi's own UART. The v2 has not been tried")
    ap.add_argument("--no-source-center", action="store_true",
                    help="do not act as ML SourceCenter (N.RADIO / N.MUSIC into the machine)")
    ap.add_argument("--no-discovery", action="store_true",
                    help="do not look for other products on the network. Without "
                         "discovery there is nobody to expand to, so this is for "
                         "testing the product itself in isolation")
    ap.add_argument("--listen", default=os.environ.get("BEO_LISTEN", ""),
                    help="let other products play to this one (BEO_LISTEN in the "
                         "configuration): on, or the addresses of products to hold a "
                         "session open to, comma separated. Needs --beolink. With a "
                         "machine behind the product the stream is played into it, and "
                         "with an output of the product's own it is played there")
    ap.add_argument("--enrol", action=argparse.BooleanOptionalAction, default=None,
                    help="add this product to the configuration the network's products "
                         "share, if it is not in it (BEO_ENROL in the configuration). "
                         "Sources play only to products that are, so a product that "
                         "listens does it unless told not to")
    ap.add_argument("--playback-device", default=os.environ.get("BEO_PLAYBACK_DEVICE", "hw:0,0"),
                    help="the sound card output that feeds the machine "
                         "(BEO_PLAYBACK_DEVICE in the configuration)")
    ap.add_argument("--speaker-device", default=os.environ.get("BEO_SPEAKER_DEVICE", "").strip(),
                    help="a sound card output of the product's own, played to a speaker "
                         "directly (BEO_SPEAKER_DEVICE in the configuration), such as "
                         "plughw:CARD=Headphones,DEV=0, or a Bluetooth speaker as "
                         "bluealsa:DEV=<address>,PROFILE=a2dp. What other products play to "
                         "this one comes out there, beside the machine or with none. Needs --listen")
    ap.add_argument("--speaker-mixer", default=os.environ.get("BEO_SPEAKER_MIXER", "").strip(),
                    help="the mixer control that sets the level of that output "
                         "(BEO_SPEAKER_MIXER in the configuration). Left out, it is the "
                         "card's playback volume with the widest range")
    ap.add_argument("--speaker-latency-ms", type=int,
                    default=int(os.environ.get("BEO_SPEAKER_LATENCY_MS", "").strip() or 0),
                    help="how long that output takes to be heard, so that it plays in step "
                         "with the other products (BEO_SPEAKER_LATENCY_MS in the "
                         "configuration). Left out, 60 for a card and 250 for Bluetooth")
    ap.add_argument("--remote", default=os.environ.get("BEO_REMOTE", "on"),
                    help="take the buttons of a Beoremote One paired with the Pi over "
                         "Bluetooth (BEO_REMOTE in the configuration): on or off")
    ap.add_argument("--web", default=os.environ.get("BEO_WEB", "on"),
                    help="the product's page at /web/, with its sound for a browser "
                         "(BEO_WEB in the configuration): on or off")
    ap.add_argument("--web-format", default=os.environ.get("BEO_WEB_FORMAT", "aac").strip().lower(),
                    help="what the sound is sent to a browser as (BEO_WEB_FORMAT): aac or mp3")
    ap.add_argument("--web-bitrate", default=os.environ.get("BEO_WEB_BITRATE", "256k").strip(),
                    help="its bitrate (BEO_WEB_BITRATE), as ffmpeg writes it: 256k")
    ap.add_argument("--log-level", default=_default_log_level())
    ap.add_argument("--product", default=os.environ.get("BEO_PRODUCT", ""),
                    help="which Mozart product the app should see (BEO_PRODUCT in the "
                         "configuration). beolab-8 is the verified one; see "
                         "beo.mozart.profile.MOZART_TYPES for the rest")
    ap.add_argument("--ml-icon", default=os.environ.get("BEO_ML_ICON", ""),
                    help="the classic product other products draw for this one "
                         "(BEO_ML_ICON in the configuration): bs9000, bc2, bs5, bs4, "
                         "bs3000, or none. Left empty, the machine's own")
    a, rest = ap.parse_known_args(argv)
    if a.enrol is None:
        from .admin import enrol_on
        a.enrol = enrol_on(os.environ.get("BEO_ENROL", ""), a.listen)

    _configure_logging(a.log_level)
    log = logging.getLogger("beo-adapter")

    from beo.mozart import facade
    from beo.mozart.profile import mozart_type
    from .machines import LINK_ROOM, NoMachine, on_the_bus, profile_for, sources_for
    from .ml_bridge import INTERFACES
    from .icons import icon_for

    try:
        machine, alone = on_the_bus(a.machine, a.beside)
        mozart = mozart_type(a.product)
        icon = icon_for(a.ml_icon, a.machine)
        if a.ml_interface not in INTERFACES:
            raise ValueError("no MasterLink interface called %r; one of %s" % (a.ml_interface, ", ".join(INTERFACES)))
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2

    if machine is not None:
        # A hand-written line the product cannot read leaves the machine's
        # own choice, rather than a product that does not start.
        try:
            machine = machine.configured(os.environ.get("BEO_SOURCES", ""))
        except ValueError as e:
            print("BEO_SOURCES ignored: %s" % e, file=sys.stderr)

    # The product puts N.MUSIC and N.RADIO on the bus itself unless another
    # does: then they are the machine's sources, as any other.
    from .admin import parse_inputs, source_center_on
    source_center = (not a.no_source_center
                     and source_center_on(os.environ.get("BEO_SOURCE_CENTER", "")))
    if machine is not None:
        machine = machine.with_source_center(source_center)
        # The input a source's sound comes in on, where it is not the usual one.
        from . import streaming
        by_name = {s.name.upper(): s.key for s in machine.offered}
        by_name.update({s.key.upper(): s.key for s in machine.offered})
        for label, device in parse_inputs(os.environ.get("BEO_SOURCE_INPUTS", "")).items():
            if label in by_name:
                streaming.SOURCE_INPUTS[by_name[label]] = device
            else:
                log.warning("BEO_SOURCE_INPUTS: there is no source called %s", label)
        for slot, device in streaming.SOURCE_INPUTS.items():
            log.info("the sound of %s is taken from %s", slot, device)

    datalink = None
    if machine is not None and machine.wire == "dl86":
        # A music system on Datalink: the wire is the machine's, and its sound
        # comes in on the socket's pins unless a source is said to come elsewhere.
        from . import streaming
        from .datalink import DL86, open_datalink
        from .switches import card_of, card_switches, datalink_input
        datalink = open_datalink(DL86, a.ml_interface)
        backend = machine.bridge(a.ml, datalink=datalink)
        backend.start()
        card = os.environ.get("BEO_CAPTURE_DEVICE", "").split("|")[0].strip() or "hw:0,0"
        socket = datalink_input(card, "system", card_switches(card_of(card)))
        for s in machine.offered:
            streaming.SOURCE_INPUTS.setdefault(s.key, socket)
        log.info("the music system's sound is taken from %s", socket)
    elif machine is None or a.ml.strip().lower() in _OFF:
        backend = NoMachine()
    elif not os.path.exists(a.ml):
        # Left to the serial library, this is a traceback that names neither
        # the setting nor the way out.
        log.error("there is no MasterLink interface at %s. Name the right port in "
                  "BEO_ML_PORT in /etc/beo/product.env, or set BEO_BACKEND=none to run "
                  "with no bus, then restart the service%s", a.ml,
                  ". A MasterDataTool v2 is on /dev/serial0 once the Pi's UART is turned on "
                  "in its start-up file" if a.ml_interface == "mdt2" else "")
        return 1
    else:
        backend = machine.bridge(a.ml, interface=a.ml_interface, source_center=source_center)
        backend.start()

    # Datalink: a record player or a music system on the interface's own socket.
    wire = os.environ.get("BEO_DATALINK", "").strip().lower()
    if datalink is None and wire in ("beogram", "system"):
        from .datalink import DL80, DL86, open_datalink
        from beo.masterlink.mdt2 import Mdt2Transport
        transport = getattr(getattr(backend, "bus", None), "transport", None)
        try:
            datalink = open_datalink(DL80 if wire == "beogram" else DL86, a.ml_interface,
                                     transport if isinstance(transport, Mdt2Transport) else None)
        except Exception as e:      # noqa: BLE001
            log.error("Datalink could not be opened: %s", e)

    # The product's own sources, Line-In and Radio, in front of the machine.
    from . import own_sources, streaming
    own_set = own_sources.read_own()
    stations = None
    if own_set:
        if own_sources.RADIO in own_set:
            from .radio import Stations
            stations = Stations()
            streaming.SOURCE_INPUTS[own_sources.RADIO] = lambda: "radio:" + stations.url()
        if own_sources.LINEIN in own_set:
            streaming.SOURCE_INPUTS[own_sources.LINEIN] = own_set[own_sources.LINEIN].input
        backend = own_sources.OwnSources(backend, own_set, stations=stations,
                                         playback_device=a.playback_device,
                                         aux_device=os.environ.get("BEO_AUX_DEVICE", "").strip(),
                                         datalink=datalink)
        streaming.ON_RADIO_TITLE = backend.radio_title
        center = getattr(backend.inner, "source_center", None)
        if center is not None:
            center.on_key.append(backend.bus_key)

    def stop(*_):
        try:
            facade.shutdown_mdns()          # the goodbye the app waits for
            close = getattr(backend, "close", None)
            if close is not None:
                close()
        finally:
            os._exit(0)
    signal.signal(signal.SIGTERM, stop)

    # The machine decides the profile. A product with nothing behind it is a
    # plain speaker, because a disc player in the app with no discs to play is
    # a promise nothing can keep.
    profile = profile_for(machine, mozart)
    profile.proxy_masterlink_type = icon.wire if icon is not None else ""
    profile.plain_sources = tuple(profile.plain_sources) + own_sources.plain_sources(own_set)

    # What the other products are told the product is, and the remote keys
    # its sources are listed with, where the configuration says otherwise.
    from .admin import (DISC_LABELS, ZONE_SOURCES, chosen, networklink_identity,
                        said_on)
    from beo.networklink.sources import give_slot_keys
    nl_type, nl_item, nl_product_type, nl_jid_too = networklink_identity(dict(os.environ))
    facade.set_networklink_identity(nl_type, nl_item, nl_product_type, nl_jid_too)
    give_slot_keys(said_on(os.environ.get("BEO_REMOTE_KEYS")))
    facade.set_name_saver(_save_name)
    facade.ZONE_SOURCES = chosen(dict(os.environ), "BEO_ZONE_SOURCES", ZONE_SOURCES)
    facade.DISC_LABEL = chosen(dict(os.environ), "BEO_DISC_LABEL", DISC_LABELS)
    facade.SOURCE_NAMES = dict(machine.names) if machine is not None else {}
    import threading
    from .admin import check_tools, version
    log.info("version: %s", version())
    # In a thread of its own: a tool that hangs must not hold up the start.
    threading.Thread(target=check_tools, name="tools", daemon=True).start()
    log.info("product: %s (type %s%s)", mozart.display_name, mozart.type_number,
             "" if mozart.verified else ", not verified against the app")
    if nl_type and nl_jid_too:
        log.warning("other products are told it is %s.%s (%s); the app cannot show it in a "
                    "group while that differs from what the app sees",
                    nl_type, nl_item, nl_product_type)
    elif nl_type:
        log.warning("other products are told it is %s.%s (%s) under the app's own jid",
                    nl_type, nl_item, nl_product_type)
    log.info("behind it: %s%s%s", machine.description if machine else "nothing, a plain speaker",
             "" if machine is None or machine.verified else ", not verified on the machine",
             "" if machine is None or not isinstance(getattr(backend, "inner", backend), NoMachine)
             else ", no bus attached")
    for other in machine.others if machine is not None else ():
        log.info("beside it: %s%s", other.description,
                 ", left to the master it listens to" if other.role == LINK_ROOM
                 else ", its sources shown too, not verified on one")
    for line in own_sources.summary(own_set):
        log.info("own source: %s", line)
    for room in alone:
        log.warning("%s with no master on the bus: this product is not a master, so the "
                    "link room has nothing to play from it", room.description)
    if machine is not None:
        by_key = {s.key: s for s in machine.offered}
        log.info("the app is shown %s", "the discs" if machine.shows_discs
                 else "the machine's sources as a menu")
        log.info("sources shown: %s", ", ".join(
            by_key[k].name + ("" if machine.name_of(k) is None else " as %r" % machine.name_of(k))
            + ("" if by_key[k].measured else " (its code not seen from a machine)")
            for k in machine.slots))
    log.info("icon for other products: %s", "none" if icon is None else "%s (%s%s)" % (
        icon.label, icon.wire, "" if icon.verified else ", not read off a converter"))

    # Who else is on the network, found the way a real product finds it: by
    # listening, from now until the process ends. There is no list to maintain
    # and no file to edit, so a speaker switched on this evening is offered
    # without anyone touching the install.
    directory = None
    if not a.no_discovery:
        from beo.networklink.discovery import PeerDirectory
        # The profile reaches the facade only when it runs, so the jid is
        # worked out here the way the facade will.
        jid_type, jid_item = ((nl_type, nl_item) if nl_type and nl_jid_too
                              else (profile.type_number, profile.item_number))
        own = "%s.%s.%s" % (jid_type, jid_item, facade.SERIAL)
        directory = PeerDirectory(exclude_jid=own).start()
        facade.set_peers_provider(directory.peers)

    def stop_discovery():
        if directory is not None:
            directory.close()

    # Sound between products is handed in here, not built by the facade.
    # Without the factory every expand answers and no sound goes anywhere.
    from .streaming import BeolinkOut
    from .listening import BeolinkIn, from_configuration

    # The listening side presents the same identity as the streaming side, so
    # it is built from it, at the moment the facade has settled who we are.
    dial = from_configuration(a.listen)

    speaker = None
    if a.speaker_device and dial is None:
        log.warning("an output of the product's own is configured (%s) and listening is "
                    "not, so nothing will be played on it", a.speaker_device)
    elif a.speaker_device:
        from .speaker import Speaker
        speaker = Speaker(a.speaker_device, profile.volume_maximum, a.speaker_mixer,
                          a.speaker_latency_ms)
        facade.set_volume_listener(speaker.volume)
        log.info("own output: %s", a.speaker_device)

    # The page in a browser, and the product's sound for it. The page is
    # there from the start; the sound only once the BeoLink side has built
    # the capture, and silence until then.
    web = None
    if a.web.strip().lower() not in _OFF + ("0", "false"):
        from .web import WebStream
        try:
            web = WebStream(codec=a.web_format, bitrate=a.web_bitrate)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        if machine is not None:
            web.on_machine = facade.request_ml_audio
        facade.serve("/web", web.serve)
        from .recognition import Covers
        web.covers = Covers(on_kept=facade.cover_kept)
        web.stations = stations
        web.datalink = datalink
        facade.cover_address = lambda url: web.covers.address(url, facade.own_address)
        log.info("web page at /web/, sound sent as %s %s", a.web_format, a.web_bitrate)

    # A Beoremote One is looked for whether or not one is paired yet: it may
    # be paired later, and costs nothing while it is not there.
    if a.remote.strip().lower() not in _OFF + ("0", "false"):
        from .remote import Remote, RemoteInput
        from .remote_service import AppApi, Pairing, ProductService, ProductValues
        RemoteInput(Remote(facade)).start()
        # The service a remote looks for on a product before it takes it.
        values = ProductValues(facade.source_choices, choose=facade.activate_source)
        ProductService(values, alias=lambda: facade.FRIENDLY).start()
        pairing = Pairing()
        api = AppApi(pairing, changed=lambda: facade.notifier.send(
            "WebSocketEventNotification", {"value": "remoteControlDevices", "code": ""}))
        facade.serve("/api/v1/setup/remotes", api.remotes)
        facade.serve("/api/v1/setup/bluetooth/visibility", api.visibility)
        if web is not None:
            web.remotes = api

    # What the other products are offered: the machine's sources, or a
    # networked product's own, with the product's own under their names.
    offered = offered_sources(machine, own_set)

    def beolink_out(*args, **kw):
        out = BeolinkOut(*args, sources=offered, **kw)
        if isinstance(backend, own_sources.OwnSources):
            backend.capture = out.capture
        if directory is not None:
            out.is_mozart = directory.is_mozart
        if web is not None:
            web.machine = out.capture
            if out.tone:
                from beo.networklink.audio import Fanout, ToneSource
                web.machine = Fanout(ToneSource(out.fmt, 440.0, 0.2), paced=False)
        if dial is not None:
            host = facade.HOSTNAME.rstrip(".")
            # The network's own time, when the clock follows it: the stamp the
            # stream clock adds for sending is taken off again.
            clock = out.role.clock
            lead = getattr(clock, "lead_ns", None)
            now_ns = (lambda: clock.now_ns() - lead) if lead is not None else None
            listening = BeolinkIn(out.ident, out.role.catalog, dial=dial, source=out,
                                  host=host[:-len(".local")], machine=backend,
                                  device=a.playback_device, speaker=speaker,
                                  web=web, now_ns=now_ns,
                                  enrol=a.enrol,
                                  wireless=facade.OUR_TRANSPORT == "wireless").start()
            facade.set_beolink_in(listening)
            facade.set_system_products_provider(listening.system_products)
            if web is not None:
                web.listening = listening
        return out

    try:
        facade.run(_settings_from_environment(rest), ml_backend=backend, profile=profile,
                   beolink_out_factory=beolink_out)
    finally:
        stop_discovery()
    return 0


if __name__ == "__main__":
    sys.exit(main())
