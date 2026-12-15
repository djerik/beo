"""The product's side of a Beoremote One: the handles the remote reads by,
what they hold, and pairing through bluetoothctl."""
import subprocess

from beo_adapter import remote_service as rs


def test_the_service_fills_its_handles_to_the_last_without_a_gap():
    handle = rs.SERVICE_HANDLE + 1
    for declaration, number, flags in rs.LAYOUT:
        assert declaration == handle, "a gap before %#06x" % declaration
        handle = declaration + 2
        if "notify" in flags or "indicate" in flags:
            handle += 1                     # the configuration descriptor
    assert handle == 0x10000
    assert len({n for _, n, _ in rs.LAYOUT}) == len(rs.LAYOUT)


def test_the_remote_reads_what_the_product_has():
    sources = [{"id": "cd", "name": "CD", "active": False},
               {"id": "radio", "name": "Radio", "active": False}]
    chosen = []
    values = rs.ProductValues(lambda: sources, chosen.append, lambda: ["One", "Two"])
    assert values.read(rs.VERSION) == b"2.0"
    assert values.read(rs.FEATURES) == rs.SPEAKER_FEATURES and len(rs.SPEAKER_FEATURES) == 16
    assert values.read(rs.MUSIC_SOURCES) == b"CD,7\nRadio,7"
    assert values.read(rs.SOURCE_CONTENT) == b"One\nTwo"
    assert values.read(rs.TV_SOURCES) == b"" and values.read(rs.SCENES) == b""
    assert values.read(rs.ACTIVE_SOURCE) == b"\xff"
    values.write(rs.ACTIVE_SOURCE, b"\x15")
    assert chosen == ["radio"]
    sources[1]["active"] = True
    assert values.read(rs.ACTIVE_SOURCE) == b"\x15"
    values.write(rs.ACTIVE_SOURCE, b"\x16")
    values.write(rs.ACTIVE_SOURCE, b"\xff")
    assert chosen == ["radio"]


def test_a_name_cannot_break_the_list():
    assert rs.music_sources(["A, B", "C\nD"]) == b"A  B,7\nC D,7"


DEVICES = ("Device 11:22:33:44:55:66 BEORC\n"
           "Device AA:BB:CC:DD:EE:FF Phone\n")
INFO = ("Device 11:22:33:44:55:66 (public)\n\tName: BEORC\n\tPaired: yes\n"
        "\tConnected: yes\n\tBattery Percentage: 0x50 (80)\n")


def test_paired_remotes_are_listed_as_the_app_knows_them():
    assert rs.parse_paired(DEVICES) == ["11:22:33:44:55:66"]
    assert rs.parse_info("11:22:33:44:55:66", INFO) == {
        "address": "11:22:33:44:55:66", "name": "Beoremote One",
        "connected": True, "batteryLevel": 80}


def test_a_remote_open_for_pairing_is_seen_new_or_by_its_signal():
    assert rs.seen_advertising("[NEW] Device 11:22:33:44:55:66 BEORC") == "11:22:33:44:55:66"
    line = "[CHG] Device 11:22:33:44:55:66 RSSI: -60"
    assert rs.seen_advertising(line) is None
    assert rs.seen_advertising(line, {"11:22:33:44:55:66"}) == "11:22:33:44:55:66"
    assert rs.seen_advertising("[NEW] Device AA:BB:CC:DD:EE:FF Phone") is None
    coloured = "[\x01\x1b[0;92m\x02NEW\x01\x1b[0m\x02] Device 11:22:33:44:55:66 BEORC"
    assert rs.seen_advertising(coloured) == "11:22:33:44:55:66"
    signal = "[\x01\x1b[0;93m\x02CHG\x01\x1b[0m\x02] Device 11:22:33:44:55:66 RSSI: -53"
    assert rs.seen_advertising(signal, {"11:22:33:44:55:66"}) == "11:22:33:44:55:66"


class Done:
    def __init__(self, out):
        self.stdout = out


class Scan:
    def __init__(self, lines):
        self.stdout = iter(lines)

    def terminate(self):
        pass


SEEN = "[NEW] Device 11:22:33:44:55:66 BEORC\n"
REFUSED = "Failed to pair: org.bluez.Error.ConnectionAttemptFailed\n"


class Bluez:
    """bluetoothctl's streams: a scan that sees the remote, and attempts to
    pair that give the answers in ``answers`` in turn."""

    def __init__(self, answers=("Pairing successful\n",)):
        self.answers = list(answers)
        self.scans, self.pairs = [], []

    def __call__(self, args, **kw):
        if "pair" in args:
            self.pairs.append(args[-1])
            return Answer(self.answers.pop(0))
        self.scans.append(args)
        return Scan([SEEN])


class Answer(Scan):
    """An attempt that ends with one line and then would wait out its timeout."""

    def __init__(self, line):
        self.terminated = False

        def lines():
            yield "Attempting to pair with 11:22:33:44:55:66\n"
            yield line
            raise AssertionError("read past the answer")
        self.stdout = lines()

    def terminate(self):
        self.terminated = True


def test_a_remote_seen_is_paired_trusted_and_connected(monkeypatch):
    calls = []

    def run(args, **kw):
        calls.append(args)
        if args[1] == "info":
            return Done("\tPaired: yes\n")
        return Done("")

    monkeypatch.setattr(rs.time, "sleep", lambda s: None)
    bluez = Bluez()
    p = rs.Pairing(run=run, popen=bluez)
    p._pair()
    assert p.state == "paired" and p.address == "11:22:33:44:55:66"
    assert bluez.pairs == ["11:22:33:44:55:66"]
    assert [c[-2] for c in calls if c[-2] in ("trust", "connect")] == ["trust", "connect"]
    assert not any("restart" in c for c in calls)


def test_a_paired_remote_seen_while_looking_is_left_alone(monkeypatch):
    calls = []

    def run(args, **kw):
        calls.append(args)
        return Done(DEVICES if args[1] in ("devices", "paired-devices") else "")

    monkeypatch.setattr(rs.time, "sleep", lambda s: None)
    bluez = Bluez()
    p = rs.Pairing(run=run, popen=bluez)
    p._pair()
    assert not any("remove" in c for c in calls)
    assert bluez.pairs == [] and p.state == "failed"


def test_a_remote_that_refuses_is_tried_again_at_once(monkeypatch):
    monkeypatch.setattr(rs.time, "sleep", lambda s: None)
    infos = iter(["\tPaired: no\n", "\tPaired: no\n", "\tPaired: yes\n"])

    def run(args, **kw):
        if args[1] == "info":
            return Done(next(infos))
        return Done("")

    bluez = Bluez([REFUSED, REFUSED, "Pairing successful\n"])
    p = rs.Pairing(run=run, popen=bluez)
    p._pair()
    assert p.state == "paired" and len(bluez.pairs) == 3


def test_an_attempt_ends_with_its_answer_not_its_timeout():
    answer = Answer(REFUSED)
    p = rs.Pairing(run=lambda *a, **k: Done(""), popen=lambda *a, **k: answer)
    assert "ConnectionAttemptFailed" in p._ask_to_pair("11:22:33:44:55:66")
    assert answer.terminated


def test_no_remote_seen_fails_the_pairing():
    p = rs.Pairing(run=lambda *a, **k: Done(""), popen=lambda *a, **k: Scan([]))
    p._pair()
    assert p.state == "failed"


def test_a_remote_is_forgotten_only_when_paired():
    calls = []

    def run(args, **kw):
        calls.append(args)
        return Done(DEVICES if args[1] == "paired-devices" else "")

    p = rs.Pairing(run=run, popen=subprocess.Popen)
    assert p.forget("11:22:33:44:55:66") is True
    assert ["bluetoothctl", "remove", "11:22:33:44:55:66"] in calls
    assert p.forget("AA:BB:CC:DD:EE:FF") is False


class Request:
    def __init__(self, command, path):
        self.command, self.path = command, path
        self.sent = None

    def _send(self, obj, code=200):
        self.sent = (code, obj)


class FakePairing:
    def __init__(self):
        self.forgotten, self.started = [], []
        self.state = "idle"

    def remotes(self):
        return [{"address": "11:22:33:44:55:66", "name": "Beoremote One",
                 "connected": True, "batteryLevel": 80}]

    def forget(self, address):
        self.forgotten.append(address)
        return address == "11:22:33:44:55:66"

    def start(self, done=None):
        self.started.append(done)
        return True


def test_the_app_lists_pairs_and_forgets_remotes():
    changed = []
    pairing = FakePairing()
    api = rs.AppApi(pairing, changed=lambda: changed.append(True))

    r = Request("GET", "/api/v1/setup/remotes")
    api.remotes(r, "/api/v1/setup/remotes")
    code, body = r.sent
    item = body["items"][0]
    assert code == 200 and item["address"] == "11:22:33:44:55:66"
    assert item["name"] == "BEORC" and item["connected"] is True and item["batteryLevel"] == 80
    assert set(item) >= {"appVersion", "dbVersion", "serialNumber", "lastSeen", "updated"}

    r = Request("PUT", "/api/v1/setup/bluetooth/visibility?on=true")
    api.visibility(r, "/api/v1/setup/bluetooth/visibility")
    assert r.sent[0] == 200 and len(pairing.started) == 1
    pairing.started[0]("paired")
    assert changed == [True]

    r = Request("DELETE", "/api/v1/setup/remotes?deviceAddress=11%3A22%3A33%3A44%3A55%3A66")
    api.remotes(r, "/api/v1/setup/remotes")
    assert r.sent[0] == 200 and pairing.forgotten == ["11:22:33:44:55:66"] and len(changed) == 2
    r = Request("DELETE", "/api/v1/setup/remotes?deviceAddress=AA")
    api.remotes(r, "/api/v1/setup/remotes")
    assert r.sent[0] == 404


def test_hiding_the_product_starts_no_pairing():
    pairing = FakePairing()
    api = rs.AppApi(pairing, changed=lambda: None)
    r = Request("PUT", "/api/v1/setup/bluetooth/visibility?on=false")
    api.visibility(r, "/api/v1/setup/bluetooth/visibility")
    assert r.sent[0] == 200 and pairing.started == []
