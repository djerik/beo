"""BeolinkOut: a listener is looked up when the app asks, not when we started."""
from __future__ import annotations

import threading
import time

import pytest

from beo.mozart import facade
from beo_adapter.streaming import BeolinkOut
from beo.networklink.fps import MonotonicClock
from beo.networklink.sources import NowPlaying, SOURCES, StoredMusic

OWN = "3150.1454530.99000100@products.bang-olufsen.com"
SPEAKER = {"jid": "2730.1200322.99000002@products.bang-olufsen.com",
           "friendlyName": "Synthetic Listener", "ipAddress": "192.0.2.10",
           "productType": "CA17", "audioTransport": "wireless"}


@pytest.fixture
def directory():
    """A peer directory that starts empty, as mDNS does."""
    heard = []
    facade.set_peers_provider(lambda: heard)
    yield heard
    facade.set_peers_provider(None)


@pytest.fixture
def out(directory):
    """Built while the directory is still empty — the order the service runs in."""
    o = BeolinkOut(OWN, "Synthetic 9000", facade.peers(), device="tone:440", clock=MonotonicClock())
    o.expanded = []
    o.done = threading.Event()

    def expand(peer, source, audio):
        o.expanded.append(peer)
        o.done.set()
        return object()
    o.role.expand = expand
    o.role.unexpand = lambda peer: True
    return o


def test_listener_heard_after_startup_can_be_expanded_to(out, directory):
    directory.append(SPEAKER)
    assert out.add(SPEAKER["jid"]) is True
    assert out.done.wait(2)
    assert (out.expanded[0].jid, out.expanded[0].ip) == (SPEAKER["jid"], "192.0.2.10")


def test_the_catalogue_is_the_sources_it_is_built_with(directory):
    o = BeolinkOut(OWN, "Synthetic 9000", facade.peers(), device="tone:440", clock=MonotonicClock(),
                   sources=(SOURCES["RADIO"], SOURCES["CD"]))
    assert [s.key for s in o.role.catalog.sources] == ["RADIO", "CD"]


def test_what_is_streamed_is_the_source_the_machine_is_on(directory, monkeypatch):
    """A listener is told what plays, so a radio described as the CD shows
    the wrong source on every speaker in the group."""
    o = BeolinkOut(OWN, "Synthetic 9000", facade.peers(), device="tone:440", clock=MonotonicClock(),
                   sources=(SOURCES["CD"], SOURCES["RADIO"]))
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None))
    assert (o.source().key, o.source().name) == ("CD", "Synthetic 9000")
    facade._active["source"] = "RADIO"
    assert o.source().key == "RADIO"
    # with nothing behind the product, the one input a speaker has
    assert BeolinkOut(OWN, "Synthetic", facade.peers(), device="tone:440",
                      clock=MonotonicClock()).source().key == "linein"


def test_a_source_the_owner_named_is_streamed_under_that_name(directory, monkeypatch):
    o = BeolinkOut(OWN, "Synthetic 9000", facade.peers(), device="tone:440", clock=MonotonicClock(),
                   sources=(SOURCES["CD"], SOURCES["AUX_A"].named("Record player")))
    assert [s.key for s in o.playable] == ["CD", "AUX_A"]
    monkeypatch.setattr(facade, "_active", dict(facade._active, source="AUX_A"))
    assert (o.source().key, o.source().name) == ("AUX_A", "Record player")


def test_a_product_asked_to_join_is_told_of_the_source_though_nothing_plays_yet(directory, monkeypatch):
    """The app expands from a product that is idle: the product it asks to
    join asks back what plays, before the machine has started."""
    o = BeolinkOut(OWN, "Synthetic 9000", facade.peers(), device="tone:440", clock=MonotonicClock(),
                   sources=(SOURCES["CD"], SOURCES["RADIO"]))
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="idle"))
    assert o._playing_now() is None
    o._pending["a-listener"] = object()
    assert o._playing_now().source.key == "CD"

def test_a_product_playing_along_that_turns_away_switches_the_machine_off(out, directory, monkeypatch):
    """The products chosen to play along are the machine's sound: when the
    last of them turns away by itself, the machine goes to standby. One the
    product takes away itself, or one not chosen, leaves it on."""
    from beo.networklink.discovery import Peer
    offs = []
    monkeypatch.setattr(facade, "go_standby", lambda: offs.append(1))
    monkeypatch.setattr(facade, "listener_left", lambda jid: None)
    monkeypatch.setattr(facade, "_power", dict(facade._power, value="on"))
    monkeypatch.setattr(facade, "_play_on", [SPEAKER["jid"]])
    monkeypatch.setattr(out.role, "listeners", lambda: [])
    peer = Peer(jid=SPEAKER["jid"], ip="192.0.2.10", name="Synthetic Listener")

    out._left(Peer(jid="another", ip="192.0.2.11"))
    assert offs == []
    out._removing.add(SPEAKER["jid"])
    out._left(peer)
    assert offs == []
    out._removing.clear()
    out._left(peer)
    assert offs == [1]


def test_listener_never_heard_is_refused(out):
    assert out.add(SPEAKER["jid"]) is False
    assert out.expanded == []


def test_listener_gone_from_mdns_can_still_be_removed(out, directory):
    directory.append(SPEAKER)
    assert out.add(SPEAKER["jid"]) is True
    assert out.done.wait(2)
    directory.clear()
    assert out.remove(SPEAKER["jid"]) is True


def test_listeners_are_told_the_disc_s_track_as_a_track(out, monkeypatch):
    """A listener drops a station's item for a disc and shows nothing; a
    track it shows, in the words the product's own notifications use."""
    monkeypatch.setattr(facade, "_active", {"cd": 2, "track": 5, "progress": 0, "state": "started"})
    out.progress()
    np = out.role.now_playing
    assert isinstance(np, StoredMusic)
    assert (np.name, np.artist, np.album, np.track_id, np.duration) == (
        "Track 5", "CD 2", "", "cd2-5", facade.TRACK_SECONDS)
    facade._active["track"] = 6
    out.progress()
    assert out.role.now_playing.name == "Track 6"


def test_listeners_are_given_the_cover_where_it_was_found(out, monkeypatch):
    """A product shows a picture it can fetch over https, as the app does."""
    monkeypatch.setattr(facade, "_active", {"cd": 2, "track": 5, "progress": 0, "state": "started",
                                            "source": None})
    monkeypatch.setattr(facade, "_recognized", {(2, 5): {
        "title": "Song", "artist": "Band", "album": "Album", "cover": "https://img.example/c.jpg"}})
    out.progress()
    assert out.role.now_playing.image_url == "https://img.example/c.jpg"


@pytest.mark.parametrize("label, artist, album", [("album", "", "CD 2"), ("none", "", "")])
def test_where_an_unnamed_disc_goes_is_a_setting(out, monkeypatch, label, artist, album):
    monkeypatch.setattr(facade, "_active", {"cd": 2, "track": 5, "progress": 0, "state": "started"})
    monkeypatch.setattr(facade, "DISC_LABEL", label)
    out.progress()
    assert (out.role.now_playing.artist, out.role.now_playing.album) == (artist, album)


def test_an_unnamed_disc_can_be_told_as_a_station(out, monkeypatch):
    monkeypatch.setattr(facade, "_active", {"cd": 2, "track": 5, "progress": 0, "state": "started"})
    monkeypatch.setattr(facade, "DISC_LABEL", "station")
    out.progress()
    np = out.role.now_playing
    assert isinstance(np, NowPlaying)
    assert (np.name, np.live_description) == ("CD 2", "Track 5")


# ------------------------------------------- the app hears what really happened
@pytest.fixture
def app(out, monkeypatch):
    """The facade with this BeolinkOut behind it, wired the way run() wires it,
    and everything it tells the app collected instead of sent."""
    events = []
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: events.append((name, data)))
    monkeypatch.setattr(facade, "request_ml_audio", lambda: True)
    monkeypatch.setattr(facade, "_beolink_listeners", [])
    monkeypatch.setattr(facade, "_beolink_out", out)
    out.reported = threading.Event()

    def result(jid, joined):
        facade._expand_result(jid, joined)
        out.reported.set()
    out.on_expand_result = result

    def expand(jid):
        h = object.__new__(facade.Handler)
        h.path = "/api/v1/beolink/expand/" + jid.replace("@", "%40")
        h._read_body = lambda: b""
        sent = []
        h._send = lambda obj, code=200: sent.append(code)
        h._write_like("POST")
        return sent[-1]

    app = type("App", (), {})()
    app.expand, app.events, app.out = expand, events, out
    app.joined = lambda: [d["jid"] for n, d in events
                          if n == "WebSocketEventBeolinkJoinResult" and d["status"] == "joined"]
    return app


def test_unreachable_listener_is_a_404_and_never_joined(app):
    """The app's client reads 404 as "Remote device not found" and reports the
    failure at once. Answering 202 and "joined" leaves a silent speaker in the
    group."""
    assert app.expand(SPEAKER["jid"]) == 404
    assert app.joined() == []
    assert facade._beolink_listeners == []


def test_joined_is_sent_when_the_speaker_plays_not_when_the_app_asks(app, directory):
    directory.append(SPEAKER)
    release = threading.Event()
    played = app.out.role.expand
    app.out.role.expand = lambda *a: (release.wait(2), played(*a))[1]

    assert app.expand(SPEAKER["jid"]) == 202
    assert app.joined() == [] and facade._beolink_listeners == []
    release.set()
    assert app.out.reported.wait(2)
    assert app.joined() == [SPEAKER["jid"]]
    assert facade._beolink_listeners == [SPEAKER["jid"]]


def test_failed_expand_is_never_reported_as_joined(app, directory):
    """No event at all: the app's own 25 s timer reports the failure."""
    directory.append(SPEAKER)
    app.out.role.expand = lambda *a: None

    assert app.expand(SPEAKER["jid"]) == 202
    assert app.out.reported.wait(2)
    assert app.joined() == []
    assert facade._beolink_listeners == []


def test_without_a_beolink_side_the_app_flow_still_completes(app, monkeypatch):
    monkeypatch.setattr(facade, "_beolink_out", None)
    assert app.expand(SPEAKER["jid"]) == 202
    assert app.joined() == [SPEAKER["jid"]]


# ---- the products that play along when the product comes on ---------------
@pytest.fixture
def switch(app, monkeypatch):
    """The product in standby, with the synthetic listener chosen to play along."""
    monkeypatch.setattr(facade, "_power", {"value": "standby"})
    monkeypatch.setattr(facade, "_play_on", [SPEAKER["jid"]])
    monkeypatch.setattr(facade, "_beolink_in", None)
    monkeypatch.setattr(facade, "PLAY_ON_WAIT_S", 0.0)
    return app


def test_the_chosen_product_plays_along_when_the_product_comes_on(switch, directory):
    directory.append(SPEAKER)
    facade.set_power("on")
    assert switch.out.reported.wait(2)
    assert switch.joined() == [SPEAKER["jid"]]
    assert facade._beolink_listeners == [SPEAKER["jid"]]


def test_a_product_that_is_on_already_brings_nobody_in_again(switch, directory):
    directory.append(SPEAKER)
    facade.set_power("on")
    assert switch.out.reported.wait(2)
    facade.set_power("on")
    time.sleep(0.2)
    assert len(switch.out.expanded) == 1


def test_nothing_is_brought_in_while_the_product_listens_to_another(switch, directory, monkeypatch):
    directory.append(SPEAKER)
    monkeypatch.setattr(facade, "_beolink_in", type("In", (), {"listening_to": "src@x"})())
    facade.set_power("on")
    assert not switch.out.done.wait(0.3)
    assert switch.joined() == []


def test_a_product_the_network_has_not_named_is_left_out_without_a_word_to_the_app(switch):
    facade.set_power("on")
    assert not switch.out.done.wait(0.3)
    assert switch.joined() == []


def test_the_choice_is_kept_on_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(facade, "PLAY_ON_FILE", str(tmp_path / "play-on"))
    monkeypatch.setattr(facade, "_play_on", [])
    assert facade.set_play_on([SPEAKER["jid"], " ", SPEAKER["jid"], OWN]) == [SPEAKER["jid"], OWN]
    assert facade.play_on() == [SPEAKER["jid"], OWN]
    assert facade._stored_play_on() == [SPEAKER["jid"], OWN]


class Recognizer:
    def __init__(self):
        self.closed, self.listening = False, True

    def close(self):
        self.closed = True


def test_recognition_starts_and_stops_while_the_product_runs(out, monkeypatch):
    made, forgotten = [], []
    out.capture = object()
    monkeypatch.setattr(out, "_recognizer", lambda: made.append(Recognizer()) or made[-1])
    monkeypatch.setattr(facade, "forget_recognized", lambda cd=None: forgotten.append(cd))
    out.recognizer = None
    out.set_recognition(True)
    out.set_recognition(True)
    assert len(made) == 1 and out.recognizer is made[0], "switched on twice is one recognizer"
    assert out.recognition_status()["running"] and out.recognition_status()["listening"]
    out.set_recognition(False)
    assert out.recognizer is None and made[0].closed and forgotten == [None], \
        "switched off, what it named is no longer shown"
    assert out.recognition_status()["running"] is False


class Answer:
    """What a Mozart product answers a join request with."""

    def __init__(self, body=b'{"requestID": "r1", "result": "/api/v1/beolink/join-result/r1"}'):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.body


@pytest.fixture
def mozart(app, directory, monkeypatch):
    """The speaker announces itself as a Mozart product."""
    import beo_adapter.streaming as streaming
    directory.append(SPEAKER)
    app.out.is_mozart = lambda jid: jid == SPEAKER["jid"]
    app.out.JOIN_WAIT_S = 1.0
    app.asked = []
    playing = []
    app.playing = playing
    monkeypatch.setattr(app.out, "listeners", lambda: list(playing))

    def urlopen(request, timeout=None):
        app.asked.append((request.get_method(), request.full_url))
        playing.append(SPEAKER["jid"])           # it calls us, and plays
        return Answer()
    monkeypatch.setattr(streaming.urllib.request, "urlopen", urlopen)
    return app


def test_a_mozart_product_is_asked_to_join_as_the_app_asks_it(mozart):
    assert mozart.expand(SPEAKER["jid"]) == 202
    assert mozart.out.reported.wait(3)
    assert mozart.asked == [("POST", "http://192.0.2.10/api/v1/beolink/join/" + OWN)]
    assert mozart.out.expanded == [], "it is not called the way an ASE product is"
    assert mozart.joined() == [SPEAKER["jid"]]


def test_a_mozart_product_that_never_comes_is_not_reported_joined(mozart, monkeypatch):
    import beo_adapter.streaming as streaming
    monkeypatch.setattr(streaming.urllib.request, "urlopen",
                        lambda request, timeout=None: Answer())
    assert mozart.expand(SPEAKER["jid"]) == 202
    assert mozart.out.reported.wait(3)
    assert mozart.joined() == [] and mozart.out.expanded == []


def test_a_product_without_the_mozart_join_is_called_instead(mozart, monkeypatch):
    import urllib.error
    import beo_adapter.streaming as streaming

    def refuse(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", None, None)
    monkeypatch.setattr(streaming.urllib.request, "urlopen", refuse)
    assert mozart.expand(SPEAKER["jid"]) == 202
    assert mozart.out.done.wait(3)
    assert [p.jid for p in mozart.out.expanded] == [SPEAKER["jid"]]


def test_the_sound_is_taken_from_the_input_of_the_source_that_plays():
    from beo_adapter.streaming import SourceInputs
    opened = []

    class Capture:
        def __init__(self, device, fmt):
            self.device, self.stopped = device, False

        def start(self):
            opened.append(self.device)
            return self

        def stop(self):
            self.stopped = True

        def read_block(self):
            return self.device.encode()
    playing = {"slot": None}
    inputs = SourceInputs("hw:0,0", facade_fmt(), {"CD": "spdif"}, lambda: playing["slot"],
                          make=Capture)
    inputs.start()
    assert inputs.read_block() == b"spdif"
    playing["slot"] = "AUX_A"
    assert inputs.read_block() == b"hw:0,0"
    playing["slot"] = "CD"
    assert inputs.read_block() == b"spdif"
    assert opened == ["spdif", "hw:0,0", "spdif"]
    inputs.stop()
    assert inputs.capture is None


def facade_fmt():
    from beo.networklink.fps import FORMAT_44100
    return FORMAT_44100


def test_a_tone_input_comes_at_the_pace_of_a_sound_card():
    from beo_adapter.streaming import open_input
    from beo.networklink.fps import AudioFormat, RATE_HZ
    fmt = AudioFormat(RATE_HZ)
    tone = open_input("tone:660", fmt).start()
    began = time.perf_counter()
    blocks = [tone.read_block() for _ in range(10)]
    took = time.perf_counter() - began
    tone.stop()
    assert all(len(b) == fmt.payload_bytes for b in blocks)
    assert took >= 9 * fmt.interval_s
