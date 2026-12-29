import json

import pytest

from beo.masterlink import mdt2
from beo.mozart import facade
from beo.mozart.profile import ProductProfile
from beo_adapter import datalink, own_sources, switches
from beo_adapter.datalink import (DL80, DL86, GAP86, STATUS86, Datalink, Dl80Decoder,
                                  Dl86Decoder, describe, dl80_durations, dl86_durations, dl86_key,
                                  dl86_status, find_lirc, parse_frame)
from beo_adapter.own_sources import LINEIN, OwnSource, OwnSources

from test_own_sources import AUX_OUT, Capture, Machine, Playback, until

DIN = "plughw:CARD=Din,DEV=0"


def timings(durations):
    """Lengths as the receiver gives them: low first, low and idle in turn."""
    return [(i % 2 == 0, us) for i, us in enumerate(durations)]


# ---- DL'80 -----------------------------------------------------------------
def test_a_dl80_byte_is_eight_units_with_a_low_one_sent_twice():
    # a9 = 1010 1001: low, idle, low, idle, low, two idle, low; a byte's
    # length idle between the copies
    once = [3125, 3125, 3125, 3125, 3125, 6250, 3125]
    assert dl80_durations(0xA9) == once + [8 * 3125] + once
    with pytest.raises(ValueError):
        dl80_durations(0x29)


@pytest.mark.parametrize("code", [0xA9, 0x95, 0xF3, 0xCB, 0xC3, 0xC5, 0xCE, 0x80, 0xFF])
def test_a_dl80_byte_comes_back_once_from_its_two_copies(code):
    clock = iter(x / 100 for x in range(1000))
    decoder = Dl80Decoder(now=lambda: next(clock))
    got = []
    for low, us in timings(dl80_durations(code)):
        got += decoder.feed(low, us)
    got += decoder.finish()
    assert got == [code]


def test_the_same_byte_later_is_heard_again():
    times = iter([0.0, 0.05, 1.0])
    decoder = Dl80Decoder(now=lambda: next(times))
    got = []
    for _ in range(3):
        for low, us in timings([3125]):
            got += decoder.feed(low, us)
        got += decoder.finish()
    assert got == [0x80, 0x80]


# ---- DL'86 -----------------------------------------------------------------
def test_a_beo4_key_is_seventeen_bits_to_the_music_system():
    assert dl86_key(0x92) == "0" + "00000001" + "10010010"
    assert dl86_key(0x0C) == "00000000100001100"


def test_a_dl86_frame_is_a_start_the_bits_by_their_gaps_and_an_end():
    d = dl86_durations("0110")
    assert d[:6] == [1560, 1565, 1560, 1565, 1560, 14065]
    # 0 after the 1 taken to go first, then 1, then 1 again, then 0
    assert d[6:14] == [1560, 1565, 1560, 7815, 1560, 4690, 1560, 1565]
    assert d[14:] == [1560, 10940, 1560]


def test_a_first_1_is_sent_as_the_bit_before_again():
    assert dl86_durations("10")[6:10] == [1560, 4690, 1560, 1565]


def test_a_step_that_cannot_follow_the_bit_before_drops_the_frame():
    # a 1 after a 1 is sent as the same again, never by the gap of a 1
    d = dl86_durations("1")
    d[7] = GAP86["1"]
    decoder = Dl86Decoder()
    got = []
    for low, us in timings(d):
        got += decoder.feed(low, us)
    assert got == []


def test_a_systems_status_is_read_for_its_source():
    bits = STATUS86 + "00001" + "10010" + "0001" + "0010" + "00000011" + "00000100"
    assert dl86_status(bits) == {"from": 1, "source": "CD", "sub": 1, "mod": 2, "data": (3, 4)}
    assert "status: CD" in describe(DL86, bits)
    assert dl86_status(dl86_key(0x92)) is None


@pytest.mark.parametrize("bits", [dl86_key(0x92), dl86_key(0x0C), "0", "1", "1111000",
                                  "0" * 40, "1010110011100001111"])
def test_a_dl86_frame_comes_back_from_its_timings(bits):
    decoder = Dl86Decoder()
    got = []
    for low, us in timings(dl86_durations(bits)):
        got += decoder.feed(low, us)
    assert got == [bits]


def test_a_dl86_frame_cut_off_is_dropped():
    decoder = Dl86Decoder()
    got = []
    for low, us in timings(dl86_durations("0110")[:10]):
        got += decoder.feed(low, us)
    got += decoder.finish()
    for low, us in timings(dl86_durations("01")):
        got += decoder.feed(low, us)
    assert got == ["01"]


def test_what_the_page_sends_is_read():
    assert parse_frame(DL80, "A9") == 0xA9
    assert parse_frame(DL80, "0xcb") == 0xCB
    assert parse_frame(DL86, "92") == dl86_key(0x92)
    assert parse_frame(DL86, "0 1101") == "01101"
    for kind, text in ((DL80, "29"), (DL80, "zz"), (DL86, "1g")):
        with pytest.raises(ValueError):
            parse_frame(kind, text)


# ---- the wire ----------------------------------------------------------------
class Port:
    name = "test"

    def __init__(self):
        self.sent = []

    def start(self, on_timing=None, on_frame=None):
        self.on_timing, self.on_frame = on_timing, on_frame

    def send(self, kind, value):
        self.sent.append((kind, value))


def test_the_wire_decodes_timings_tells_its_listeners_and_keeps_both_ways():
    port = Port()
    wire = Datalink(port, DL80).start()
    heard = []
    wire.listeners.append(lambda kind, value: heard.append((kind, value)))
    for low, us in timings(dl80_durations(0xC3)):
        port.on_timing(low, us)
    port.on_timing(None, 0)
    wire.send80(0xA9)
    assert heard == [(DL80, 0xC3)]
    assert port.sent == [(DL80, 0xA9)]
    assert [(s["way"], s["value"]) for s in wire.state()["seen"]] == [("in", "c3"), ("out", "a9")]


def test_the_receiver_and_the_sender_are_told_apart_by_what_they_can_do():
    can = {"/dev/lirc0": datalink.LIRC_CAN_SEND_PULSE, "/dev/lirc1": datalink.LIRC_CAN_REC_MODE2}
    assert find_lirc(list(can), features=can.get) == ("/dev/lirc1", "/dev/lirc0")


def test_the_v2_controller_carries_datalink_on_its_own_channels():
    t = mdt2.Mdt2Transport("/dev/null")
    written = []
    t._write = written.append
    t.send_dl80(0xA9)
    t.send_dl86("10010010" + "1")
    assert written[0] == mdt2.frame(mdt2.CHAN_DL80, b"\xa9")
    assert written[1] == mdt2.frame(mdt2.CHAN_DL86, bytes([9, 0x92, 0x80]))
    heard = []
    t.on_datalink = lambda kind, value: heard.append((kind, value))
    t._on_frame(mdt2.CHAN_DL80, b"\xc3")
    t._on_frame(mdt2.CHAN_DL86, bytes([17, 0x00, 0xC9, 0x00]))
    assert heard == [(DL80, 0xC3), (DL86, dl86_key(0x92))]


# ---- a record player as Line-In ------------------------------------------------
@pytest.fixture
def record_player(monkeypatch):
    own = {LINEIN: OwnSource(LINEIN, "Beogram", DIN)}
    profile = ProductProfile()
    profile.plain_sources = own_sources.plain_sources(own)
    monkeypatch.setattr(facade, "PROFILE", profile)
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="stopped"))
    monkeypatch.setattr(facade, "_power", {"value": "standby"})
    monkeypatch.setattr(facade, "_plain_playing", {})
    monkeypatch.setattr(facade, "_beolink_in", None)
    monkeypatch.setattr(facade.notifier, "send", lambda *a: None)
    monkeypatch.setattr(facade, "own_bus_source", facade.own_bus_source)
    monkeypatch.setattr(facade, "own_unrouted", facade.own_unrouted)
    port = Port()
    wire = Datalink(port, DL80).start()
    own_set = OwnSources(Machine(), own, playback_device="hw:0,0", aux_device=AUX_OUT,
                         playback=Playback, datalink=wire)
    own_set.capture = Capture()
    yield own_set, port
    own_set._stop.set()


def test_choosing_line_in_starts_the_record_and_the_arrows_move_between_tracks(record_player):
    product, port = record_player
    product.select_source(LINEIN)
    assert port.sent == [(DL80, 0xA9)]
    product.press("skip")
    product.press("prev")
    assert port.sent[1:] == [(DL80, 0x95), (DL80, 0xF3)]
    product.press("pause")
    assert port.sent[-1] == (DL80, 0xCB) and facade._active["state"] == "paused"
    product.press("play")
    assert port.sent[-1] == (DL80, 0xA9)
    # another source stops the record
    product.select_source("CD")
    assert port.sent[-1] == (DL80, 0xCB) and product.active is None


def test_the_record_player_started_by_hand_starts_line_in_and_stopped_pauses_it(record_player):
    product, port = record_player
    port.on_frame(DL80, 0xC3)
    assert product.active == LINEIN and facade._active["source"] == LINEIN
    assert facade._power["value"] == "on"
    assert port.sent == []          # it plays already: it is not told to
    port.on_frame(DL80, 0xC5)
    assert product.paused and facade._active["state"] == "paused"
    assert port.sent == []
    port.on_frame(DL80, 0xC3)
    assert not product.paused and port.sent == []


def test_a_beogram_says_fc_when_it_starts_and_f1_on_its_standby_key(record_player):
    product, port = record_player
    port.on_frame(DL80, 0xFC)
    assert product.active == LINEIN and port.sent == []
    port.on_frame(DL80, 0xF1)
    assert product.paused and facade._active["state"] == "paused"
    port.on_frame(DL80, 0xFC)
    assert not product.paused and port.sent == []


def test_a_beogram_answering_play_with_fc_changes_nothing(record_player):
    product, port = record_player
    product.start(LINEIN)
    assert port.sent == [(DL80, 0xA9)]
    port.on_frame(DL80, 0xFC)
    assert product.active == LINEIN and not product.paused and port.sent == [(DL80, 0xA9)]


# ---- the switches in front of a converter -------------------------------------
CONTENTS = """numid=5,iface=MIXER,name='ADC Left Capture Source'
  ; type=ENUMERATED,access=rw------,values=1,items=3
  ; Item #0 'No Select'
  ; Item #1 'VINL1[SE]'
  ; Item #2 'VINL4[SE]'
  : values=1
numid=6,iface=MIXER,name='ADC Right Capture Source'
  ; type=ENUMERATED,access=rw------,values=1,items=3
  ; Item #0 'No Select'
  ; Item #1 'VINR1[SE]'
  ; Item #2 'VINR4[SE]'
  : values=1
numid=7,iface=MIXER,name='Digital Playback Volume'
  ; type=INTEGER,access=rw---R--,values=2,min=0,max=255,step=0
  : values=207,207
"""


def test_a_cards_input_switches_are_read_with_their_values():
    found = switches.card_switches("Din", run=lambda cmd: CONTENTS)
    assert found == [{"name": "ADC Left Capture Source", "items": ["No Select", "VINL1[SE]", "VINL4[SE]"],
                      "value": "VINL1[SE]"},
                     {"name": "ADC Right Capture Source", "items": ["No Select", "VINR1[SE]", "VINR4[SE]"],
                      "value": "VINR1[SE]"}]


def test_the_datalink_socket_is_set_by_the_drivers_switches_or_else_by_registers():
    found = switches.card_switches("Din", run=lambda cmd: CONTENTS)
    assert switches.datalink_input(DIN, "beogram", found) == (
        DIN + "|ADC Left Capture Source=VINL4[SE]|ADC Right Capture Source=VINR4[SE]")
    assert switches.datalink_input(DIN, "system", []) == (
        DIN + "|i2c:1:0x4a:0x06=0x48|i2c:1:0x4a:0x07=0x48")


def test_an_inputs_switches_are_set_while_it_runs_and_put_back_after():
    ran = []

    def run(cmd):
        ran.append(cmd)
        if cmd[3:4] == ["sget"]:
            return "Simple mixer control 'ADC Left Capture Source',0\n  Item0: 'VINL1[SE]'\n"
        if cmd[0] == "i2cget":
            return "0x41\n"
        return ""
    s = switches.Switches(DIN + "|ADC Left Capture Source=VINL4[SE]|i2c:1:0x4a:0x07=0x48", run=run)
    assert s.card_device == DIN and s.card == "Din"
    s.apply()
    assert ["amixer", "-c", "Din", "-q", "sset", "ADC Left Capture Source", "VINL4[SE]"] in ran
    assert ["i2cset", "-f", "-y", "1", "0x4a", "0x07", "0x48", "b"] in ran
    ran.clear()
    s.restore()
    assert ran == [["i2cset", "-f", "-y", "1", "0x4a", "0x07", "0x41", "b"],
                   ["amixer", "-c", "Din", "-q", "sset", "ADC Left Capture Source", "VINL1[SE]"]]


def test_line_in_on_a_switched_input_is_checked_by_its_card():
    rows = own_sources.check({LINEIN: {"on": True, "input": DIN + "|ADC Left Capture Source=VINL4[SE]"}},
                             inputs=[DIN], aux_outputs=[], center=True)
    assert rows[LINEIN]["input"] == DIN + "|ADC Left Capture Source=VINL4[SE]"


def test_an_input_with_switches_opens_as_a_switched_capture():
    from beo.networklink.fps import FORMAT_44100
    from beo_adapter import streaming
    got = streaming.open_input(DIN + "|ADC Left Capture Source=VINL4[SE]", FORMAT_44100)
    assert isinstance(got, switches.SwitchedInput) and got.capture.device == DIN
    assert isinstance(streaming.open_input(DIN, FORMAT_44100), streaming.AlsaCapture)


# ---- the page --------------------------------------------------------------------
def test_the_page_sends_on_datalink_and_sees_both_ways(monkeypatch):
    from beo_adapter import admin
    from test_web import get, stream, Request
    monkeypatch.setattr(admin, "read_env", lambda path=None: {})
    s, _ = stream()

    def post(body):
        r = Request("/web/datalink")
        r.command, r.body = "POST", json.dumps(body).encode()
        s.serve(r, "/web/datalink")
        return r.status, json.loads(r.wfile.getvalue() or b"{}")

    assert json.loads(get(s, "/web/datalink").wfile.getvalue()) == {"interface": None}
    assert post({"kind": "dl80", "value": "a9"})[0] == 409
    port = Port()
    s.datalink = Datalink(port, DL80).start()
    assert post({"kind": "dl80", "value": "a9"})[0] == 200
    assert post({"kind": "dl80", "value": "29"})[0] == 400
    code, body = post({"kind": "dl86", "value": "0c"})
    assert port.sent == [(DL80, 0xA9), (DL86, dl86_key(0x0C))]
    assert [x["way"] for x in body["seen"]] == ["out", "out"]


def test_what_is_on_the_socket_is_a_setting():
    from beo_adapter import admin
    s = {x["key"]: x for x in admin.settings({}, cards=[], types={}, inputs=[])}
    assert s["BEO_DATALINK"]["value"] == "off"
    assert s["BEO_DATALINK"]["choices"] == ["off", "beogram", "system"]
    assert admin.changes_for({"BEO_DATALINK": "beogram"}, {}) == {"BEO_DATALINK": "beogram"}


# ---- a music system on DL'86 ---------------------------------------------------
@pytest.fixture
def music_system(monkeypatch):
    from beo_adapter.machines import MACHINES, profile_for
    machine = MACHINES["beosystem"]
    monkeypatch.setattr(facade, "PROFILE", profile_for(machine))
    monkeypatch.setattr(facade, "_active", dict(facade._active, source=None, state="stopped"))
    monkeypatch.setattr(facade, "_power", {"value": "standby"})
    monkeypatch.setattr(facade.notifier, "send", lambda *a: None)
    port = Port()
    system = machine.bridge("", datalink=Datalink(port, DL86).start())
    system.key_gap_s = 0
    system.start()
    return system, port


def test_a_music_system_on_datalink_offers_its_own_sources_and_no_network_ones():
    from beo_adapter.machines import MACHINES
    machine = MACHINES["beosystem"]
    assert machine.wire == "dl86" and machine.slots == ("CD", "RADIO")
    assert [s.key for s in machine.offered] == ["CD", "RADIO", "A_MEM", "AUX_A"]
    with pytest.raises(ValueError):
        machine.beside((MACHINES["beovision"],))


def test_the_music_system_is_told_beo4_keys_as_frames(music_system):
    system, port = music_system
    system.select_source("CD")
    assert port.sent == [(DL86, dl86_key(0x92))]
    assert facade._active["source"] == "CD" and facade._power["value"] == "on"
    for key in ("skip", "prev", "3"):
        system.press(key)
    assert [int(v[9:], 2) for _, v in port.sent[1:]] == [0x1E, 0x1F, 0x03]
    system.press("standby")         # to all
    assert port.sent[-1] == (DL86, dl86_key(0x0C, 0x0F))
    system.select_source()          # the first source
    assert port.sent[-1] == (DL86, dl86_key(0x92))


def test_the_music_systems_volume_is_walked_to_by_steps(music_system):
    system, port = music_system
    system.volume(30)               # where it stands is not known yet
    assert port.sent == []
    system.volume(36)
    system.volume(32)
    assert [int(v[9:], 2) for _, v in port.sent] == [0x60] * 3 + [0x64] * 2


def test_an_own_source_goes_into_the_music_system_on_a_key(music_system):
    system, port = music_system
    system.bus_source_on("A.AUX")   # it wakes muted
    assert port.sent == [(DL86, dl86_key(0x83)), (DL86, dl86_key(0x1C))]
    with pytest.raises(ValueError):
        system.bus_source_on("N.MUSIC")
    assert system.network_source_started("x", offered="N.MUSIC") is False


def test_a_source_chosen_on_the_music_system_is_followed(music_system):
    system, port = music_system
    status = STATUS86 + "00001" + "{:05b}" + "0000" + "0000" + "0" * 16
    port.on_frame(DL86, status.format(0b00001))
    assert facade._active["source"] == "RADIO"
    port.on_frame(DL86, status.format(0b10101))     # its A.AUX: the product's own
    assert facade._active["source"] == "RADIO"
    assert port.sent == []
