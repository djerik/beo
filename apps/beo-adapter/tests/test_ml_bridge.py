"""MlBridge: the machine's status reaches the facade, app commands reach the bus."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from beo.masterlink.bus import MlTransport                      # noqa: E402
from beo.masterlink.codec import (Telegram, checksum, decode_beo4, Beo4, LOCK_REQUEST,   # noqa: E402
                                  LOCK_TRANSFER, lock_telegram)
from beo.mozart import facade                           # noqa: E402
from beo.masterlink.profiles import BS9000                        # noqa: E402
from beo_adapter.ml_bridge import MlBridge                        # noqa: E402
from beo_adapter.classics_adapter_profile import ClassicsAdapterProfile     # noqa: E402
from beo_adapter import radio                                     # noqa: E402

import pytest                                              # noqa: E402


@pytest.fixture(autouse=True)
def classics_adapter_product():
    """The facade defaults to a plain speaker, which has no discs.

    A speaker would reject disc 3 as out of range, and rightly so. The service
    sets the product in run(); a test that drives disc state has to do the same
    rather than rely on whatever another test left behind.
    """
    facade._apply_profile(ClassicsAdapterProfile())

STATUS = bytearray.fromhex("83c10114008d008715048d0100000008010100ffff0201ffffffffffffffff1700")


def status(disc, track, state, mask):
    raw = bytearray(STATUS)
    raw[15], raw[17], raw[19], raw[21] = mask, disc, (0xFF if track is None else track), state
    raw[-2] = checksum(bytes(raw[:-2]))
    return Telegram.parse(bytes(raw))


def master_answers(sent, statuses):
    """What a master answers a link room that changes source: the key, the
    presence question, and CONNECTED to the source asked for, followed by
    the machine's own status for it when `statuses` has one."""
    if sent.payload_type == 0x5C and sent.flag == LOCK_REQUEST:
        return [lock_telegram(LOCK_TRANSFER, sent.frm, frm=0xC1)]
    if sent.payload_type == 0x04 and sent.typ == 0x0B:
        return [Telegram.build(sent.frm, sent.to, 0x14, 0x04, bytes([0x01, 0x02, 0x01]), flag=0x04)]
    if sent.payload_type == 0x45 and sent.payload[1] in statuses:
        code = sent.payload[1]
        return [Telegram.build(sent.frm, sent.to, 0x14, 0x44,
                               bytes([0x02, code, 0x00, 0x02, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0xFF]),
                               flag=0x05)] + [t for t in [statuses[code]] if t is not None]
    return []


def connects(fake, code):
    """The connection to a source that went out."""
    return [t for t in fake.sent if t.payload_type == 0x45 and t.payload[1] == code]


class Fake(MlTransport):
    def __init__(self):
        self.sent = []
        self._on = None
        self.statuses = {}          # source -> the machine's status once connected to it

    def start(self, on):
        self._on = on

    def inject(self, tg, delay=0.01):
        threading.Timer(delay, self._on, args=(tg,)).start()

    def send(self, tg):
        self.sent.append(tg)
        for i, answer in enumerate(master_answers(tg, self.statuses)):
            self.inject(answer, delay=0.01 * (i + 1))
        k = decode_beo4(tg)
        if k and k[0] == Beo4.STEP_UP:
            self.inject(status(3, 5, 0x02, 0x08))


def wait(pred, t=2.0):
    end = time.monotonic() + t
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_status_reaches_facade_and_skip_reaches_bus():
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    fake.inject(status(3, 4, 0x02, 0x2A))
    assert wait(lambda: facade._active["cd"] == 3 and facade._active["track"] == 4)
    assert facade._active["state"] == "started"
    br.press("skip")
    assert wait(lambda: facade._active["track"] == 5)
    assert any(decode_beo4(t) and decode_beo4(t)[0] == Beo4.STEP_UP for t in fake.sent)
    br.close()


def test_request_audio_sends_link_room_request():
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    assert br.request_audio() is True
    assert wait(lambda: any(t.body.hex() == "c106010b000000450701028d0002010000" for t in fake.sent))
    br.close()


def radio_status():
    raw = bytearray(STATUS)
    raw[10], raw[15], raw[21] = 0x6F, 0x20, 0x02
    raw[-2] = checksum(bytes(raw[:-2]))
    return Telegram.parse(bytes(raw))


def source_status(code, frm=0xC1):
    raw = bytearray(STATUS)
    raw[1], raw[10], raw[15], raw[21] = frm, code, 0x20, 0x02
    raw[-2] = checksum(bytes(raw[:-2]))
    return Telegram.parse(bytes(raw))


def test_a_television_source_is_picked_on_the_video_master(monkeypatch):
    from beo_adapter.machines import on_the_bus
    machine = on_the_bus("bs9000", "beovision")[0]
    facade._apply_profile(machine.profile())
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="stopped"))
    monkeypatch.setattr(facade, "_power", {"value": "standby"})

    fake = Fake()
    fake.statuses = {0x0B: source_status(0x0B, frm=0xC0)}
    br = MlBridge(machine.bus_profile, transport=fake, source_center=False)
    br.start()
    br.select_source("TV")
    assert wait(lambda: facade._active["source"] == "TV" and facade._power["value"] == "on")
    assert [t.to for t in connects(fake, 0x0B)] == [0xC0]
    assert not any(decode_beo4(t) for t in fake.sent)
    # a key while the television plays goes to it
    br.press("skip")
    assert wait(lambda: fake.sent[-1].to == 0xC0 and fake.sent[-1].body[-1] == Beo4.STEP_UP)


def test_the_bus_taken_by_a_source_the_product_does_not_show_stops_the_product(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, cd=1, source=None, state="started"))
    monkeypatch.setattr(facade, "_power", {"value": "on"})
    stopped = []
    monkeypatch.setattr(facade, "go_standby", lambda from_app=True: stopped.append(from_app))
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    fake.inject(source_status(0x0B, frm=0xC0))
    assert wait(lambda: stopped == [False])


def test_the_radio_is_connected_to_and_shown_when_the_machine_says_so(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="stopped"))
    monkeypatch.setattr(facade, "_power", {"value": "standby"})
    fake = Fake()
    fake.statuses = {0x6F: radio_status()}
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    br.select_source("RADIO")
    assert wait(lambda: facade._active["source"] == "RADIO" and facade._power["value"] == "on")
    assert [t.body.hex() for t in connects(fake, 0x6F)] == ["c106010b000000450701026f0002010000"]
    assert not any(decode_beo4(t) for t in fake.sent)
    assert facade.current_source()["name"] == "Radio"
    assert facade.now_metadata()["title"] == "Radio"
    assert [(c["name"], c["active"]) for c in facade.source_choices()] == [("CD", False), ("Radio", True)]
    # a key on the radio is addressed to the radio, and its sound is there
    # already: connected to it, nothing more is asked
    br.press("skip")
    assert wait(lambda: fake.sent[-1].body[-2:] == bytes([0x6F, Beo4.STEP_UP]))
    # and so is a digit: a preset on the radio
    br.press("4")
    assert wait(lambda: fake.sent[-1].body[-2:] == bytes([0x6F, Beo4.DIGIT_4]))
    br.request_audio()
    time.sleep(0.2)
    assert len(connects(fake, 0x6F)) == 1
    # and a disc status takes the app back to the CD
    fake.inject(status(2, 1, 0x02, 0x2A))
    assert wait(lambda: facade._active["source"] is None and facade._active["cd"] == 2)
    assert facade.current_source()["type"] == {"value": "classicsAdapter"}
    assert [c["active"] for c in facade.source_choices()] == [True, False]
    br.close()


def test_the_app_picks_the_radio_from_the_source_list(monkeypatch):
    chosen = []

    class Machine(facade.MlBackend):
        def select_source(self, name):
            chosen.append(name)
    events = []
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: events.append((name, data)))
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None))
    monkeypatch.setattr(facade, "_ml", Machine())
    menu = facade.remote_menu()
    radio = menu[facade.plain_source("RADIO").item_id]
    assert menu[ClassicsAdapterProfile.REMOTE_SOURCE_ID]["nextSiblingMenuItemId"] == radio["id"]
    assert radio["label"] == "Radio" and radio["content"]["contentUri"] == "lineIn"
    h = object.__new__(facade.Handler)
    sent = []
    h._send = lambda obj, code=200: sent.append(code)
    h._activate(radio["id"])
    assert sent == [200] and wait(lambda: chosen == ["RADIO"])
    assert ("WebSocketEventSourceChange", facade.mozart_source("lineIn", "Radio", "lineIn")) in events


def test_the_app_picking_the_discs_connects_to_the_machine_s_first_source(monkeypatch):
    """A machine left on another source is taken back to its discs, by
    connecting to them and with no key."""
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: None)
    monkeypatch.setattr(facade, "_active", dict(facade._active, source="RADIO"))
    fake = Fake()
    fake.statuses = {BS9000.main.code: status(1, 1, 0x02, 0x2A)}
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    monkeypatch.setattr(facade, "_ml", br)
    try:
        h = object.__new__(facade.Handler)
        h._send = lambda obj, code=200: None
        h._activate(ClassicsAdapterProfile.REMOTE_SOURCE_ID)
        assert wait(lambda: br.player.connected == BS9000.main.code)
        assert [t.payload[1] for t in fake.sent if t.payload_type == 0x45] == [BS9000.main.code]
        assert not any(decode_beo4(t) for t in fake.sent)
        assert facade._active["source"] is None
        assert facade.current_source()["type"] == {"value": "classicsAdapter"}
    finally:
        br.close()


class Presses:
    """Stands in for the bus: records the keys a bridge sends."""

    def __init__(self):
        self.sent = []

    def press(self, key, *, source=0x8D, to=0xC1, dest=0x01, gap_s=None):
        self.sent.append((int(key), source, dest))


def volume_bridge():
    br = MlBridge(BS9000, transport=Fake(), source_center=False)
    br.bus = Presses()
    return br


def walk(br):
    """One pass of the walker, without its thread."""
    br._volume_wake.set()
    stop = br._stop

    class Once:
        def __init__(self):
            self.calls = 0

        def is_set(self):
            # outer loop once, inner loop until it breaks by itself
            self.calls += 1
            return self.calls > 200
    br._stop = Once()
    import threading
    t = threading.Thread(target=br._volume_walker, daemon=True)
    t.start()
    t.join(0.5)
    br._stop = stop


def test_the_first_volume_is_where_counting_starts_and_the_next_is_walked_to():
    br = volume_bridge()
    br.volume(30)
    walk(br)
    assert br.bus.sent == []
    br.volume(36)
    walk(br)
    assert br.bus.sent == [(0x60, 0x8D, 0x01)] * 3 and br._volume_at == 36
    br.volume(33)
    walk(br)
    assert br.bus.sent[3:] == [(0x64, 0x8D, 0x01)] and br._volume_at == 34


def test_the_form_of_a_volume_key_can_be_spelled_out():
    br = volume_bridge()
    assert br.set_volume_form("src=0x7a,dest=0x0f,rel") == {"src": 0x7A, "dest": 0x0F, "rel": True}
    assert br.raw_key("0x60,src=0x7a,rel") == "0x60 {'src': 122, 'rel': True}"
    assert br.bus.sent == [(0x60, 0x7A, 0x01), (0x7E, 0x7A, 0x01)]
    assert br.set_volume_form("src=auto,rel=0")["src"] is None
    import pytest
    with pytest.raises(ValueError):
        br.set_volume_form("speed=3")


def test_the_default_volume_is_kept_and_is_where_a_machine_switched_on_stands(tmp_path, monkeypatch):
    kept = tmp_path / "volume-default"
    monkeypatch.setattr(facade, "VOLUME_FILE", str(kept))
    before = dict(facade._volume)
    br = volume_bridge()
    monkeypatch.setattr(facade, "_ml", br)
    try:
        facade.set_default_volume(44)
        assert kept.read_text().split() == ["44"] and facade._stored_default() == 44
        facade.set_default_volume(500)                 # never past the top of the scale
        assert facade._volume["default"] == facade._volume["maximum"]
        facade.set_default_volume(30)
        facade.machine_switched_on()
        assert facade._volume["level"] == 30 and br._volume_at == 30 and br.bus.sent == []
        facade.set_volume(level=34)                    # counted from the start volume
        walk(br)
        assert [k for k, _, _ in br.bus.sent] == [0x60, 0x60]
    finally:
        facade._volume.update(before)


def test_a_machine_shown_as_a_menu_reports_cd_as_a_menu_source(monkeypatch):
    """With the app shown no discs, CD is one of the menu's sources, and the
    machine on it is that source, not a disc."""
    from beo.masterlink.profiles import BS3000
    from beo.mozart.profile import ProductProfile
    from beo_adapter.classics_adapter_profile import plain_sources
    profile = ProductProfile()
    profile.plain_sources = plain_sources(["CD", "RADIO"])
    facade._apply_profile(profile)
    monkeypatch.setattr(facade, "_active", dict(facade._active, source="RADIO", state="stopped"))
    fake = Fake()
    br = MlBridge(BS3000, transport=fake, source_center=False)
    br.start()
    fake.inject(status(0, 2, 0x02, 0x20))
    assert wait(lambda: facade._active["source"] == "CD")
    br.close()


def test_a_standby_reported_while_the_machine_switches_source_is_the_switch(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="started"))
    monkeypatch.setattr(facade, "_power", {"value": "on"})
    gone = []
    monkeypatch.setattr(facade, "go_standby", lambda from_app=True: gone.append(from_app))

    fake = Fake()
    fake.statuses = {0x6F: None}        # connected, the machine's own status sent by the test
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    fake.inject(status(1, 1, 0x02, 0x2A))
    assert wait(lambda: facade._active["state"] == "started")
    br.select_source("RADIO")
    assert wait(lambda: connects(fake, 0x6F))
    # between the two sources the machine says standby: not a standby
    fake.inject(status(1, 1, 0x06, 0x2A))
    time.sleep(0.3)
    assert gone == []
    fake.inject(radio_status())
    assert wait(lambda: facade._active["source"] == "RADIO")
    assert wait(lambda: br._switching.done())
    # afterwards a standby is what it says
    fake.inject(status(1, 1, 0x06, 0x2A))
    assert wait(lambda: gone == [False])
    br.close()


def test_a_listeners_key_goes_the_way_of_the_apps_command(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="started", cd=1, track=1))
    sent = []
    monkeypatch.setattr(facade, "ml_send", lambda *keys, gap=0.35: sent.extend(keys))
    told = []
    monkeypatch.setattr(facade, "_beolink_out", type("Out", (), {"set_state": staticmethod(told.append)})())
    facade.listener_key(0x36)
    assert sent == ["stop"] and facade._active["state"] == "paused" and told == ["pause"]
    facade.listener_key(0x35)
    assert sent == ["stop", "play"] and facade._active["state"] == "started" and told == ["pause", "play"]
    facade.listener_key(0x7E)
    assert sent == ["stop", "play"]


def test_a_listener_that_comes_and_goes_by_itself_is_drawn_and_undrawn(monkeypatch):
    events = []
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: events.append((name, data)))
    monkeypatch.setattr(facade, "_beolink_listeners", [])
    monkeypatch.setattr(facade, "_active", dict(facade._active, state="started"))
    facade.listener_joined("2730.1200322.90000010@products.bang-olufsen.com")
    assert facade._beolink_listeners == ["2730.1200322.90000010@products.bang-olufsen.com"]
    assert events[-1][0] == "WebSocketEventBeolinkJoinResult" and events[-1][1]["type"] == "expand"
    facade.listener_left("2730.1200322.90000010@products.bang-olufsen.com")
    assert facade._beolink_listeners == []
    assert events[-1] == ("WebSocketEventNotification", {"value": "beolinkListeners", "code": ""})
    facade.listener_left("nobody@products.bang-olufsen.com")
    assert len(events) == 2


def test_a_listeners_digit_chooses_the_disc_and_the_rest_do_nothing(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="stopped", cd=1, track=4))
    monkeypatch.setattr(facade, "_ml", None)
    events = []
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: events.append((name, data)))
    monkeypatch.setattr(facade, "_beolink_out", None)
    facade.listener_key(0x03)
    assert (facade._active["cd"], facade._active["track"], facade._active["state"]) == (3, 1, "started")
    assert events[0][0] == "WebSocketEventSourceChange" and events[0][1]["name"] == "CD 3"
    before = dict(facade._active)
    facade.listener_key(0x09)
    facade.listener_key(0x00)
    assert facade._active == before


def test_a_listeners_digit_on_another_source_is_that_source_s_and_no_disc(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source="RADIO", state="started", cd=2, track=5))
    monkeypatch.setattr(facade, "_beolink_out", None)
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: None)
    pressed, discs = [], []
    monkeypatch.setattr(facade, "_ml", type("Ml", (), {"press": staticmethod(pressed.append),
                                                      "select_disc": staticmethod(discs.append),
                                                      "goto_track": staticmethod(discs.append)})())
    monkeypatch.setattr(facade, "ml_select_disc", discs.append)
    facade.listener_key(0x03)
    facade.listener_key(0x20)                           # GO means nothing on the radio
    facade.listener_key(0x07)
    facade.listener_key(0x00)
    assert pressed == ["3", "7", "0"]
    assert discs == []
    assert (facade._active["source"], facade._active["cd"]) == ("RADIO", 2)


def test_go_then_digits_from_a_listener_is_a_track_and_a_digit_alone_a_disc(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="started", cd=2, track=1))
    monkeypatch.setattr(facade, "_beolink_out", None)
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: None)
    monkeypatch.setattr(facade, "TRACK_DIGITS_S", 0.3)
    gone = []
    monkeypatch.setattr(facade, "_ml", type("Ml", (), {"goto_track": staticmethod(gone.append),
                                                      "select_disc": staticmethod(lambda n: None)})())
    monkeypatch.setattr(facade, "ml_select_disc", lambda n: None)
    facade.listener_key(0x20)
    facade.listener_key(0x01)
    facade.listener_key(0x02)
    assert gone == [12]                                 # two digits make the track at once
    facade.listener_key(0x20)
    facade.listener_key(0x07)
    assert gone == [12]
    time.sleep(0.5)
    assert gone == [12, 7]                              # one digit, then the pause
    chosen = []
    monkeypatch.setattr(facade, "set_pending_cd", chosen.append)
    time.sleep(0.4)
    facade.listener_key(0x03)                           # long after GO: a disc again
    assert chosen == [3] and gone == [12, 7]
    facade.listener_key(0x13)                           # the centre button is GO too
    facade.listener_key(0x04)
    facade.listener_key(0x05)
    assert gone == [12, 7, 45]


def test_a_disc_said_to_play_is_stopped_once_the_machine_takes_the_network_source(monkeypatch):
    class SourceCenter:
        metadata = {}
        active = None

        def wake(self, source):
            return True
    br = MlBridge(BS9000, transport=Fake(), source_center=False)
    br.source_center = SourceCenter()
    monkeypatch.setattr(br.player, "distributed_source", lambda timeout=1.5: 0x7a)
    facade.apply_ml_state(cd=1, track=3, state="started")
    assert br.network_source_started("Radio")
    assert facade._active["state"] == "stopped"


def test_a_machine_on_the_network_source_is_switched_off_with_the_release_when_the_stream_ends(monkeypatch):
    from concurrent.futures import Future

    class SourceCenter:
        active = "N.MUSIC"
    br = MlBridge(BS9000, transport=Fake(), source_center=False)
    br.source_center = SourceCenter()
    asked = []

    def standby():
        asked.append("standby")
        f = Future()
        f.set_result(None)
        return f
    monkeypatch.setattr(br.player, "standby", standby)
    br.network_source_stopped()
    assert asked == ["standby"] and br.source_center.active is None


def test_the_machine_asking_for_a_network_source_by_itself_is_told_on():
    br = MlBridge(BS9000, transport=Fake(), source_center=True)
    asked = []
    br.on_network_source_asked = asked.append
    br._waking = True
    br._network_source_asked("N.MUSIC")
    br._waking = False
    br._network_source_asked("N.RADIO")
    assert asked == ["N.RADIO"]
    # the source the stream already plays on is not asked for again
    br.network_source = "N.MUSIC"
    br._network_source_asked("N.MUSIC")
    assert asked == ["N.RADIO"]


def test_a_stream_for_a_source_the_machine_asked_for_is_played_there_without_waking_it(monkeypatch):
    br = MlBridge(BS9000, transport=Fake(), source_center=True)
    woken = []
    monkeypatch.setattr(br.source_center, "wake", lambda source: woken.append(source))
    monkeypatch.setattr(br.source_center, "announce", lambda source: None)
    br.source_center.active = "N.RADIO"
    assert br.network_source_started("Test Station")
    assert woken == [] and br.network_source == "N.RADIO"
    assert br.source_center.metadata["N.RADIO"].text == "Test Station"


def test_only_letting_go_of_the_source_the_stream_plays_on_ends_it():
    br = MlBridge(BS9000, transport=Fake(), source_center=True)
    left = []
    br.on_network_source_left = lambda: left.append(True)
    br.network_source = "N.RADIO"
    br._network_source_left("N.MUSIC")
    assert left == [] and br.network_source == "N.RADIO"
    br._network_source_left("N.RADIO")
    assert left == [True] and br.network_source is None


def test_a_network_source_with_nothing_to_play_says_so_on_the_display(monkeypatch):
    br = MlBridge(BS9000, transport=Fake(), source_center=True)
    announced = []
    monkeypatch.setattr(br.source_center, "announce", announced.append)
    br.source_center.active = "N.MUSIC"
    br.network_source_empty("N.MUSIC")
    assert br.source_center.metadata["N.MUSIC"].text == "NO SELECTION"
    assert announced == ["N.MUSIC"]
    # with nobody to play it, the same
    br.source_center.active = "N.RADIO"
    br._network_source_asked("N.RADIO")
    assert br.source_center.metadata["N.RADIO"].text == "NO SELECTION"


def test_the_clock_the_machine_broadcasts_while_off_leaves_it_off(monkeypatch):
    def telegram(hexes):
        raw = bytearray.fromhex(hexes)
        raw[-2] = checksum(bytes(raw[:-2]))
        return Telegram.parse(bytes(raw))
    off_on_radio = telegram("83c10114006f00871504" "6f01000000" "7e01ffffffff06ffffffffffffffffff0000")
    clock = telegram("80c1011400000040" "0b0b0a00032330000023122606" "0000")
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="stopped"))
    monkeypatch.setattr(facade, "_power", {"value": "standby"})
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    fake.inject(off_on_radio)
    assert wait(lambda: br.player.state.play_state.name == "STANDBY")
    fake.inject(clock)
    assert wait(lambda: br.player.state.clock is not None)
    time.sleep(0.1)
    assert facade._power["value"] == "standby" and facade._active["source"] is None
    br.close()


def test_the_disc_the_machine_goes_on_with_does_not_take_over_from_an_own_source(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="stopped"))
    monkeypatch.setattr(facade, "_power", {"value": "on"})
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    fake.inject(status(3, 4, 0x02, 0x2A))
    assert wait(lambda: facade._active["cd"] == 3 and facade._active["state"] == "started")
    # one of the product's own sources begins, which the machine is not told of
    facade._active.update(source="RADIO", state="started")
    fake.inject(status(3, 5, 0x02, 0x08))
    assert wait(lambda: br.player.state.track == 5)
    fake.inject(status(3, 5, 0x01, 0x20))
    assert wait(lambda: br.player.state.play_state.name == "STOP")
    time.sleep(0.1)
    assert facade._active["source"] == "RADIO"
    # the machine started on its discs again takes the product back
    fake.inject(status(3, 5, 0x02, 0x20))
    assert wait(lambda: facade._active["source"] is None and facade._active["track"] == 5)
    br.close()


def test_the_machine_s_standby_leaves_an_own_source_it_does_not_play_and_all_off_ends_it(
        monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="stopped"))
    monkeypatch.setattr(facade, "_power", {"value": "on"})
    unrouted = [True]
    monkeypatch.setattr(facade, "own_unrouted", lambda: unrouted[0])
    gone = []
    monkeypatch.setattr(facade, "go_standby", lambda from_app=True: gone.append(from_app))
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    fake.inject(status(3, 4, 0x01, 0x2A))
    assert wait(lambda: br.player.state.play_state.name == "STOP")
    facade._active.update(source="RADIO", state="started")
    # the machine switches itself off beside the product's own source
    fake.inject(status(3, 4, 0x06, 0x2A))
    assert wait(lambda: br.player.state.play_state.name == "STANDBY")
    time.sleep(0.1)
    assert gone == []
    # a RELEASE to the source center alone is not everything switched off
    fake.inject(Telegram.parse(bytes.fromhex("c2c1010a7a00001100021b00")))
    time.sleep(0.1)
    assert gone == []
    fake.inject(Telegram.parse(bytes.fromhex("80c1010a0000001100015e00")))
    assert wait(lambda: gone == [False])
    # with a source that goes into the machine, its standby is the product's
    unrouted[0] = False
    fake.inject(Telegram.parse(bytes.fromhex("80c1010a0000001100015e00")))
    fake.inject(status(3, 4, 0x01, 0x2A))
    assert wait(lambda: br.player.state.play_state.name == "STOP")
    fake.inject(status(3, 4, 0x06, 0x2A))
    assert wait(lambda: gone == [False, False])
    br.close()


def test_the_machine_switched_off_for_an_own_source_leaves_the_product_on(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="started"))
    monkeypatch.setattr(facade, "_power", {"value": "on"})
    monkeypatch.setattr(facade, "own_unrouted", lambda: True)
    gone = []
    monkeypatch.setattr(facade, "go_standby", lambda from_app=True: gone.append(from_app))
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    assert br.machine_on() is False, "not known to be on before it says so"
    fake.inject(status(3, 4, 0x02, 0x2A))
    assert wait(br.machine_on)
    facade._active.update(source="RADIO")
    br.switch_off_beside()
    assert wait(lambda: any(t.body[7:8] == bytes([0x11]) for t in fake.sent)), "the machine's RELEASE"
    fake.inject(Telegram.parse(bytes.fromhex("80c1010a0000001100015e00")))
    fake.inject(status(3, 4, 0x06, 0x2A), delay=0.05)
    assert wait(lambda: br.player.state.play_state.name == "STANDBY")
    time.sleep(0.1)
    assert gone == [] and not br.machine_on()
    br.close()


def test_the_machine_counts_as_on_on_a_stopped_disc_and_on_its_radio(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="stopped"))
    monkeypatch.setattr(facade, "_power", {"value": "on"})
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    fake.inject(status(3, 4, 0x01, 0x2A))
    assert wait(lambda: br.player.state.play_state.name == "STOP")
    assert br.machine_on()
    fake.inject(radio_status())
    assert wait(lambda: br.player.state.source == 0x6F)
    assert br.machine_on()
    fake.inject(status(3, 4, 0x06, 0x2A))
    assert wait(lambda: not br.machine_on())
    br.close()


def test_a_machine_on_the_network_source_is_switched_off_for_an_own_source(monkeypatch):
    from concurrent.futures import Future

    class SourceCenter:
        active = "N.MUSIC"
    br = MlBridge(BS9000, transport=Fake(), source_center=False)
    br.source_center = SourceCenter()
    asked = []

    def standby():
        asked.append("standby")
        f = Future()
        f.set_result(None)
        return f
    monkeypatch.setattr(br.player, "standby", standby)
    br.switch_off_beside()
    assert asked == ["standby"] and br.source_center.active is None


def test_the_machine_s_radio_chosen_after_an_own_source_plays_and_is_the_product_s(
        monkeypatch, tmp_path):
    from beo_adapter import own_sources
    from beo_adapter.own_sources import OwnSource, OwnSources

    own = {own_sources.RADIO: OwnSource(own_sources.RADIO, "Internet radio", "", own_sources.NONE)}
    profile = ClassicsAdapterProfile()
    profile.plain_sources = tuple(profile.plain_sources) + tuple(own_sources.plain_sources(own))
    facade._apply_profile(profile)
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="started"))
    monkeypatch.setattr(facade, "_power", {"value": "on"})
    monkeypatch.setattr(facade, "_plain_playing", {})
    monkeypatch.setattr(facade, "_beolink_in", None)
    monkeypatch.setattr(facade.notifier, "send", lambda *a: None)
    monkeypatch.setattr(facade, "own_bus_source", facade.own_bus_source)
    monkeypatch.setattr(facade, "own_unrouted", facade.own_unrouted)
    gone = []
    monkeypatch.setattr(facade, "go_standby", lambda from_app=True: gone.append(from_app))
    fake = Fake()
    fake.statuses = {0x6F: radio_status()}
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    product = OwnSources(br, own, stations=radio.Stations(str(tmp_path / "radio.json")))
    monkeypatch.setattr(facade, "_ml", product)
    try:
        fake.inject(status(3, 4, 0x02, 0x2A))
        assert wait(br.machine_on)
        # the internet radio switches the machine off and the product stays on
        assert facade.activate_source(facade.plain_source(own_sources.RADIO).item_id)
        assert wait(lambda: any(t.body[7:8] == bytes([0x11]) for t in fake.sent))
        fake.inject(status(3, 4, 0x06, 0x2A))
        assert wait(lambda: not br.machine_on())
        time.sleep(0.1)
        assert gone == [] and product.active == own_sources.RADIO
        # the machine's radio: it is connected to, the own source stops, and
        # the radio is what the product plays once the machine says so
        assert facade.activate_source(facade.plain_source("RADIO").item_id)
        assert wait(lambda: connects(fake, 0x6F))
        assert wait(lambda: br.player.state.source == 0x6F)
        assert wait(lambda: product.active is None)
        assert facade._active["source"] == "RADIO" and facade._power["value"] == "on"
        assert facade.own_unrouted() is False
        # its sound is on the bus by the connection: asked for, nothing more goes out
        assert wait(lambda: br.player.connected == 0x6F)
        product.request_audio()
        time.sleep(0.2)
        assert [t.body.hex() for t in connects(fake, 0x6F)] == ["c106010b000000450701026f0002010000"]
        # the machine switched off, once the switch is over, switches the product off with it
        assert wait(lambda: br._switching.done())
        fake.inject(status(3, 4, 0x06, 0x2A))
        assert wait(lambda: gone == [False])
    finally:
        product._stop.set()
        br.close()


def test_the_discs_chosen_after_the_radio_are_connected_to_once(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, source="RADIO", state="started"))
    monkeypatch.setattr(facade, "_power", {"value": "on"})
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    fake.inject(radio_status())
    assert wait(lambda: br.player.state.source == 0x6F)
    # the app chooses the discs: connected to them, and the sound asked for
    # meanwhile is that same connection, not a second one
    facade._active["source"] = None
    br.select_source()
    br.request_audio()
    assert wait(lambda: any(t.body[7:8] == bytes([0x45]) for t in fake.sent))
    time.sleep(0.3)
    asked = [t.body.hex() for t in fake.sent if t.body[7:8] == bytes([0x45])]
    assert asked == ["c106010b000000450701028d0002010000"]
    br.close()


def test_everything_switched_off_by_the_television_switches_the_product_off(monkeypatch):
    monkeypatch.setattr(facade, "_active", dict(facade._active, cd=1, source=None, state="started"))
    monkeypatch.setattr(facade, "_power", {"value": "on"})
    gone = []
    monkeypatch.setattr(facade, "go_standby", lambda from_app=True: gone.append(from_app))
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    try:
        fake.inject(status(1, 1, 0x02, 0x2A))
        assert wait(br.machine_on)
        # the machine stops without saying standby; the video master's all-off follows
        fake.inject(status(1, 1, 0x01, 0x20))
        fake.inject(Telegram.from_body_hex("80c0010a000000110001"), delay=0.05)
        assert wait(lambda: gone == [False])
    finally:
        br.close()


def test_the_disc_s_text_reaches_the_display_without_the_source_center_role():
    fake = Fake()
    br = MlBridge(BS9000, transport=fake, source_center=False)
    br.start()
    assert br.source_center is None
    br.show_on_display(["CD 2 TRACK 3", "Artist", "Song"])
    head = "83c2012c008d000611000302"
    assert wait(lambda: any(t.hex.startswith(head) for t in fake.sent))
    br.close()
