"""The product's page: one encoder for every browser, fed by the machine or
by the stream the product receives, and only while somebody listens."""
import io
import json
import logging
import queue
import time

import pytest

from beo.networklink.fps import FORMAT_44100
from beo_adapter import web
from beo_adapter.web import Encoder, WebStream


def until(cond, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


class Pipe:
    """ffmpeg's stdin as the encoder writes it."""

    def __init__(self):
        self.written = []

    def write(self, b):
        self.written.append(bytes(b))

    def flush(self):
        pass


class Out:
    """ffmpeg's stdout: what the test hands it, then the end once killed."""

    def __init__(self):
        self.q = queue.Queue()

    def read1(self, n):
        return self.q.get()


class Ffmpeg:
    def __init__(self, argv, **_):
        self.argv, self.stdin, self.stdout = argv, Pipe(), Out()
        self.killed, self.pid = False, 1

    def kill(self):
        self.killed = True
        self.stdout.q.put(b"")

    def wait(self, timeout=None):
        return 0


class Popen:
    def __init__(self, fails=False):
        self.made, self.fails = [], fails

    def __call__(self, argv, **kw):
        if self.fails:
            raise FileNotFoundError("ffmpeg")
        p = Ffmpeg(argv, **kw)
        self.made.append(p)
        return p


class Capture:
    """The machine's Fanout, as far as the page uses it."""

    def __init__(self):
        self.subs, self.ended = {}, []

    def subscribe(self, key):
        q = queue.Queue()
        self.subs[key] = q

        class Sub:
            def read_block(self_):
                try:
                    return q.get(timeout=0.01)
                except queue.Empty:
                    return None
        return Sub()

    def unsubscribe(self, key):
        self.subs.pop(key, None)
        self.ended.append(key)

    def play(self, pcm):
        for q in list(self.subs.values()):
            q.put(pcm)


class Block:
    def __init__(self, pcm):
        self.pcm = pcm


def stream(**kw):
    popen = Popen()
    s = WebStream(popen=popen, **kw)
    return s, popen


def test_the_formats_a_browser_can_be_sent():
    aac = Encoder(FORMAT_44100, "aac", "256k", lambda c: None).argv()
    assert aac[aac.index("-c:a") + 1] == "aac" and aac[aac.index("-f", 5) + 1] == "adts"
    assert aac[aac.index("-ar") + 1] == "44100" and "256k" in aac
    mp3 = Encoder(FORMAT_44100, "mp3", "320k", lambda c: None).argv()
    assert "libmp3lame" in mp3 and mp3[-2:] == ["mp3", "pipe:1"]
    with pytest.raises(ValueError):
        WebStream(codec="flac")


def test_the_first_browser_starts_the_capture_and_the_last_stops_it():
    s, popen = stream()
    capture, asked = Capture(), []
    s.machine, s.on_machine = capture, lambda: asked.append(True)
    a = s.connect()
    b = s.connect()
    assert len(popen.made) == 1, "one encoder for every browser"
    assert until(lambda: capture.subs) and asked == [True]
    capture.play(b"machine")
    assert until(lambda: b"machine" in popen.made[0].stdin.written)
    a.close()
    assert capture.subs and not popen.made[0].killed
    b.close()
    assert until(lambda: not capture.subs) and popen.made[0].killed


def test_what_the_encoder_writes_reaches_every_browser():
    s, popen = stream()
    a, b = s.connect(), s.connect()
    popen.made[0].stdout.q.put(b"frame")
    assert until(lambda: not a.q.empty() and not b.q.empty())
    assert a.read() == b"frame" and b.read() == b"frame"
    a.close(), b.close()


def test_a_browser_that_does_not_keep_up_loses_the_oldest_alone():
    s, popen = stream(client_depth=2)
    slow, fast = s.connect(), s.connect()
    out = popen.made[0].stdout.q
    for chunk in (b"1", b"2", b"3"):
        out.put(chunk)
        assert until(lambda: fast.read(0.5) == chunk)
    assert until(lambda: slow.q.qsize() == 2)
    assert [slow.read(), slow.read()] == [b"2", b"3"]
    slow.close(), fast.close()


def test_the_received_stream_takes_the_machines_place_and_gives_it_back():
    s, popen = stream()
    capture = Capture()
    s.machine = capture
    client = s.connect()
    assert until(lambda: capture.subs)
    feed = s.open()
    assert s.feed == "network"
    assert until(lambda: not capture.subs), "the capture is let go while the stream plays"
    feed.write(Block(b"received"))
    assert until(lambda: b"received" in popen.made[0].stdin.written)
    feed.stop()
    assert s.feed == "machine" and until(lambda: capture.subs)
    feed.write(Block(b"late"))
    time.sleep(0.05)
    assert b"late" not in popen.made[0].stdin.written
    client.close()


def test_a_stream_received_with_nobody_listening_is_not_encoded():
    s, popen = stream()
    feed = s.open()
    feed.write(Block(b"received"))
    assert popen.made == []
    client = s.connect()
    feed.write(Block(b"now"))
    assert until(lambda: b"now" in popen.made[0].stdin.written)
    client.close()
    feed.stop()


def test_with_no_machine_the_browsers_hear_silence():
    s, popen = stream()
    client = s.connect()
    silence = bytes(FORMAT_44100.payload_bytes)
    assert until(lambda: popen.made[0].stdin.written.count(silence) >= 2)
    client.close()


def test_an_encoder_that_ends_lets_the_browsers_go_and_the_next_starts_another():
    s, popen = stream()
    client = s.connect()
    popen.made[0].stdout.q.put(b"")
    with pytest.raises(EOFError):
        while True:
            client.read(0.05)
    client.close()
    again = s.connect()
    assert len(popen.made) == 2
    again.close()


# ---- HTTP ------------------------------------------------------------------
class Request:
    def __init__(self, path):
        self.path, self.wfile = path, io.BytesIO()
        self.status, self.headers, self.close_connection = None, {}, False
        self.command = "GET"

    def send_response(self, code):
        self.status = code

    def send_header(self, k, v):
        self.headers[k] = v

    def end_headers(self):
        pass


def get(s, path):
    r = Request(path)
    s.serve(r, path.split("?")[0].rstrip("/") or "/")
    return r


def test_the_page_is_served_from_its_directory_and_nothing_else_is():
    s, _ = stream()
    assert get(s, "/web").status == 301 and get(s, "/web").headers["Location"] == "/web/"
    page = get(s, "/web/")
    assert page.status == 200 and page.headers["Content-Type"].startswith("text/html")
    assert b"stream" in page.wfile.getvalue()
    assert get(s, "/web/manifest.webmanifest").status == 200
    assert get(s, "/web/icon-180.png").headers["Content-Type"] == "image/png"
    assert get(s, "/web/../web.py").status == 404
    assert get(s, "/web/missing.html").status == 404


def test_without_an_encoder_the_browser_is_told_so():
    s = WebStream(popen=Popen(fails=True))
    r = get(s, "/web/stream")
    assert r.status == 503 and s._clients == {}


def test_the_stream_is_sent_until_the_browser_goes(monkeypatch):
    s, popen = stream()

    class Gone(io.BytesIO):
        def write(self, b):
            super().write(b)
            raise BrokenPipeError

    r = Request("/web/stream")
    r.wfile = Gone()
    connect = WebStream.connect

    def primed(self):
        client = connect(self)
        popen.made[0].stdout.q.put(b"frame")
        return client
    monkeypatch.setattr(web.WebStream, "connect", primed)
    s._serve_stream(r)
    assert r.status == 200 and r.headers["Content-Type"] == "audio/aac" and r.close_connection
    assert r.wfile.getvalue() == b"frame"
    assert s._clients == {} and popen.made[0].killed



def test_the_status_says_what_is_heard_whom_the_product_listens_to_and_how_a_join_went():
    s, _ = stream()

    class Role:
        current = None

    class Listening:
        role, last_join = Role(), {"jid": "a", "state": "failed"}

    assert s.status() == {"feed": "silence", "listeningTo": None, "playing": None,
                          "sourceState": "", "sourceVolume": None, "join": None}
    s.listening = Listening()
    Listening.role.current = type("Cur", (), {"source_jid": "b"})()
    r = get(s, "/web/status")
    assert r.status == 200 and r.headers["Content-Type"] == "application/json"
    assert json.loads(r.wfile.getvalue()) == {"feed": "silence", "listeningTo": "b",
                                              "playing": None, "sourceState": "",
                                              "sourceVolume": None, "join": {"jid": "a", "state": "failed"}}


class Listened:
    """BeolinkIn while it listens to the product at 203.0.113.7."""

    class role:
        current = type("Cur", (), {"source_jid": "src@x"})()


def test_the_keys_go_to_the_product_listened_to(monkeypatch):
    from beo.mozart import facade
    s, _ = stream()
    monkeypatch.setattr(facade, "peer_by_jid", lambda jid: {"ipAddress": "203.0.113.7"})
    asked = []

    class Done:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout):
        asked.append((req.get_method(), req.full_url))
        if ":8080" in req.full_url:
            raise web.urllib.error.URLError("refused")
        return Done()

    s.urlopen = urlopen
    assert s.command_source("pause") == 409, "nothing is listened to"
    s.listening = Listened()
    assert s.command_source("dance") == 404
    assert s.command_source("skip") == 200
    assert asked == [("POST", "http://203.0.113.7:8080/BeoZone/Zone/Stream/Forward"),
                     ("POST", "http://203.0.113.7/api/v1/playback/command/skip")]
    r = Request("/web/source/play")
    r.command = "POST"
    s.serve(r, "/web/source/play")
    assert r.status == 200


def test_a_write_to_the_page_itself_is_refused():
    s, _ = stream()
    r = Request("/web/")
    r.command = "POST"
    s.serve(r, "/web")
    assert r.status == 405


def test_the_volume_set_is_the_sources(monkeypatch):
    from beo.mozart import facade
    s, _ = stream()
    s.listening = Listened()
    monkeypatch.setattr(facade, "peer_by_jid", lambda jid: {"ipAddress": "203.0.113.7"})
    asked = []

    class Done:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout):
        asked.append((req.get_method(), req.full_url, json.loads(req.data)))
        return Done()

    s.urlopen = urlopen
    r = Request("/web/source/volume")
    r.command, r.body = "POST", b'{"level": 25}'
    s.serve(r, "/web/source/volume")
    assert r.status == 200
    assert asked == [("PUT", "http://203.0.113.7:8080/BeoZone/Zone/Sound/Volume/Speaker/Level",
                      {"level": 25})]
    assert s.set_source_volume(muted=True) == 200 and asked[-1][2] == {"muted": True}
    assert s.set_source_volume() == 400


def test_the_sources_volume_is_read_from_the_source(monkeypatch):
    from beo.mozart import facade
    s, _ = stream()
    s.listening = Listened()
    monkeypatch.setattr(facade, "peer_by_jid", lambda jid: {"ipAddress": "203.0.113.7"})
    level = [13]

    def urlopen(url, timeout):
        if not isinstance(url, str):
            level[0] = json.loads(url.data)["level"]
            return io.BytesIO(b"{}")
        if ":8080/" in url:
            return io.BytesIO(json.dumps({"speaker": {"level": level[0], "muted": False,
                                                      "range": {"minimum": 0, "maximum": 90}}}).encode())
        raise web.urllib.error.URLError("no such route")

    s.urlopen = urlopen
    assert s.source_volume() == {"level": 13, "maximum": 90, "muted": False}
    assert s.set_source_volume(level=30) == 200
    assert s.source_volume()["level"] == 30, "a level just set is read again, not kept"


def test_the_products_that_play_along_are_chosen_from_the_page(monkeypatch, tmp_path):
    from beo.mozart import facade
    monkeypatch.setattr(facade, "PLAY_ON_FILE", str(tmp_path / "play-on"))
    monkeypatch.setattr(facade, "_play_on", [])
    s, _ = stream()
    r = Request("/web/play-on")
    r.command, r.body = "POST", json.dumps({"jids": ["a@x", "b@x"]}).encode()
    s.serve(r, "/web/play-on")
    assert r.status == 200 and json.loads(r.wfile.getvalue()) == {"jids": ["a@x", "b@x"]}
    assert json.loads(get(s, "/web/play-on").wfile.getvalue()) == {"jids": ["a@x", "b@x"]}
    bad = Request("/web/play-on")
    bad.command, bad.body = "POST", b"{}"
    s.serve(bad, "/web/play-on")
    assert bad.status == 400


def test_the_sources_are_listed_as_the_product_offers_them(monkeypatch):
    from beo.mozart import facade
    s, _ = stream()
    monkeypatch.setattr(facade, "source_choices",
                        lambda: [{"id": "b-2", "name": "CD", "active": False},
                                 {"id": "b-3", "name": "Radio", "active": True}])
    r = get(s, "/web/sources")
    assert r.status == 200 and r.headers["Content-Type"] == "application/json"
    assert json.loads(r.wfile.getvalue()) == {"items": [{"id": "b-2", "name": "CD", "active": False},
                                                        {"id": "b-3", "name": "Radio", "active": True}]}


class RecognitionSide:
    """The BeoLink side as far as recognition goes."""

    def __init__(self):
        self.switched = []

    def recognition_status(self):
        return {"running": bool(self.switched and self.switched[-1]), "listening": False,
                "available": True}

    def set_recognition(self, on):
        self.switched.append(on)


class DisplaySide:
    """The bus side as far as the machine's display goes."""

    def __init__(self):
        self.styles = []

    def display_style(self, first_line_only, scroll_step_s):
        self.styles.append((first_line_only, scroll_step_s))


def test_the_display_is_chosen_from_the_page_and_the_choice_is_kept(monkeypatch, tmp_path):
    from beo.mozart import facade
    kept = tmp_path / "display"
    monkeypatch.setattr(facade, "DISPLAY_FILE", str(kept))
    side = DisplaySide()
    monkeypatch.setattr(facade, "_ml", side)
    s, _ = stream()
    assert json.loads(get(s, "/web/display").wfile.getvalue()) == {
        "text": "full", "scroll": "normal", "available": True}
    r = Request("/web/display")
    r.command, r.body = "POST", json.dumps({"scroll": "off"}).encode()
    s.serve(r, "/web/display")
    assert r.status == 200 and json.loads(r.wfile.getvalue())["scroll"] == "off"
    r = Request("/web/display")
    r.command, r.body = "POST", json.dumps({"text": "place"}).encode()
    s.serve(r, "/web/display")
    assert json.loads(r.wfile.getvalue()) == {"text": "place", "scroll": "off", "available": True}
    assert side.styles == [(False, None), (True, None)]
    assert json.loads(kept.read_text()) == {"text": "place", "scroll": "off"}
    facade.set_ml_backend(side)
    assert side.styles[-1] == (True, None), "a restart takes the kept choice up again"
    bad = Request("/web/display")
    bad.command, bad.body = "POST", json.dumps({"scroll": "sideways"}).encode()
    s.serve(bad, "/web/display")
    assert bad.status == 400


def test_recognition_is_switched_from_the_page_and_the_choice_is_kept(monkeypatch, tmp_path):
    from beo.mozart import facade
    kept = tmp_path / "recognition"
    monkeypatch.setattr(facade, "RECOGNITION_FILE", str(kept))
    monkeypatch.setenv("BEO_RECOGNITION", "on")
    out = RecognitionSide()
    monkeypatch.setattr(facade, "_beolink_out", out)
    s, _ = stream()
    assert json.loads(get(s, "/web/recognition").wfile.getvalue())["enabled"] is True, \
        "without a choice on the page, the configuration says"
    r = Request("/web/recognition")
    r.command, r.body = "POST", json.dumps({"enabled": False}).encode()
    s.serve(r, "/web/recognition")
    assert r.status == 200 and json.loads(r.wfile.getvalue()) == {
        "enabled": False, "running": False, "listening": False, "available": True}
    assert out.switched == [False] and kept.read_text().strip() == "off"
    assert facade.recognition_wanted() is False, "the page's choice goes before the configuration"
    r = Request("/web/recognition")
    r.command, r.body = "POST", json.dumps({"enabled": True}).encode()
    s.serve(r, "/web/recognition")
    assert out.switched == [False, True] and json.loads(r.wfile.getvalue())["running"] is True
    bad = Request("/web/recognition")
    bad.command, bad.body = "POST", json.dumps({"enabled": "yes"}).encode()
    s.serve(bad, "/web/recognition")
    assert bad.status == 400 and out.switched == [False, True]


def test_without_the_beolink_side_recognition_reads_as_not_running(monkeypatch, tmp_path):
    from beo.mozart import facade
    monkeypatch.setattr(facade, "RECOGNITION_FILE", str(tmp_path / "recognition"))
    monkeypatch.delenv("BEO_RECOGNITION", raising=False)
    monkeypatch.setattr(facade, "_beolink_out", None)
    assert facade.recognition() == {"enabled": False, "running": False, "listening": False,
                                    "available": False}


def test_a_speaker_that_plays_along_has_its_volume_read_and_set_in_its_room(monkeypatch):
    from beo.mozart import facade
    s, _ = stream()
    known = {"kitchen@x": {"ipAddress": "203.0.113.8"}}
    monkeypatch.setattr(facade, "peer_by_jid", lambda jid: known.get(jid, {}))
    asked = []

    class Answer:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(self.body).encode()

    def urlopen(req, timeout):
        url = req if isinstance(req, str) else req.full_url
        asked.append(((req.get_method(), json.loads(req.data)) if not isinstance(req, str) else "GET", url))
        if ":8080" in url:
            raise web.urllib.error.URLError("a Mozart product has no 8080")
        return Answer({"level": {"level": 9}, "maximum": {"level": 90}, "muted": {"muted": False}})

    s.urlopen = urlopen
    r = get(s, "/web/peer/kitchen%40x/volume")
    assert r.status == 200 and json.loads(r.wfile.getvalue()) == {"level": 9, "maximum": 90,
                                                                  "muted": False}
    assert asked[-1] == ("GET", "http://203.0.113.8/api/v1/sound/volume")
    w = Request("/web/peer/kitchen%40x/volume")
    w.command, w.body = "POST", json.dumps({"level": 20}).encode()
    s.serve(w, "/web/peer/kitchen%40x/volume")
    assert w.status == 200
    assert asked[-1] == (("POST", {"level": 20}), "http://203.0.113.8/api/v1/sound/volume/level")
    stranger = get(s, "/web/peer/nobody%40x/volume")
    assert stranger.status == 404, "only a product the network has named is asked"


def test_the_settings_are_written_and_the_restart_waits_for_the_music(monkeypatch, tmp_path):
    from beo.mozart import facade
    from beo_adapter import admin
    env = tmp_path / "product.env"
    env.write_text("BEO_NAME=Den\nBEO_PRODUCT=beolab-28\n", encoding="utf-8")
    monkeypatch.setattr(admin, "ENV_FILE", str(env))
    monkeypatch.setattr(admin, "sound_cards", lambda: [])
    s, _ = stream()
    restarts = []
    s.restarter.request = lambda force=False: restarts.append(force) or ("now" if force else "waiting")
    monkeypatch.setattr(facade, "_active", dict(facade._active, state="started"))
    shown = json.loads(get(s, "/web/settings").wfile.getvalue())
    assert {x["key"]: x["value"] for x in shown["settings"]}["BEO_NAME"] == "Den"
    assert shown["quiet"] is False
    r = Request("/web/settings")
    r.command, r.body = "POST", json.dumps({"settings": {"BEO_NAME": "Kitchen", "BEO_ENROL": True}}).encode()
    s.serve(r, "/web/settings")
    assert r.status == 200 and json.loads(r.wfile.getvalue())["restart"] == "waiting"
    assert admin.read_env(str(env)) == {"BEO_NAME": "Kitchen", "BEO_PRODUCT": "beolab-28",
                                         "BEO_ENROL": "on"}
    same = Request("/web/settings")
    same.command, same.body = "POST", json.dumps({"settings": {"BEO_NAME": "Kitchen"}}).encode()
    s.serve(same, "/web/settings")
    assert json.loads(same.wfile.getvalue())["restart"] == "none" and restarts == [False]
    bad = Request("/web/settings")
    bad.command, bad.body = "POST", json.dumps({"settings": {"BEO_SERIAL": "1"}}).encode()
    s.serve(bad, "/web/settings")
    assert bad.status == 400 and admin.read_env(str(env))["BEO_NAME"] == "Kitchen"
    now = Request("/web/restart")
    now.command, now.body = "POST", json.dumps({"force": True}).encode()
    s.serve(now, "/web/restart")
    assert json.loads(now.wfile.getvalue())["restart"] == "now" and restarts == [False, True]


def test_an_update_is_not_started_while_music_plays_unless_forced(monkeypatch):
    from beo.mozart import facade
    from beo_adapter import admin
    s, _ = stream()
    started = []
    monkeypatch.setattr(admin, "start_update", lambda v, f: started.append((v, f)))
    monkeypatch.setattr(facade, "_active", dict(facade._active, state="started"))
    r = Request("/web/update/install")
    r.command, r.body = "POST", json.dumps({"version": "v0.3.0"}).encode()
    s.serve(r, "/web/update/install")
    assert r.status == 409 and started == []
    r = Request("/web/update/install")
    r.command, r.body = "POST", json.dumps({"version": "v0.3.0", "force": True}).encode()
    s.serve(r, "/web/update/install")
    assert r.status == 200 and started == [("v0.3.0", True)]


def test_the_link_rooms_are_searched_named_and_switched_on_through_the_bus(monkeypatch, tmp_path):
    from beo.mozart import facade

    class Bus(facade.MlBackend):
        def __init__(self):
            self.asked = []

        def link_rooms(self):
            return {"bus": True, "searching": False,
                    "rooms": [{"address": 6, "kind": "link room", "telegram": ""}]}

        def find_link_rooms(self):
            self.asked.append("search")
            return True

        def switch_on_link_room(self, address, source):
            if address > 0x7F:
                raise ValueError("not a link room's address")
            self.asked.append((address, source))
    bus = Bus()
    monkeypatch.setattr(facade, "_ml", bus)
    monkeypatch.setattr(web, "_room_names_file", lambda: str(tmp_path / "link-rooms.json"))
    s, _ = stream()
    assert json.loads(get(s, "/web/linkrooms").wfile.getvalue())["rooms"][0] == {
        "address": 6, "kind": "link room", "telegram": "", "name": ""}
    named = Request("/web/linkrooms/name")
    named.command, named.body = "POST", json.dumps({"address": 6, "name": "  Kitchen  "}).encode()
    s.serve(named, "/web/linkrooms/name")
    assert named.status == 200
    assert json.loads(get(s, "/web/linkrooms").wfile.getvalue())["rooms"][0]["name"] == "Kitchen"
    named.body = json.dumps({"address": 6, "name": ""}).encode()
    s.serve(named, "/web/linkrooms/name")
    assert web.room_names() == {}
    r = Request("/web/linkrooms/search")
    r.command = "POST"
    s.serve(r, "/web/linkrooms/search")
    on = Request("/web/linkrooms/on")
    on.command, on.body = "POST", json.dumps({"address": 6, "source": "N.MUSIC"}).encode()
    s.serve(on, "/web/linkrooms/on")
    bad = Request("/web/linkrooms/on")
    bad.command, bad.body = "POST", json.dumps({"address": 0xC1}).encode()
    s.serve(bad, "/web/linkrooms/on")
    assert (r.status, on.status, bad.status) == (202, 200, 400)
    assert bus.asked == ["search", (6, "N.MUSIC")]
    monkeypatch.setattr(facade, "_ml", None)
    assert json.loads(get(s, "/web/linkrooms").wfile.getvalue())["bus"] is False


def test_a_kept_cover_is_served_and_nothing_else_from_its_folder(tmp_path):
    from beo_adapter.recognition import Covers
    s, _ = stream()
    assert get(s, "/web/cover/0123456789abcdef0123.jpg").status == 404
    s.covers = Covers(folder=str(tmp_path), get=lambda url: b"\xff\xd8picture")
    url = "https://covers.example/front"
    assert s.covers.fetch(url)
    r = get(s, "/web/cover/" + Covers.name(url))
    assert (r.status, r.headers["Content-Type"], r.wfile.getvalue()) == (
        200, "image/jpeg", b"\xff\xd8picture")
    (tmp_path / "other.txt").write_text("not a cover")
    assert get(s, "/web/cover/other.txt").status == 404
    assert get(s, "/web/cover/../recognition.json").status == 404
    assert get(s, "/web/cover/0123456789abcdef0123.jpg").status == 404


def test_who_is_given_the_copy_of_a_cover_is_changed_from_the_page(monkeypatch, tmp_path):
    from beo.mozart import facade
    monkeypatch.setattr(facade, "COVERS_FILE", str(tmp_path / "covers"))
    monkeypatch.delenv("BEO_COVERS", raising=False)
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: None)
    s, _ = stream()
    assert json.loads(get(s, "/web/covers").wfile.getvalue()) == {
        "app": "origin", "remote": "origin", "listeners": "origin"}
    r = Request("/web/covers")
    r.command, r.body = "POST", json.dumps({"remote": "copy"}).encode()
    s.serve(r, "/web/covers")
    assert r.status == 200 and json.loads(r.wfile.getvalue())["remote"] == "copy"
    assert json.loads(get(s, "/web/covers").wfile.getvalue())["remote"] == "copy"
    for body in ({"remote": "http"}, ["remote"], "x"):
        bad = Request("/web/covers")
        bad.command, bad.body = "POST", json.dumps(body).encode()
        s.serve(bad, "/web/covers")
        assert bad.status == 400
    assert facade.covers()["remote"] == "copy"


def test_each_fetch_of_a_kept_cover_says_who_fetched_it_and_how_soon(tmp_path, caplog):
    from beo_adapter.recognition import Covers
    s, _ = stream()
    s.covers = Covers(folder=str(tmp_path), get=lambda url: b"\xff\xd8picture")
    url = "https://covers.example/front"
    assert s.covers.fetch(url)
    r = Request("/web/cover/" + Covers.name(url))
    r.client_address = ("192.0.2.20", 50000)
    with caplog.at_level(logging.INFO, logger="beo-adapter.web"):
        s.serve(r, r.path)
    assert r.status == 200
    assert any("fetched by 192.0.2.20" in m and " s after it was kept" in m for m in caplog.messages)


def test_the_own_sources_and_the_stations_are_set_from_the_page(tmp_path, monkeypatch):
    from beo_adapter import admin, own_sources, radio
    monkeypatch.setattr(own_sources, "OWN_FILE", str(tmp_path / "own.json"))
    monkeypatch.setattr(radio, "STATIONS_FILE", str(tmp_path / "radio.json"))
    env = {"BEO_SOURCE_CENTER": "on"}
    monkeypatch.setattr(admin, "read_env", lambda path=None: dict(env))
    monkeypatch.setattr(admin, "write_env", lambda changes, path=None: env.update(changes))
    monkeypatch.setattr(admin, "capture_cards", lambda: ["plughw:CARD=Din,DEV=0"])
    monkeypatch.setattr(admin, "sound_cards", lambda: ["plughw:CARD=Aux,DEV=0"])
    s, _ = stream()

    def post(path, body):
        r = Request(path)
        r.command, r.body = "POST", json.dumps(body).encode()
        s.serve(r, path)
        return r.status, json.loads(r.wfile.getvalue() or b"{}")

    shown = json.loads(get(s, "/web/own").wfile.getvalue())
    assert shown["inputs"] == ["plughw:CARD=Din,DEV=0"] and shown["center"] is True
    code, body = post("/web/own", {"rows": {"linein": {"on": True, "input": "plughw:CARD=Din,DEV=0",
                                                       "bus": "A.AUX", "name": "Record player"}},
                                   "aux": "plughw:CARD=Aux,DEV=0"})
    assert code == 200 and body["restart"] is True
    assert own_sources.read_own()["linein"].bus == "A.AUX"
    assert env["BEO_AUX_DEVICE"] == "plughw:CARD=Aux,DEV=0"
    code, body = post("/web/own", {"rows": {"beoradio": {"on": True, "bus": "A.AUX"}}, "aux": ""})
    assert code == 400 and "aux" in body["error"]

    code, body = post("/web/radio", {"stations": [{"name": "One", "url": "http://one"},
                                                  {"name": "Two", "url": "http://two"}]})
    assert code == 200 and [x["name"] for x in body["stations"]] == ["One", "Two"]
    code, body = post("/web/radio", {"number": 2})
    assert code == 200 and body["current"] == 1
    assert post("/web/radio", {"number": 7})[0] == 400
    monkeypatch.setattr(radio, "search", lambda words: [{"name": words}])
    r = Request("/web/radio/search?q=p1")
    s.serve(r, "/web/radio/search")
    assert json.loads(r.wfile.getvalue()) == {"stations": [{"name": "p1"}]}
