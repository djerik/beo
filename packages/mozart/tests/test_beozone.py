"""The BeoZone surface other products read and write: the real volume, and
the transport a listener sends to its source."""
import json
import types

import pytest

from beo.mozart import facade

from beo.mozart import beozone


@pytest.fixture
def volume(monkeypatch):
    monkeypatch.setattr(facade, "_volume", {"level": 27, "maximum": 70, "default": 20, "muted": False})
    monkeypatch.setattr(facade, "_ml", None)
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: None)
    return facade._volume


def write(path, body, verb="PUT "):
    h = object.__new__(facade.Handler)
    h.path = path
    h._read_body = lambda: json.dumps(body).encode()
    sent = []
    h._send = lambda obj, code=200: sent.append(code)
    h._write_like(verb)
    return sent[-1]


def test_volume_is_the_products_own(volume):
    assert beozone.LEGACY_ROUTES["/BeoZone/Zone/Sound/Volume"]() == {
        "volume": {"speaker": {"level": 27, "muted": False, "range": {"minimum": 0, "maximum": 70}}}}
    level = facade.GET_ROUTES[beozone.BEOZONE_SPEAKER + "/Level"]()
    assert level["level"] == 27 and level["_capabilities"] == {"editable": ["level"]}


def test_speaker_put_moves_the_volume(volume):
    assert write(beozone.BEOZONE_SPEAKER + "/Level", {"level": 35}) == 204
    assert volume["level"] == 35
    assert write(beozone.BEOZONE_SPEAKER, {"speaker": {"muted": True}}, "POST") == 204
    assert volume["muted"] is True


def test_speaker_put_without_a_value_is_refused(volume):
    assert write(beozone.BEOZONE_SPEAKER + "/Level", {"level": True}) == 400
    assert volume["level"] == 27


def test_stream_runs_the_transport(monkeypatch):
    asked = []
    monkeypatch.setattr(facade, "playback_command", lambda c: asked.append(c) or 200)
    assert write("/BeoZone/Zone/Stream/Forward", {}, "POST") == 204
    assert write("/BeoZone/Zone/Stream/Rewind", {}, "POST") == 404
    assert asked == ["skip"]


@pytest.fixture
def zone(monkeypatch):
    done = []
    monkeypatch.setattr(facade, "CD_COUNT", 6)
    monkeypatch.setattr(facade, "nl_jid", lambda: "1790.1179011.1@products.bang-olufsen.com")
    monkeypatch.setattr(facade, "resume_discs", lambda: done.append("discs"))
    monkeypatch.setattr(facade, "go_standby", lambda: done.append("standby"))
    monkeypatch.setattr(facade, "expand_to", lambda jid: done.append(("expand", jid)) or jid != "gone")
    monkeypatch.setattr(facade, "unexpand", lambda jid: done.append(("unexpand", jid)))
    return done


def test_choosing_our_source_resumes_the_discs(zone):
    ours = {"primaryExperience": {"source": {"id": "CD:1790.1179011.1@products.bang-olufsen.com"}}}
    assert write("/BeoZone/Zone/ActiveSources/", ours, "POST") == 200
    other = {"primaryExperience": {"source": {"id": "RADIO:1790.1179011.1@products.bang-olufsen.com"}}}
    assert write("/BeoZone/Zone/ActiveSources", other, "POST") == 404
    assert zone == ["discs"]


def test_listeners_come_and_go_through_the_experience(zone):
    path = "/BeoZone/Zone/ActiveSources/primaryExperience/"
    assert write(path, {"listener": {"jid": "a@x"}}, "POST") == 200
    assert write(path, {"listener": {"jid": "gone"}}, "POST") == 404
    assert write(path, {}, "POST") == 400
    assert write(path + "?jid=a%40x", None, "DEL ") == 200
    assert write(path, None, "DEL ") == 200
    assert zone == [("expand", "a@x"), ("expand", "gone"), ("unexpand", "a@x"), "standby"]


def test_each_source_of_the_machine_can_be_listed_and_chosen(zone, monkeypatch):
    radio = types.SimpleNamespace(slot="RADIO", item_id="radio-item", name="Radio")
    monkeypatch.setattr(facade, "PROFILE", types.SimpleNamespace(plain_sources=(radio,)))
    monkeypatch.setattr(facade, "activate_source", lambda sid: zone.append(sid) or True)
    jid = "1790.1179011.1@products.bang-olufsen.com"
    assert [s["id"] for s in facade.beozone_sources()] == ["CD:" + jid]
    monkeypatch.setattr(facade, "ZONE_SOURCES", "slots")
    listed = facade.beozone_sources()
    assert [(s["id"], s["friendlyName"]) for s in listed] == [("CD:" + jid, "CD"), ("RADIO:" + jid, "RADIO")]
    assert listed[1]["recommendedIrMapping"][0]["command"] == 129
    chosen = {"primaryExperience": {"source": {"id": "RADIO:" + jid}}}
    assert write("/BeoZone/Zone/ActiveSources", chosen, "POST") == 200
    assert zone == ["radio-item"]


def test_an_aux_source_is_listed_as_a_converter_lists_it_under_the_owners_names(zone, monkeypatch):
    aux = types.SimpleNamespace(slot="AUX_A", item_id="aux-item", name="Record player")
    monkeypatch.setattr(facade, "PROFILE", types.SimpleNamespace(plain_sources=(aux,)))
    monkeypatch.setattr(facade, "activate_source", lambda sid: zone.append(sid) or True)
    monkeypatch.setattr(facade, "SOURCE_NAMES", {"CD": "Living room CD", "AUX_A": "Record player"})
    jid = "1790.1179011.1@products.bang-olufsen.com"
    assert [s["friendlyName"] for s in facade.beozone_sources()] == ["Living room CD"]
    monkeypatch.setattr(facade, "ZONE_SOURCES", "slots")
    listed = facade.beozone_sources()
    assert [(s["id"], s["sourceType"]["type"], s["friendlyName"]) for s in listed] == [
        ("CD:" + jid, "CD", "Living room CD"), ("AUX_A:" + jid, "A.AUX", "Record player")]
    assert listed[1]["recommendedIrMapping"][0]["command"] == 131
    chosen = {"primaryExperience": {"source": {"id": "AUX_A:" + jid}}}
    assert write("/BeoZone/Zone/ActiveSources", chosen, "POST") == 200
    assert zone == ["aux-item"]


def test_a_digit_chooses_the_disc(monkeypatch):
    chosen = []
    monkeypatch.setattr(facade, "trigger_content", lambda uri: chosen.append(uri) or uri.endswith("3"))
    assert write("/BeoZone/Zone/Digits/", {"digits": 3}, "POST") == 200
    assert write("/BeoZone/Zone/Digits", {"digits": 9}, "POST") == 404
    assert write("/BeoZone/Zone/Digits", {"digits": "3"}, "POST") == 400
    assert chosen == [facade.CLASSICS_PREFIX + "3", facade.CLASSICS_PREFIX + "9"]


def test_back_on_the_network_the_product_says_goodbye_and_announces_again(monkeypatch):
    """A lost network, then the same address: the app needs a lost and a found
    to open its WebSocket again. Another address after that: announced there."""
    calls = []

    class Zc:
        def unregister_service(self, info):
            calls.append("goodbye")

        def register_service(self, info, **kw):
            calls.append(("announce", info.addresses))

    info = type("Info", (), {"addresses": []})()
    monkeypatch.setattr(facade, "_mdns", (Zc(), info))
    monkeypatch.setattr(facade.time, "sleep", lambda s: None)
    answers = iter([OSError, "192.0.2.10", "192.0.2.10", "192.0.2.20", None])

    def lan_ip():
        a = next(answers)
        if a is OSError:
            raise OSError("no route")
        if a is None:
            facade._mdns = None
            return "192.0.2.30"
        return a
    monkeypatch.setattr(facade, "get_lan_ip", lan_ip)
    facade._follow_address("192.0.2.10")
    assert calls == ["goodbye", ("announce", [bytes([192, 0, 2, 10])]),
                     "goodbye", ("announce", [bytes([192, 0, 2, 20])])]


def test_the_app_s_setup_is_told_there_is_nothing_to_update():
    """The app's setup asks for a download and accepts only 201; then it reads
    the state, an object, and skips the step on noUpdatesAvailable."""
    assert write("/api/v1/softwareupdate/download", None, "POST") == 201
    assert write("/api/v1/softwareupdate/install", None, "POST") == 201
    state = facade.GET_ROUTES["/api/v1/softwareupdate"]()["state"]
    assert state == {"value": "noUpdatesAvailable", "secondsRemaining": 0}


def test_the_app_names_the_product(monkeypatch):
    kept = []
    monkeypatch.setattr(facade, "FRIENDLY", "Before")
    monkeypatch.setattr(facade, "_mdns", None)
    monkeypatch.setattr(facade, "_save_name", lambda name: kept.append(name) or name != "Refused")
    assert write("/api/v1/product/info/friendlyname", {"friendlyName": "Living room"}) == 204
    assert facade.FRIENDLY == "Living room" and kept == ["Living room"]
    assert facade.product_info()["name"]["friendlyName"] == "Living room"
    assert write("/api/v1/product/info/friendlyname", {"friendlyName": "Refused"}) == 400
    assert write("/api/v1/product/info/friendlyname", {"friendlyName": ""}) == 400
    assert facade.FRIENDLY == "Living room"


def test_the_rest_of_the_app_s_setup_is_answered(monkeypatch):
    monkeypatch.setattr(facade, "_user_data_upload", {"allowed": False})
    assert facade.GET_ROUTES["/api/v1/setup/allowuserdataupload"]() == {"allowed": False}
    assert write("/api/v1/setup/allowuserdataupload", {"allowed": True}) == 201
    assert facade.GET_ROUTES["/api/v1/setup/allowuserdataupload"]() == {"allowed": True}
    assert write("/api/v1/setup/allowuserdataupload", {"allowed": "yes"}) == 400
    assert "type" not in facade.GET_ROUTES["/api/v1/sound/settings/roomCompensation"]()
    assert write("/api/v1/sound/listening-modes", {"id": 101, "features": {}}, "POST") == 201


def test_a_product_shown_a_menu_lists_its_sources_without_the_discs(zone, monkeypatch):
    radio = types.SimpleNamespace(slot="RADIO", item_id="radio-item", name="Radio")
    tv = types.SimpleNamespace(slot="TV", item_id="tv-item", name="TV")
    monkeypatch.setattr(facade, "PROFILE", types.SimpleNamespace(plain_sources=(radio, tv)))
    monkeypatch.setattr(facade, "CD_COUNT", 0)
    for mode in ("one", "slots"):
        monkeypatch.setattr(facade, "ZONE_SOURCES", mode)
        listed = facade.beozone_sources()
        assert [s["id"].split(":")[0] for s in listed] == ["RADIO", "TV"]
        assert listed[1]["sourceType"]["type"] == "TV"


def test_a_product_without_discs_and_no_source_on_says_nothing_plays(monkeypatch):
    monkeypatch.setattr(facade, "PROFILE", types.SimpleNamespace(plain_sources=()))
    monkeypatch.setattr(facade, "CD_COUNT", 0)
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, cd=1, track=1))
    meta = facade.now_metadata()
    assert (meta["title"], meta["albumName"], meta["source"], meta["uri"]) == ("", "", "", "")
    monkeypatch.setattr(facade, "CD_COUNT", 6)
    assert facade.now_metadata()["title"] == "CD 1"


@pytest.mark.parametrize("discs, last, expected", [
    (6, None, "discs"), (6, "", "discs"), (6, "RADIO", "RADIO"), (6, "AUX_A", "discs"),
    (0, None, "CD"), (0, "", "CD"), (0, "RADIO", "RADIO"), (0, "AUX_A", "CD")])
def test_switching_on_brings_the_source_last_played(monkeypatch, tmp_path, discs, last, expected):
    """As a product of B&O's own: the source it played last, and where that
    is gone, the discs or else the first source there is."""
    cd = types.SimpleNamespace(slot="CD", item_id="cd-item", name="CD")
    radio = types.SimpleNamespace(slot="RADIO", item_id="radio-item", name="Radio")
    plain = (radio,) if discs else (cd, radio)
    monkeypatch.setattr(facade, "PROFILE", types.SimpleNamespace(plain_sources=plain))
    monkeypatch.setattr(facade, "CD_COUNT", discs)
    stored = tmp_path / "last-source"
    if last is not None:
        stored.write_text(last + "\n", encoding="utf-8")
    monkeypatch.setattr(facade, "LAST_SOURCE_FILE", str(stored))
    monkeypatch.setattr(facade, "_last_source", None)
    woken = []
    monkeypatch.setattr(facade, "ml_select_discs", lambda: woken.append("discs"))
    monkeypatch.setattr(facade, "apply_ml_source", lambda slot, **kw: woken.append(slot))
    monkeypatch.setattr(facade, "_ml", None)
    facade.wake_last()
    assert woken == [expected]


def test_the_source_played_is_kept_for_the_next_start(monkeypatch, tmp_path):
    stored = tmp_path / "last-source"
    monkeypatch.setattr(facade, "LAST_SOURCE_FILE", str(stored))
    monkeypatch.setattr(facade, "_last_source", None)
    monkeypatch.setattr(facade, "_active", dict(facade._active, source="RADIO"))
    facade._remember_source()
    assert stored.read_text(encoding="utf-8").strip() == "RADIO"
    facade._active["source"] = None
    facade._remember_source()
    monkeypatch.setattr(facade, "_last_source", None)
    assert facade.last_source() == ""


@pytest.mark.parametrize("transport", ["wired", "wireless"])
def test_the_network_says_the_address_on_the_interface_in_use(monkeypatch, transport):
    monkeypatch.setattr(facade, "OUR_TRANSPORT", transport)
    monkeypatch.setattr(facade, "get_lan_ip", lambda: "192.0.2.7")
    net = facade.GET_ROUTES["/api/v1/network"]()
    assert net["activeInterface"] == transport
    assert net[transport]["ipInfo"]["ipAddress"] == "192.0.2.7" and net[transport]["isActive"]
    # the app reads the wifi quality whatever the interface
    assert "quality" in net["wireless"]["networkInfo"]


def test_off_the_network_no_interface_is_in_use(monkeypatch):
    def no_address():
        raise OSError
    monkeypatch.setattr(facade, "get_lan_ip", no_address)
    net = facade.GET_ROUTES["/api/v1/network"]()
    assert net["activeInterface"] == "none" and net["wireless"]["networkInfo"] is not None


@pytest.mark.parametrize("transport, name", [("wired", "ethernet"), ("wireless", "wlansta")])
def test_the_about_page_is_given_only_what_the_product_has(monkeypatch, transport, name):
    monkeypatch.setattr(facade, "OUR_TRANSPORT", transport)
    info = facade.product_info()
    assert [m["name"] for m in info["production"]["macAddresses"]["macAddresses"]] == [name]
    # no front-end processor and no touch panel: their rows are left out
    assert info["fep"] == {"version": ""} and info["touch"] == {"version": ""}
    mics = facade.GET_ROUTES["/api/v1/state/microphones"]()
    assert mics["microphoneState"]["value"] == mics["microphoneSwitchState"]["value"] == "off"
