from beo_adapter import remote as rm
from beo_adapter.remote import (BTN_DIGIT_0, BTN_MUSIC, EVENT, EV_KEY, HOLD_S, KEY_MUTE,
                                KEY_PLAYPAUSE, KEY_POWER, KEY_SELECT, KEY_VOLUMEUP, PRESS,
                                RELEASE, REPEAT, Remote, key_events, remote_devices)

DEVICES = """I: Bus=0003 Vendor=046d Product=c52b Version=0111
N: Name="Some Keyboard"
H: Handlers=sysrq kbd event0 leds

I: Bus=0005 Vendor=0000 Product=0000 Version=0000
N: Name="BEORC Consumer Control"
H: Handlers=kbd event3

I: Bus=0005 Vendor=0000 Product=0000 Version=0000
N: Name="BEORC"
H: Handlers=event4
"""


class Facade:
    """As much of the facade as the remote reaches."""

    def __init__(self):
        self._volume = {"level": 30, "muted": False}
        self._active = {"state": "stopped"}
        self._power = {"value": "standby"}
        self._ml = None
        self._beolink_in = None
        self.SERIAL = "00000001"
        self.done = []

    def set_volume(self, level=None, muted=None):
        if level is not None:
            self._volume["level"] = level
        if muted is not None:
            self._volume["muted"] = muted
        self.done.append(("volume", level, muted))

    def go_standby(self):
        self.done.append("standby")

    def playback_command(self, command):
        self.done.append(command)

    def listener_key(self, code):
        self.done.append(("key", code))

    def wake_last(self):
        self.done.append("wake")

    def peers(self):
        return []


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_the_remotes_devices_are_found_by_its_name():
    assert remote_devices(DEVICES) == ["/dev/input/event3", "/dev/input/event4"]
    assert remote_devices("") == []


def test_only_key_events_are_taken_from_what_a_device_gives():
    data = (EVENT.pack(0, 0, EV_KEY, KEY_MUTE, PRESS) + EVENT.pack(0, 0, 4, 4, 786656)
            + EVENT.pack(0, 0, EV_KEY, KEY_MUTE, RELEASE))
    assert key_events(data) == [(KEY_MUTE, PRESS), (KEY_MUTE, RELEASE)]


def test_the_volume_buttons_step_the_level_and_go_on_while_held():
    f = Facade()
    r = Remote(f)
    r.key(KEY_VOLUMEUP, PRESS)
    r.key(KEY_VOLUMEUP, REPEAT)
    r.key(KEY_VOLUMEUP, RELEASE)
    assert f._volume["level"] == 30 + 2 * rm.VOLUME_STEP


def test_mute_turns_the_sound_off_and_on_again():
    f = Facade()
    r = Remote(f)
    r.key(KEY_MUTE, PRESS)
    assert f._volume["muted"] is True
    r.key(KEY_MUTE, REPEAT)              # held, it is still one press
    r.key(KEY_MUTE, PRESS)
    assert f._volume["muted"] is False


def test_play_pauses_what_plays_and_plays_what_does_not():
    f = Facade()
    r = Remote(f)
    r.key(KEY_PLAYPAUSE, PRESS)
    f._active["state"] = "started"
    r.key(KEY_PLAYPAUSE, PRESS)
    assert f.done == ["play", "pause"]


def test_the_digits_and_the_centre_button_are_the_machines_own_remotes():
    f = Facade()
    r = Remote(f)
    r.key(KEY_SELECT, PRESS)
    r.key(BTN_DIGIT_0 + 1, PRESS)
    r.key(BTN_DIGIT_0 + 2, PRESS)
    assert f.done == [("key", rm.GO), ("key", 1), ("key", 2)]


def test_p_plus_and_the_up_arrow_go_on_and_p_minus_and_the_down_arrow_go_back():
    f = Facade()
    r = Remote(f)
    for code in (402, 103, 403, 108):     # P+, up, P-, down as the kernel numbers them
        r.key(code, PRESS)
    assert f.done == ["skip", "skip", "prev", "prev"]


def test_the_power_button_is_standby():
    f = Facade()
    Remote(f).key(KEY_POWER, PRESS)
    assert f.done == ["standby"]


def test_music_switches_a_product_in_standby_on_and_leaves_one_that_is_on():
    f = Facade()
    f._ml = object()
    clock = Clock()
    r = Remote(f, clock=clock)
    r.key(BTN_MUSIC, PRESS)
    r.key(BTN_MUSIC, RELEASE)
    assert f.done == ["wake"]
    f._power["value"] = "on"
    r.key(BTN_MUSIC, PRESS)
    r.key(BTN_MUSIC, RELEASE)
    assert f.done == ["wake"]


def test_music_held_joins_what_plays_elsewhere():
    joined = []

    class In:
        listening_to = None

        def join(self, jid, on_result=None):
            joined.append(jid)
    f = Facade()
    f._beolink_in = In()
    clock = Clock()
    r = Remote(f, clock=clock, playing_elsewhere=lambda: "1200.1200322.00000002@products.bang-olufsen.com")
    r.key(BTN_MUSIC, PRESS)
    clock.now += HOLD_S + 0.1
    r.key(BTN_MUSIC, RELEASE)
    assert joined == ["1200.1200322.00000002@products.bang-olufsen.com"] and f.done == []


def test_a_held_music_with_nothing_playing_elsewhere_does_nothing():
    class In:
        listening_to = None

        def join(self, jid, on_result=None):
            raise AssertionError("nothing to join")
    f = Facade()
    f._beolink_in = In()
    clock = Clock()
    r = Remote(f, clock=clock, playing_elsewhere=lambda: None)
    r.key(BTN_MUSIC, PRESS)
    clock.now += HOLD_S
    r.key(BTN_MUSIC, RELEASE)
    assert f.done == []


def test_a_button_with_nothing_to_do_is_left():
    f = Facade()
    Remote(f).key(158, PRESS)             # Back
    assert f.done == []


def test_what_plays_elsewhere_is_the_source_a_product_names(monkeypatch):
    f = Facade()
    f.peers = lambda: [
        {"jid": "2730.1200322.00000003@products.bang-olufsen.com", "ipAddress": "192.0.2.3"},
        {"jid": "2730.1200322.00000004@products.bang-olufsen.com", "ipAddress": "192.0.2.4"},
        {"jid": "2730.1200322.00000005@products.bang-olufsen.com", "ipAddress": "192.0.2.5"},
    ]
    answers = {
        "192.0.2.3": b'{"primaryExperience": {}}',
        # One that plays our own source is not something to join.
        "192.0.2.4": b'{"primaryExperience": {"source": {"id": "CD:x", "product": '
                     b'{"jid": "4545.1454530.00000001@products.bang-olufsen.com"}}}}',
        "192.0.2.5": b'{"primaryExperience": {"source": {"id": "radio:y", "product": '
                     b'{"jid": "2730.1200322.00000005@products.bang-olufsen.com"}}}}',
    }

    class Answer:
        def __init__(self, body):
            self.body = body

        def read(self, *a):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(url, timeout=None):
        return Answer(answers[url.split("//")[1].split(":")[0]])
    monkeypatch.setattr(rm.urllib.request, "urlopen", urlopen)
    assert rm.find_playing(f) == "2730.1200322.00000005@products.bang-olufsen.com"
