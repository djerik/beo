"""The BeoZone surface other products read and write: the real volume, and
the transport a listener sends to its source."""
import json

import pytest

from beo.mozart import facade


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
    assert facade.LEGACY_ROUTES["/BeoZone/Zone/Sound/Volume"]() == {
        "volume": {"speaker": {"level": 27, "muted": False, "range": {"minimum": 0, "maximum": 70}}}}
    level = facade.GET_ROUTES[facade.BEOZONE_SPEAKER + "/Level"]()
    assert level["level"] == 27 and level["_capabilities"] == {"editable": ["level"]}


def test_speaker_put_moves_the_volume(volume):
    assert write(facade.BEOZONE_SPEAKER + "/Level", {"level": 35}) == 204
    assert volume["level"] == 35
    assert write(facade.BEOZONE_SPEAKER, {"speaker": {"muted": True}}, "POST") == 204
    assert volume["muted"] is True


def test_speaker_put_without_a_value_is_refused(volume):
    assert write(facade.BEOZONE_SPEAKER + "/Level", {"level": True}) == 400
    assert volume["level"] == 27


def test_stream_runs_the_transport(monkeypatch):
    asked = []
    monkeypatch.setattr(facade, "playback_command", lambda c: asked.append(c) or 200)
    assert write("/BeoZone/Zone/Stream/Forward", {}, "POST") == 204
    assert write("/BeoZone/Zone/Stream/Rewind", {}, "POST") == 404
    assert asked == ["skip"]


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
