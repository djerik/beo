"""The machine decides both the bus side and what the app is shown."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest                                                        # noqa: E402

from beo.mozart.profile import ProductProfile, mozart_type           # noqa: E402
from beo_adapter import main as adapter_main                         # noqa: E402
from beo.networklink.sources import Catalog, STANDARD_SOURCES        # noqa: E402
from beo.product.identity import ProductIdentity                     # noqa: E402
from beo_adapter.machines import (LINK_ROOM, MACHINES, VIDEO, NoMachine,  # noqa: E402
                                  machine_named, on_the_bus, profile_for, sources_for)

JID = "3150.1454530.99000100@products.bang-olufsen.com"


def discs(profile):
    return [uri for uri, _label, _kind in profile.source_entries(JID)
            if uri.startswith("classicsAdapter://")]


def test_no_machine_is_a_plain_speaker():
    """Nothing behind the product means nothing to browse.

    A product with no machine that still offers six discs shows the app a disc
    player whose every disc does nothing.
    """
    assert machine_named("none") is None
    profile = profile_for(None, mozart_type("beolab-8"))
    assert type(profile) is ProductProfile
    assert discs(profile) == []
    assert profile.content_items() == {}
    assert "/api/v1/classics-adapter" not in profile.extra_routes("00:00:5E:00:53:01")


def test_bs9000_brings_its_own_product():
    machine = machine_named("bs9000")
    assert machine is MACHINES["bs9000"]
    profile = profile_for(machine, mozart_type("beolab-8"))
    assert len(discs(profile)) == 6
    assert "/api/v1/classics-adapter" in profile.extra_routes("00:00:5E:00:53:01")


def test_bs9000_is_spoken_to_through_the_bridge_every_machine_shares():
    from beo.masterlink.bus import MlTransport
    from beo.masterlink.profiles import BS9000
    from beo_adapter.ml_bridge import MlBridge
    bridge = machine_named("bs9000").bridge("/dev/null", transport=MlTransport(), source_center=False)
    assert type(bridge) is MlBridge and bridge.profile == BS9000


def test_every_machine_is_a_profile_and_only_the_9000_is_verified():
    from beo.masterlink.profiles import PROFILES
    assert set(MACHINES) == set(PROFILES)
    for key, machine in MACHINES.items():
        assert machine.verified == PROFILES[key].verified
        # only a machine with discs to choose between is shown them
        assert len(discs(profile_for(machine, mozart_type("beolab-8")))) == (6 if key == "bs9000" else 0)
    assert [k for k, m in MACHINES.items() if m.verified] == ["bs9000"]
    assert [k for k, p in PROFILES.items() if p.discs is not None] == ["bs9000"]


def test_the_machine_decides_what_other_products_are_offered():
    """A listener is shown the catalogue it is attached with, so a 9000 that
    lists streaming services offers what it cannot play."""
    assert [(s.key, s.source_type, s.category) for s in sources_for(machine_named("bs9000"))] == [
        ("CD", "CD", "MUSIC"), ("RADIO", "RADIO", "RADIO")]
    xml = Catalog(sources_for(machine_named("bs9000"))).contact_info_xml(
        ProductIdentity.from_jid(JID, "Synthetic 9000", "00:00:5E:00:53:01"))
    assert xml.count("<uniqueSourceId>") == 2
    assert "<identifier>RADIO</identifier>" in xml and "<identifier>CD</identifier>" in xml
    assert sources_for(None) is STANDARD_SOURCES


def test_the_sources_are_said_once_by_the_music_system(monkeypatch):
    """The catalogue and the app's menu are read from the music system's
    sources, so a machine without a radio offers none in either."""
    from dataclasses import replace
    from beo.masterlink import profiles
    from beo.mozart.profile import REMOTE_ROOT_ID
    from beo_adapter.classics_adapter_profile import MENU_ITEMS
    machine = machine_named("bs4")
    cd_id, radio_id = MENU_ITEMS["CD"][0], MENU_ITEMS["RADIO"][0]

    def menu():
        return profile_for(machine, mozart_type("beolab-8")).remote_items({})
    assert [s.key for s in machine.sources] == [s.key for s in profiles.BS4.sources]
    assert menu()[REMOTE_ROOT_ID]["firstChildMenuItemId"] == cd_id
    assert menu()[cd_id]["nextSiblingMenuItemId"] == radio_id

    cd_only = replace(profiles.BS4, sources=profiles.BS4.sources[:1])
    monkeypatch.setitem(profiles.PROFILES, "bs4", cd_only)
    assert [s.key for s in machine.sources] == ["CD"]
    assert radio_id not in menu()
    assert "nextSiblingMenuItemId" not in menu()[cd_id]


def test_the_machine_keeps_the_chosen_mozart_type():
    """BEO_PRODUCT and BEO_MACHINE are independent: one is what the app draws
    around the product, the other what the product contains."""
    profile = profile_for(machine_named("bs9000"), mozart_type("beolab-28"))
    assert profile.type_number == mozart_type("beolab-28").type_number
    assert len(discs(profile)) == 6


def test_unknown_machine_is_refused_by_name():
    with pytest.raises(ValueError) as e:
        machine_named("bs4000")
    assert "bs9000" in str(e.value)


@pytest.mark.parametrize("env, machine, port, interface", [
    # a configuration from before BEO_MACHINE existed: a bus means a 9000
    ({"BEO_BACKEND": "masterlink", "BEO_ML_PORT": "/dev/ttyUSB1"}, "bs9000", "/dev/ttyUSB1", "mdt1"),
    ({"BEO_BACKEND": "none"}, "none", "none", "mdt1"),
    ({}, "bs9000", "/dev/ttyUSB0", "mdt1"),
    # the machine's product with no bus attached, for trying the app side alone
    ({"BEO_BACKEND": "none", "BEO_MACHINE": "bs9000"}, "bs9000", "none", "mdt1"),
    ({"BEO_BACKEND": "masterlink", "BEO_MACHINE": "none"}, "none", "/dev/ttyUSB0", "mdt1"),
    # a v2 sits on the Pi's own UART, unless the port is named
    ({"BEO_ML_INTERFACE": "mdt2"}, "bs9000", "/dev/serial0", "mdt2"),
    ({"BEO_ML_INTERFACE": "MDT2", "BEO_ML_PORT": "/dev/ttyAMA0"}, "bs9000", "/dev/ttyAMA0", "mdt2"),
])
def test_defaults_come_from_the_configuration(monkeypatch, env, machine, port, interface):
    for key in ("BEO_BACKEND", "BEO_MACHINE", "BEO_ML_PORT", "BEO_ML_INTERFACE"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert adapter_main._default_machine() == machine
    assert adapter_main._default_ml_port() == port
    assert adapter_main._default_ml_interface() == interface


def test_the_interface_picks_the_transport():
    from beo.masterlink.bus import SerialTransport
    from beo.masterlink.mdt2 import Mdt2Transport
    from beo_adapter.ml_bridge import make_transport
    assert isinstance(make_transport("mdt1", "/dev/ttyUSB0"), SerialTransport)
    v2 = make_transport("mdt2", "/dev/serial0")
    assert isinstance(v2, Mdt2Transport) and v2.port == "/dev/serial0"
    with pytest.raises(ValueError) as e:
        make_transport("mdt3", "/dev/serial0")
    assert "mdt1, mdt2" in str(e.value)


def test_log_level_reads_the_name_the_installer_writes(monkeypatch):
    monkeypatch.setenv("BEO_LOG_LEVEL", "DEBUG")
    assert adapter_main._default_log_level() == "DEBUG"


def test_no_machine_takes_every_command_and_plays_nothing():
    backend = NoMachine()
    backend.press("play")
    backend.select_disc(3)
    backend.goto_track(2)
    assert backend.request_audio() is False


def test_with_no_machine_the_product_steps_the_track_itself(monkeypatch):
    """Nothing answers a skip key, so the track the app is shown moves on here."""
    from beo.mozart import facade
    monkeypatch.setattr(facade, "_ml", NoMachine())
    monkeypatch.setitem(facade._active, "track", 1)
    monkeypatch.setitem(facade._active, "state", "started")
    assert facade.playback_command("skip") == 200
    assert facade._active["track"] == 2
    assert facade.playback_command("prev") == 200
    assert facade._active["track"] == 1


def test_the_capture_card_comes_from_the_configuration_unless_said_by_hand(monkeypatch):
    for name in ("BEO_NAME", "BEO_BEOLINK"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BEO_CAPTURE_DEVICE", "hw:CARD=adc,DEV=0")
    assert adapter_main._settings_from_environment([]) == ["--beolink-device", "hw:CARD=adc,DEV=0"]
    by_hand = ["--beolink-device", "hw:9,9"]
    assert adapter_main._settings_from_environment(by_hand) == by_hand


def test_the_version_is_what_the_installer_wrote_down(monkeypatch, tmp_path):
    written = tmp_path / "version"
    monkeypatch.setenv("BEO_VERSION_FILE", str(written))
    from beo_adapter.admin import version
    assert version() == "unknown"
    written.write_text("v1.2-3-gabc1234\n", encoding="utf-8")
    assert version() == "v1.2-3-gabc1234"


def test_a_source_switched_off_is_gone_from_the_app_and_the_other_products():
    machine = MACHINES["bs9000"].configured("-radio")
    assert machine.slots == ("CD",)
    assert [s.key for s in sources_for(machine)] == ["CD"]
    assert [p.slot for p in profile_for(machine).plain_sources] == []
    assert [p.slot for p in profile_for(MACHINES["bs9000"]).plain_sources] == ["RADIO"]


def test_a_9000_without_cd_is_shown_its_sources_as_a_menu():
    machine = MACHINES["bs9000"].configured("-CD")
    assert machine.slots == ("RADIO",) and not machine.shows_discs
    profile = profile_for(machine)
    assert discs(profile) == [] and [p.slot for p in profile.plain_sources] == ["RADIO"]
    assert profile.item_number != profile_for(MACHINES["bs9000"]).item_number
    assert machine.bus_profile.main.key == "RADIO"


def test_not_every_source_can_be_switched_off():
    with pytest.raises(ValueError):
        MACHINES["bs9000"].configured("-CD,-RADIO")


def test_a_source_switched_on_and_named_reaches_the_app_the_bus_and_the_other_products():
    machine = MACHINES["bs9000"].configured("+A.AUX, A.AUX=Record player, CD=Beosound 9000")
    assert [s.key for s in machine.offered] == ["CD", "RADIO", "AUX_A", "A_MEM", "N_RADIO", "N_MUSIC"]
    assert machine.slots == ("CD", "RADIO", "AUX_A")
    assert [(s.key, s.name) for s in sources_for(machine)] == [
        ("CD", "Beosound 9000"), ("RADIO", "RADIO"), ("AUX_A", "Record player")]
    assert [(p.slot, p.name) for p in profile_for(machine).plain_sources] == [
        ("RADIO", "Radio"), ("AUX_A", "Record player")]
    assert machine.bus_profile.source_coded(0x97).key == "AUX_A"
    assert MACHINES["bs9000"].bus_profile.source_coded(0x97) is None


def test_an_unknown_source_in_the_setting_is_refused():
    with pytest.raises(ValueError):
        MACHINES["bs9000"].configured("+PHONO")

def test_a_television_beside_the_machine_adds_its_own_source_and_offers_the_rest():
    machine, alone = on_the_bus("bs9000", "beovision")
    assert alone == () and [m.role for m in machine.others] == [VIDEO]
    assert machine.slots == ("CD", "RADIO", "TV") and machine.shows_discs
    tv = machine.bus_profile.source("TV")
    assert (tv.code, tv.select, tv.address, tv.dest) == (0x0B, 0x80, 0xC0, 0x00)
    assert [(p.slot, p.name) for p in profile_for(machine).plain_sources] == [
        ("RADIO", "Radio"), ("TV", "TV")]
    assert [s.source_type for s in sources_for(machine.configured("+DTV"))] == [
        "CD", "RADIO", "TV", "SAT"]


def test_a_television_alone_is_the_machine_and_is_shown_as_a_menu():
    machine, _ = on_the_bus("none", "beovision")
    assert machine.key == "beovision" and not machine.shows_discs
    assert machine.bus_profile.main.key == "TV"
    assert [p.slot for p in profile_for(machine).plain_sources] == ["TV"]


def test_a_link_room_is_known_but_adds_nothing_and_alone_has_no_master():
    machine, alone = on_the_bus("bs9000", "linkroom")
    assert [m.role for m in machine.others] == [LINK_ROOM]
    assert machine.slots == ("CD", "RADIO")
    nothing, alone = on_the_bus("none", "linkroom")
    assert nothing is None and [m.key for m in alone] == ["linkroom"]
    # the name it had before is still read
    assert [m.key for m in on_the_bus("none", "beolab3500")[1]] == ["linkroom"]


def test_another_source_center_s_sources_are_the_machine_s_when_the_product_is_not_one():
    machine = MACHINES["bs9000"].configured("+N.RADIO,N.MUSIC=BeoSound 5,+N.MUSIC")
    assert machine.slots == ("CD", "RADIO", "N_RADIO", "N_MUSIC")
    assert machine.with_source_center(False) is machine
    assert machine.bus_profile.source_coded(0xA1).key == "N_RADIO"
    assert [(s.key, s.name) for s in sources_for(machine)][-1] == ("N_MUSIC", "BeoSound 5")
    assert [p.slot for p in profile_for(machine).plain_sources] == ["RADIO", "N_RADIO", "N_MUSIC"]
    ours = machine.with_source_center(True)
    assert ours.slots == ("CD", "RADIO")
    assert ours.bus_profile.source_coded(0xA1) is None


def test_a_bus_has_one_master_of_a_kind():
    for main, beside in (("beovision", "beovision"), ("bs9000", "bs3000"), ("bs9000", "tv")):
        with pytest.raises(ValueError):
            on_the_bus(main, beside)
