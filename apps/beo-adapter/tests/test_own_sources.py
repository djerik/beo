import json
import threading
import time

import pytest

from beo.mozart import facade
from beo.mozart.profile import ProductProfile
from beo.networklink.fps import FORMAT_44100
from beo_adapter import own_sources, radio
from beo_adapter.own_sources import LINEIN, RADIO, OwnSource, OwnSources
from beo_adapter.radio import RadioInput, Stations, icy_title, split_title

DIN = "plughw:CARD=Din,DEV=0"
AUX_OUT = "plughw:CARD=Aux,DEV=0"


# ---- what is kept ----------------------------------------------------------
def test_the_own_sources_are_checked_kept_and_read_back(tmp_path):
    path = str(tmp_path / "own.json")
    assert own_sources.read_own(path) == {}
    rows = own_sources.check({LINEIN: {"on": True, "name": "Record player", "input": DIN,
                                       "bus": "A.AUX"},
                              RADIO: {"on": True, "bus": "N.RADIO"}},
                             inputs=[DIN], aux_outputs=[AUX_OUT], center=True)
    own_sources.write_own(rows, path)
    own = own_sources.read_own(path)
    assert own == {LINEIN: OwnSource(LINEIN, "Record player", DIN, "A.AUX"),
                   RADIO: OwnSource(RADIO, "Internet radio", "", "N.RADIO")}
    assert own_sources.own_rows(path)[RADIO]["bus"] == "N.RADIO"
    assert [(p.slot, p.name) for p in own_sources.plain_sources(own)] == [
        (LINEIN, "Record player"), (RADIO, "Internet radio")]
    # every product plays Line-In and B&O Radio, under the names given here
    assert [(d.key, d.name) for d in own_sources.descriptors(own)] == [
        ("linein", "Record player"), ("beoradio", "Internet radio")]


@pytest.mark.parametrize("rows, why", [
    ({LINEIN: {"on": True, "input": "hw:9,9"}}, "an input the Pi does not have"),
    ({RADIO: {"on": True, "bus": "N.MUSIC"}}, "N.MUSIC without being the Source Center"),
    ({RADIO: {"on": True, "bus": "A.AUX"}}, "A.AUX with nothing wired to the socket"),
    ({RADIO: {"on": True, "bus": "N.RADIO"}, LINEIN: {"on": True, "input": DIN, "bus": "N.RADIO"}},
     "two sources on one key"),
    ({RADIO: {"on": True, "bus": "V.AUX"}}, "a key the product cannot take")])
def test_what_cannot_be_is_refused(rows, why):
    with pytest.raises(ValueError):
        own_sources.check(rows, inputs=[DIN], aux_outputs=[], center=why.startswith("two"))


# ---- playing them ----------------------------------------------------------
class Machine:
    """The bus side as the own sources see it."""

    def __init__(self):
        self.done = []
        self.on_network_source_asked = None
        self.on_network_source_left = None

    def select_source(self, slot):
        self.done.append(("select", slot))

    def press(self, key):
        self.done.append(("press", key))

    def wake(self):
        self.done.append(("wake",))

    on = False

    def machine_on(self):
        return self.on

    def switch_off_beside(self):
        self.done.append(("off beside",))

    def network_source_started(self, title, secondary="", offered="N.MUSIC"):
        self.done.append(("network", title, offered))
        return True

    def network_source_playing(self, lines):
        self.done.append(("display", tuple(lines)))

    def network_source_empty(self, label):
        self.done.append(("empty", label))

    def bus_source_on(self, label):
        self.done.append(("bus", label))


class Capture:
    format = FORMAT_44100

    def __init__(self):
        self.subs = {}

    def subscribe(self, key):
        self.subs[key] = True
        return type("Sub", (), {"read_indexed": lambda s, timeout=0.2: time.sleep(0.01)})()

    def unsubscribe(self, key):
        self.subs.pop(key, None)


class Playback:
    made = []

    def __init__(self, device, fmt, latency_ms=60):
        self.device, self.stopped = device, False
        Playback.made.append(self)

    def start(self):
        return self

    def write(self, block):
        pass

    def stop(self):
        self.stopped = True


@pytest.fixture
def product(monkeypatch, tmp_path):
    own = {LINEIN: OwnSource(LINEIN, "Record player", DIN, "A.AUX"),
           RADIO: OwnSource(RADIO, "Radio", "", "N.RADIO")}
    profile = ProductProfile()
    profile.plain_sources = own_sources.plain_sources(own)
    monkeypatch.setattr(facade, "PROFILE", profile)
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="stopped"))
    monkeypatch.setattr(facade, "_power", {"value": "standby"})
    monkeypatch.setattr(facade, "_plain_playing", {})
    monkeypatch.setattr(facade, "_beolink_in", None)
    monkeypatch.setattr(facade.notifier, "send", lambda *a: None)
    # put back after the test, whatever the own sources set it to
    monkeypatch.setattr(facade, "own_bus_source", facade.own_bus_source)
    monkeypatch.setattr(facade, "own_unrouted", facade.own_unrouted)
    stations = Stations(str(tmp_path / "radio.json"))
    stations.replace([{"name": "One", "url": "http://one.example/s"},
                      {"name": "Two", "url": "http://two.example/s"}])
    Playback.made = []
    machine = Machine()
    own_set = OwnSources(machine, own, stations=stations, playback_device="hw:0,0",
                         aux_device=AUX_OUT, playback=Playback)
    own_set.capture = Capture()
    yield own_set
    own_set._stop.set()


def until(cond, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_choosing_an_own_source_plays_it_and_another_goes_to_the_machine(product):
    product.select_source(RADIO)
    assert facade._active["source"] == RADIO and facade._power["value"] == "on"
    assert until(lambda: ("network", "Radio", "N.RADIO") in product.inner.done)
    assert until(lambda: [p.device for p in Playback.made] == ["hw:0,0"])
    assert facade.plain_playing(RADIO)["name"] == "One"
    product.select_source("CD")
    assert product.active is None and Playback.made[0].stopped
    assert product.inner.done[-1] == ("select", "CD")


def test_a_source_not_played_into_the_machine_switches_the_machine_off(product, monkeypatch):
    product.own[RADIO] = OwnSource(RADIO, "Radio", "", own_sources.NONE)
    product.inner.on = True
    seen = []
    product.inner.switch_off_beside = lambda: seen.append(product.active)
    # chosen in the app: shown at once, played on the bus side in a thread
    monkeypatch.setattr(facade, "_ml", product)
    facade._active.update(source=None, state="started")
    facade._power["value"] = "on"
    assert facade.activate_source(facade.plain_source(RADIO).item_id)
    assert until(lambda: seen == [RADIO]), "switched off once the source counts as ours"
    # a source played into the machine uses it, and a machine already off is
    # left as it is
    seen.clear()
    product.select_source(LINEIN)
    assert seen == []
    product.inner.on = False
    product.select_source(RADIO)
    assert seen == []


def test_only_an_own_source_not_played_into_the_machine_is_left_by_its_standby(product):
    assert facade.own_unrouted() is False
    product.own[RADIO] = OwnSource(RADIO, "Radio", "", own_sources.NONE)
    product.select_source(RADIO)
    assert facade.own_unrouted() is True
    product.select_source(LINEIN)
    assert facade.own_unrouted() is False, "Line-In goes into the machine"


def test_an_own_source_on_the_aux_key_brings_the_machine_there(product):
    product.select_source(LINEIN)
    assert until(lambda: ("bus", "A.AUX") in product.inner.done)
    assert until(lambda: [p.device for p in Playback.made] == [AUX_OUT])
    product.press("standby")
    assert product.active is None and product.inner.done[-1] == ("press", "standby")


def test_the_machine_going_to_the_aux_key_itself_starts_the_source_there(product):
    from beo.masterlink.codec import SRC_A_AUX, SRC_A_MEM
    assert facade.own_bus_source(SRC_A_AUX) is True
    assert product.active == LINEIN
    assert until(lambda: [p.device for p in Playback.made] == [AUX_OUT])
    # already on the key: it is not pressed again
    assert ("bus", "A.AUX") not in product.inner.done
    assert facade.own_bus_source(SRC_A_MEM) is False


def test_the_machine_asking_for_the_key_starts_the_source_and_else_goes_on(product):
    told = []
    product.on_network_source_asked = told.append
    product.inner.on_network_source_asked("N.RADIO")
    assert product.active == RADIO and told == []
    product.inner.on_network_source_asked("N.MUSIC")
    assert told == ["N.MUSIC"]


def test_a_station_is_picked_by_digit_and_stepped_through(product):
    product.select_source(RADIO)
    product.press("2")
    assert facade.plain_playing(RADIO)["name"] == "Two"
    product.press("skip")
    assert facade.plain_playing(RADIO)["name"] == "One"
    product.bus_key(2, 0)
    assert facade.plain_playing(RADIO)["name"] == "Two"
    product.radio_title("Artist - Song")
    assert facade.plain_playing(RADIO)["artist"] == "Artist"
    assert facade.plain_playing(RADIO)["title"] == "Song"
    assert ("display", ("Two", "Artist - Song")) in product.inner.done


def test_an_own_source_answers_a_skip_even_with_no_machine(product):
    product.inner.answers = False
    assert product.answers is False
    product.select_source(RADIO)
    assert product.answers is True


def test_pausing_an_own_source_stops_its_sound_and_play_brings_it_back(product):
    product.select_source(LINEIN)
    assert until(lambda: len(Playback.made) == 1)
    product.press("stop")
    assert facade._active["state"] == "paused" and Playback.made[0].stopped
    time.sleep(0.6)
    assert product.active == LINEIN
    product.press("play")
    assert facade._active["state"] == "started"


def test_the_app_is_told_the_station_and_what_plays(product, monkeypatch):
    monkeypatch.setattr(facade, "CD_COUNT", 0)
    monkeypatch.setattr(facade, "cover_address", lambda url: url)
    product.select_source(RADIO)
    product.radio_title("Band - Song")
    meta = facade.now_metadata()
    assert (meta["title"], meta["artistName"], meta["albumName"], meta["organization"]) == (
        "Band - Song", "", "One", "One")


def test_the_radio_plays_as_a_live_network_radio_and_line_in_as_line_in(product, monkeypatch):
    monkeypatch.setattr(facade, "CD_COUNT", 0)
    monkeypatch.setattr(facade, "cover_address", lambda url: url)
    product.select_source(RADIO)
    product.radio_title("Band - Song")
    assert facade.current_source()["type"] == {"value": "netRadio"}
    meta = facade.now_metadata()
    assert meta["source"] == "netRadio"
    facade.set_plain_playing(RADIO, name="One", art="http://logo.example/one.png", live="Song")
    assert {a["key"] for a in facade.now_metadata()["art"]} == {"512x512", "256x256", "128x128"}
    assert [s.kind for s in own_sources.plain_sources(
        {LINEIN: own_sources.OwnSource(LINEIN, name="Line-In", input="hw:0,0")})] == ["lineIn"]


def test_a_station_shows_its_text_its_name_under_it_and_its_own_logo(product, monkeypatch):
    monkeypatch.setattr(facade, "CD_COUNT", 0)
    monkeypatch.setattr(facade, "cover_address", lambda url: "http://here/cover.png")
    product.select_source(RADIO)
    facade.set_plain_playing(RADIO, name="Radio 2", art="https://logo.example/two.png",
                             live="Band 182 - Song", artist="Band 182", title="Song")
    meta = facade.now_metadata()
    assert (meta["title"], meta["artistName"], meta["organization"]) == (
        "Band 182 - Song", "", "Radio 2")
    assert {a["url"] for a in meta["art"]} == {"https://logo.example/two.png"}
    facade.set_plain_playing(RADIO, name="Radio 2", art="", live="")
    meta = facade.now_metadata()
    assert (meta["title"], meta["organization"], meta["art"]) == ("Radio 2", "Radio 2", [])


# ---- radio -----------------------------------------------------------------
def test_the_stations_are_kept_in_order(tmp_path):
    path = str(tmp_path / "radio.json")
    s = Stations(path)
    assert s.current is None and not s.select(1)
    s.replace([{"name": "A", "url": "http://a"}, {"name": "B", "url": "https://b"},
               {"name": "C", "url": "file:///etc/passwd"}])
    assert [x["name"] for x in s.items] == ["A", "B"]
    assert s.select(2) and Stations(path).current["name"] == "B"
    s.replace([{"name": "B", "url": "https://b"}])
    assert s.index == 0


def test_a_stream_says_what_plays_in_utf8_or_latin1():
    assert icy_title(b"StreamTitle='Band - S\xc3\xa5ng';StreamUrl='';\0\0") == "Band - Sång"
    assert icy_title(b"StreamTitle='Band - S\xe5ng';\0") == "Band - Sång"
    assert icy_title(b"StreamUrl='x';") is None
    assert split_title("Band - Song - Live") == {"artist": "Band", "title": "Song - Live"}
    assert split_title("News") == {"artist": "", "title": "News"}


def test_a_station_is_read_without_what_it_says_between_the_sound(monkeypatch):
    every = 8
    title = b"StreamTitle='A - B';"
    meta = bytes([2]) + title.ljust(32, b"\0")
    body = b"x" * every + meta + b"y" * every + b"\0" + b"z" * every

    class Answer:
        headers = {"icy-metaint": str(every)}

        def __init__(self):
            self.left = body

        def read(self, n):
            out, self.left = self.left[:n], self.left[n:]
            return out

    class Ffmpeg:
        def __init__(self):
            self.stdin = type("In", (), {"data": b"", "write": lambda s, b: setattr(s, "data", s.data + b),
                                         "close": lambda s: None})()
    told = []
    r = RadioInput("http://station.example/s", FORMAT_44100, on_title=told.append)
    proc = Ffmpeg()
    with pytest.raises(EOFError):
        r._feed(Answer(), proc, every)
    assert proc.stdin.data == b"x" * every + b"y" * every + b"z" * every
    assert told == ["A - B"]


def test_the_stream_is_handed_on_at_the_rate_it_plays():
    r = RadioInput("http://station.example/s", FORMAT_44100)
    for _ in range(20):
        r.q.put(b"\1" * FORMAT_44100.payload_bytes)
    start = time.perf_counter()
    got = [r.read_block() for _ in range(20)]
    took = time.perf_counter() - start
    assert all(got)
    assert took == pytest.approx(19 * FORMAT_44100.interval_s, abs=0.05)


def test_stations_are_found_by_name():
    asked = []

    class Answer:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return self.body

    def opener(req, timeout):
        asked.append(req.full_url)
        if len(asked) == 1:
            raise OSError("down")
        return Answer(json.dumps([{"name": "P1", "url": "http://p1.m3u", "url_resolved": "http://p1",
                                   "codec": "MP3", "bitrate": 128}, {"name": "Broken"}]).encode())
    found = radio.search("p1", opener=opener)
    assert [(s["name"], s["url"], s["bitrate"]) for s in found] == [("P1", "http://p1", 128)]
    assert "name=p1" in asked[1] and asked[0].split("/json")[0] != asked[1].split("/json")[0]


def test_an_input_is_a_station_or_a_card():
    from beo_adapter import streaming
    assert isinstance(streaming.open_input("radio:http://s.example/x", FORMAT_44100), RadioInput)
    assert type(streaming.open_input("hw:0,0", FORMAT_44100)).__name__ == "AlsaCapture"
    assert type(streaming.open_input("tone:440", FORMAT_44100)).__name__ == "ToneInput"
    inputs = streaming.SourceInputs("hw:0,0", FORMAT_44100,
                                    {RADIO: lambda: "radio:http://now.example"}, lambda: RADIO)
    assert inputs.device_now() == "radio:http://now.example"


def test_nothing_to_play_ends_quietly():
    r = RadioInput("", FORMAT_44100)
    t = threading.Thread(target=r._run)
    t.start()
    t.join(1)
    assert not t.is_alive()


def test_the_page_is_told_whether_the_product_plays_the_radio(monkeypatch, tmp_path):
    import json
    from beo.mozart import facade
    from beo_adapter import admin
    from test_web import Request, stream
    monkeypatch.setattr(admin, "read_env", lambda path=None: {})
    s, _ = stream()
    s.stations = Stations(str(tmp_path / "stations.json"))
    s.stations.replace([{"name": "One", "url": "http://one.example/s"},
                        {"name": "Two", "url": "http://two.example/s"}])

    def post(body):
        r = Request("/web/radio")
        r.command, r.body = "POST", json.dumps(body).encode()
        s.serve(r, "/web/radio")
        return r.status, json.loads(r.wfile.getvalue() or b"{}")

    class Own:
        active, paused = None, False

    monkeypatch.setattr(facade, "_ml", Own())
    assert post({"number": 2}) == (200, dict(s.stations.state(), playing=False))
    Own.active = RADIO
    code, body = post({"number": 1})
    assert code == 200 and body["current"] == 0 and body["playing"] is True
    Own.paused = True
    assert post({"number": 3})[1]["playing"] is False
