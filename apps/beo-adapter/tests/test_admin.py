"""The settings the page changes, the restart that follows, and the update."""
import pytest

from beo_adapter import admin

ENV = """# The product
BEO_SERIAL=99000100
BEO_NAME="Living Room"
BEO_PRODUCT=beolab-28
BEO_BEOLINK=on
BEO_LISTEN=203.0.113.5,203.0.113.6
BEO_LOG_LEVEL=INFO
BEO_ACOUSTID_KEY=abc123
"""

CARDS = ["plughw:CARD=Headphones,DEV=0", "plughw:CARD=b1,DEV=0"]


def env_file(tmp_path, text=ENV):
    p = tmp_path / "product.env"
    p.write_text(text, encoding="utf-8")
    return p


def test_the_file_is_read_as_the_shell_reads_it(tmp_path):
    env = admin.read_env(str(env_file(tmp_path)))
    assert env["BEO_NAME"] == "Living Room" and env["BEO_SERIAL"] == "99000100"
    assert admin.read_env(str(tmp_path / "none")) == {}


def test_a_change_leaves_every_other_line_and_keeps_the_old_file(tmp_path):
    p = env_file(tmp_path)
    admin.write_env({"BEO_NAME": "Kitchen & Bath", "BEO_ENROL": "on"}, str(p))
    text = p.read_text(encoding="utf-8")
    assert text.startswith("# The product\nBEO_SERIAL=99000100\nBEO_NAME=\"Kitchen & Bath\"\n")
    assert text.endswith("BEO_ACOUSTID_KEY=abc123\nBEO_ENROL=on\n")
    assert admin.read_env(str(p))["BEO_NAME"] == "Kitchen & Bath"
    assert (tmp_path / "product.env.prev").read_text(encoding="utf-8") == ENV


def test_a_key_written_twice_is_written_once(tmp_path):
    p = env_file(tmp_path, "BEO_NAME=a\nBEO_NAME=b\n")
    admin.write_env({"BEO_NAME": "c"}, str(p))
    assert p.read_text(encoding="utf-8") == "BEO_NAME=c\n"


def test_the_settings_say_what_the_file_says(tmp_path):
    env = admin.read_env(str(env_file(tmp_path)))
    shown = {s["key"]: s for s in admin.settings(env, cards=CARDS, types={"beolab-8": "Beolab 8", "beolab-28": "Beolab 28"})}
    assert shown["BEO_NAME"]["value"] == "Living Room"
    assert shown["BEO_PRODUCT"]["value"] == "beolab-28"
    assert shown["BEO_PRODUCT"]["labels"]["beolab-28"] == "Beolab 28"
    assert shown["BEO_LISTEN"]["value"] is True, "addresses mean on"
    assert shown["BEO_ENROL"]["value"] is True, "left empty, it follows listening"
    assert "BEO_FAITHFUL" not in shown
    assert shown["BEO_SPEAKER_DEVICE"] == {"key": "BEO_SPEAKER_DEVICE", "kind": "choice",
                                           "value": "", "choices": [""] + CARDS}
    assert "BEO_ACOUSTID_KEY" not in shown and "BEO_SERIAL" not in shown


def test_the_icon_is_left_to_the_machine_and_says_which_that_is(tmp_path):
    env = admin.read_env(str(env_file(tmp_path)))
    icon = {s["key"]: s for s in admin.settings(env, cards=CARDS, types={})}["BEO_ML_ICON"]
    assert icon["value"] == "" and icon["choices"][:2] == ["", "none"]
    assert icon["labels"][""] == "BeoSound 9000", "no BEO_MACHINE means a 9000"
    icon = admin.icon_setting({"BEO_MACHINE": "bc2", "BEO_ML_ICON": "bs5"})
    assert icon["value"] == "bs5" and icon["labels"][""] == "BeoCenter 2"
    assert admin.icon_setting({"BEO_BACKEND": "none"})["labels"][""] == ""


def test_an_icon_is_written_and_an_unknown_one_refused(tmp_path, monkeypatch):
    env = admin.read_env(str(env_file(tmp_path)))
    monkeypatch.setattr(admin, "sound_cards", lambda: CARDS)
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-28": "Beolab 28"})
    assert admin.changes_for({"BEO_ML_ICON": "bc2"}, env) == {"BEO_ML_ICON": "bc2"}
    assert admin.changes_for({"BEO_ML_ICON": ""}, env) == {}
    with pytest.raises(ValueError):
        admin.changes_for({"BEO_ML_ICON": "bs7000"}, env)


def test_only_what_changed_is_written_and_a_listen_list_survives_on(tmp_path, monkeypatch):
    env = admin.read_env(str(env_file(tmp_path)))
    monkeypatch.setattr(admin, "sound_cards", lambda: CARDS)
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-8": "Beolab 8", "beolab-28": "Beolab 28"})
    assert admin.changes_for({"BEO_NAME": "Living Room", "BEO_LISTEN": True}, env) == {}
    assert admin.changes_for({"BEO_LISTEN": False, "BEO_ENROL": False,
                              "BEO_SPEAKER_DEVICE": CARDS[0], "BEO_NAME": " Den "}, env) == {
        "BEO_LISTEN": "off", "BEO_ENROL": "off", "BEO_SPEAKER_DEVICE": CARDS[0], "BEO_NAME": "Den"}


@pytest.mark.parametrize("wanted", [
    {"BEO_SERIAL": "1"}, {"BEO_BEOLINK": "on"}, {"BEO_PRODUCT": "beolab-99"},
    {"BEO_NAME": ""}, {"BEO_NAME": "a\nBEO_SERIAL=1"}, {"BEO_NAME": "x" * 41},
    {"BEO_SPEAKER_DEVICE": "hw:9,9"}, {"BEO_LOG_LEVEL": "TRACE"}])
def test_a_value_the_setting_cannot_take_is_refused(tmp_path, monkeypatch, wanted):
    env = admin.read_env(str(env_file(tmp_path)))
    monkeypatch.setattr(admin, "sound_cards", lambda: CARDS)
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-8": "Beolab 8", "beolab-28": "Beolab 28"})
    with pytest.raises(ValueError):
        admin.changes_for(wanted, env)


def test_the_restart_waits_for_quiet_unless_forced(monkeypatch):
    monkeypatch.setattr(admin, "QUIET_POLL_S", 0.01)
    quiet = {"now": False}
    ran = []
    r = admin.Restarter(lambda: quiet["now"], run=ran.append)
    r._restart = lambda: ran.append("restart")
    assert r.request() == "waiting" and r.pending and ran == []
    assert r.request(force=True) == "now" and ran == ["restart"]
    r.cancel()
    assert not r.pending
    quiet["now"] = True
    assert r.request() == "now" and ran == ["restart", "restart"]


def test_the_waiting_restart_happens_once_it_is_quiet(monkeypatch):
    import threading
    monkeypatch.setattr(admin, "QUIET_POLL_S", 0.01)
    done = threading.Event()
    quiet = {"now": False}
    r = admin.Restarter(lambda: quiet["now"])
    r._restart = done.set
    assert r.request() == "waiting"
    quiet["now"] = True
    assert done.wait(5) and not r.pending


def test_the_support_file_leaves_out_keys_and_passwords(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "ENV_FILE", str(env_file(tmp_path)))
    shown = admin.shown_settings(admin.read_env(admin.ENV_FILE))
    assert shown["BEO_ACOUSTID_KEY"] == "(set)" and shown["BEO_NAME"] == "Living Room"
    monkeypatch.setattr(admin, "journal", lambda lines=0, since=None: "a log line\n")
    text = admin.support_file({"version": "v0.2.0"})
    assert "abc123" not in text and '"version": "v0.2.0"' in text and text.endswith("a log line\n")


def test_the_support_file_covers_a_day_without_what_is_asked_every_few_seconds(monkeypatch):
    asked = []
    day = ("x I beo.mozart.facade GET  /Ping                <- 192.0.2.5\n"
           "x I beo.mozart.facade      -> notification stream opened\n"
           "x I beo.mozart.facade GET  /web/peer/a             <- 192.0.2.5\n"
           "x I beo.mozart.facade POST /api/v1/state/standby  <- 192.0.2.5\n"
           "x W beo-adapter.own Internet radio plays\n")
    monkeypatch.setattr(admin, "journal", lambda lines=0, since=None: asked.append(since) or day)
    assert admin.support_log() == ("x I beo.mozart.facade POST /api/v1/state/standby  <- 192.0.2.5\n"
                                   "x W beo-adapter.own Internet radio plays\n")
    assert asked == [admin.SUPPORT_SINCE]
    cut = admin.support_log(most=1)
    assert cut.startswith("(the first 1 lines") and cut.endswith("Internet radio plays\n")


def test_an_update_runs_outside_the_service_as_the_clones_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(admin, "_owner", lambda path: "beo")
    monkeypatch.setattr(admin, "_updating", lambda: False)
    ran = []
    assert admin.start_update("v0.3.0", True, src="/home/beo/src/beo",
                              run=lambda argv, **kw: ran.append(argv)) is None
    argv = ran[0]
    assert argv[0] == "systemd-run" and "--uid=beo" in argv and "--collect" in argv
    assert argv[-1] == ("bash /home/beo/src/beo/deploy/update.sh v0.3.0 --force > %s 2>&1"
                        % admin.UPDATE_LOG)
    assert admin.start_update("v1; rm -rf /", src="/x", run=lambda *a, **k: None) == "no such version"
    monkeypatch.setattr(admin, "_updating", lambda: True)
    assert admin.start_update("", src="/x", run=lambda *a, **k: None) == "an update is running"


def test_enrolling_follows_listening_unless_it_says_otherwise():
    assert admin.enrol_on("", "on") and admin.enrol_on("", "203.0.113.5")
    assert not admin.enrol_on("", "") and not admin.enrol_on("", "off")
    assert not admin.enrol_on("0", "on"), "a test instance stays out"
    assert admin.enrol_on("1", "off")


def test_what_the_other_products_are_told_is_a_setting(tmp_path, monkeypatch):
    env = admin.read_env(str(env_file(tmp_path)))
    monkeypatch.setattr(admin, "sound_cards", lambda: CARDS)
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-8": "Beolab 8", "beolab-28": "Beolab 28"})
    shown = {s["key"]: s for s in admin.settings(env)}
    assert shown["BEO_NL_IDENTITY"]["value"] == "product"
    assert shown["BEO_REMOTE_KEYS"]["value"] is False
    assert admin.changes_for({"BEO_NL_IDENTITY": "nlml-converter", "BEO_REMOTE_KEYS": True}, env) == {
        "BEO_NL_IDENTITY": "nlml-converter", "BEO_REMOTE_KEYS": "on"}
    with pytest.raises(ValueError):
        admin.changes_for({"BEO_NL_IDENTITY": "beolab-8"}, env)


def test_the_identity_the_configuration_asks_for():
    assert admin.networklink_identity({}) == ("", "", "", True)
    assert admin.networklink_identity({"BEO_NL_IDENTITY": "nlml-converter"}) == (
        "1790", "1179011", "BEOLINK_CONVERTER_NL_ML", True)
    assert admin.networklink_identity({"BEO_NL_IDENTITY": "nlml-converter-fields"}) == (
        "1790", "1179011", "BEOLINK_CONVERTER_NL_ML", False)


def test_sources_and_the_unnamed_disc_are_settings(tmp_path, monkeypatch):
    env = admin.read_env(str(env_file(tmp_path)))
    monkeypatch.setattr(admin, "sound_cards", lambda: CARDS)
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-8": "Beolab 8"})
    shown = {s["key"]: s for s in admin.settings(env)}
    assert shown["BEO_ZONE_SOURCES"]["value"] == "one"
    assert shown["BEO_DISC_LABEL"]["value"] == "artist"
    assert admin.changes_for({"BEO_ZONE_SOURCES": "slots", "BEO_DISC_LABEL": "station"}, env) == {
        "BEO_ZONE_SOURCES": "slots", "BEO_DISC_LABEL": "station"}
    with pytest.raises(ValueError):
        admin.changes_for({"BEO_DISC_LABEL": "title"}, env)
    assert admin.chosen({"BEO_DISC_LABEL": "Album"}, "BEO_DISC_LABEL", admin.DISC_LABELS) == "album"
    assert admin.chosen({"BEO_DISC_LABEL": "x"}, "BEO_DISC_LABEL", admin.DISC_LABELS) == "artist"


def test_a_name_from_the_app_is_kept_as_the_page_would_keep_it(tmp_path, monkeypatch):
    from beo_adapter import main
    path = env_file(tmp_path)
    monkeypatch.setattr(admin, "ENV_FILE", str(path))
    monkeypatch.setattr(admin, "sound_cards", lambda: CARDS)
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-8": "Beolab 8"})
    assert main._save_name("Living room") is True
    assert admin.read_env(str(path))["BEO_NAME"] == "Living room"
    assert main._save_name('Bad "name"') is False
    assert admin.read_env(str(path))["BEO_NAME"] == "Living room"


def _rows(setting):
    return {r["key"]: (r["on"], r["name"]) for r in setting["value"]}


def test_the_machine_chooses_the_sources_and_the_owner_can_change_them(tmp_path, monkeypatch):
    env = admin.read_env(str(env_file(tmp_path)))
    monkeypatch.setattr(admin, "sound_cards", lambda: CARDS)
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-8": "Beolab 8"})
    shown = {s["key"]: s for s in admin.settings(env)}
    assert shown["BEO_MACHINE"]["value"] == "bs9000"
    rows = shown["BEO_SOURCES"]["value"]
    assert [r["label"] for r in rows] == ["CD", "RADIO", "A.AUX", "A.MEM", "N.RADIO", "N.MUSIC"]
    assert _rows(shown["BEO_SOURCES"]) == {"CD": (True, ""), "RADIO": (True, ""),
                                           "AUX_A": (False, ""), "A_MEM": (False, ""),
                                           "N_RADIO": (False, ""), "N_MUSIC": (False, "")}
    assert shown["BEO_SOURCES"]["discs"] is True
    assert shown["BEO_SOURCES"]["disc_machines"] == ["bs9000"]
    assert [r["has"] for r in rows] == [True, True, True, False, False, False]
    assert [r["measured"] for r in rows] == [True, True, False, False, True, True]
    assert [r["center"] for r in rows] == [False] * 4 + [True, True]
    assert set(shown["BEO_SOURCES"]["defaults"]) >= {"bs9000+", "bs3000+", "bs9000+beovision"}

    sent = [dict(r) for r in rows]
    sent[1]["on"] = False
    sent[2].update(on=True, name="Record player")
    assert admin.changes_for({"BEO_SOURCES": sent}, env) == {
        "BEO_SOURCES": "-RADIO,+A.AUX,A.AUX=Record player"}
    assert admin.changes_for({"BEO_SOURCES": rows}, env) == {}

    env["BEO_SOURCES"] = "-RADIO,+A.AUX,A.AUX=Record player"
    shown = {s["key"]: s for s in admin.settings(env)}
    assert _rows(shown["BEO_SOURCES"])["AUX_A"] == (True, "Record player")
    assert _rows(shown["BEO_SOURCES"])["RADIO"] == (False, "")


def test_cd_can_be_switched_off_but_not_everything_and_names_stay_plain(tmp_path, monkeypatch):
    env = admin.read_env(str(env_file(tmp_path)))
    monkeypatch.setattr(admin, "sound_cards", lambda: CARDS)
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-8": "Beolab 8"})
    rows = {s["key"]: s for s in admin.settings(env)}["BEO_SOURCES"]["value"]
    no_cd = [dict(r, on=False) if r["key"] == "CD" else r for r in rows]
    assert admin.changes_for({"BEO_SOURCES": no_cd}, env) == {"BEO_SOURCES": "-CD"}
    env["BEO_SOURCES"] = "-CD"
    assert {s["key"]: s for s in admin.settings(env)}["BEO_SOURCES"]["discs"] is False
    nothing = [dict(r, on=False) for r in rows]
    for wrong in (nothing, [dict(rows[1], name='Bad "name"')], [dict(rows[1], name="a,b")],
                  [dict(rows[1], on="yes")], "CD", ["CD"]):
        with pytest.raises(ValueError):
            admin.changes_for({"BEO_SOURCES": wrong}, env)


def test_another_machine_brings_its_own_sources(tmp_path, monkeypatch):
    env = admin.read_env(str(env_file(tmp_path)))
    monkeypatch.setattr(admin, "sound_cards", lambda: CARDS)
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-8": "Beolab 8"})
    defaults = {s["key"]: s for s in admin.settings(env)}["BEO_SOURCES"]["defaults"]
    assert admin.changes_for({"BEO_MACHINE": "bs3000", "BEO_SOURCES": defaults["bs3000+"]}, env) == {
        "BEO_MACHINE": "bs3000"}
    assert admin.changes_for({"BEO_MACHINE": "none", "BEO_SOURCES": []}, env) == {
        "BEO_MACHINE": "none"}


def test_a_television_beside_the_machine_adds_its_sources_switched_off_but_its_own(
        tmp_path, monkeypatch):
    env = admin.read_env(str(env_file(tmp_path)))
    monkeypatch.setattr(admin, "sound_cards", lambda: CARDS)
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-8": "Beolab 8"})
    shown = {s["key"]: s for s in admin.settings(env)}
    assert shown["BEO_BESIDE"]["value"] == []
    assert shown["BEO_BESIDE"]["choices"] == ["beovision", "linkroom"]
    rows = shown["BEO_SOURCES"]["defaults"]["bs9000+beovision"]
    assert [(r["label"], r["on"]) for r in rows] == [
        ("CD", True), ("RADIO", True), ("A.AUX", False), ("A.MEM", False), ("N.RADIO", False),
        ("N.MUSIC", False), ("TV", True),
        ("DTV", False), ("DVD", False), ("V.MEM", False), ("V.AUX", False), ("PC", False)]
    assert admin.changes_for({"BEO_BESIDE": ["linkroom", "beovision"], "BEO_SOURCES": rows},
                             env) == {"BEO_BESIDE": "beovision,linkroom"}
    # a link room adds nothing to choose
    assert ([r["label"] for r in shown["BEO_SOURCES"]["defaults"]["bs9000+linkroom"]]
            == ["CD", "RADIO", "A.AUX", "A.MEM", "N.RADIO", "N.MUSIC"])
    # one video master to a bus
    with pytest.raises(ValueError):
        admin.changes_for({"BEO_MACHINE": "beovision", "BEO_BESIDE": ["beovision"]}, env)
    with pytest.raises(ValueError):
        admin.changes_for({"BEO_BESIDE": ["bs3000"]}, env)


def test_each_source_can_take_its_sound_from_another_input(tmp_path, monkeypatch):
    cards = tmp_path / "cards"
    cards.write_text(" 0 [Headphones     ]: bcm2835 - bcm2835 Headphones\n"
                     " 1 [sndrpihifiberry]: HifiberryDacpAdcPro - snd_rpi_hifiberry\n"
                     " 2 [Digital        ]: USB-Audio - S/PDIF box\n")
    pcm = tmp_path / "pcm"
    pcm.write_text("00-00: bcm2835 Headphones : bcm2835 Headphones : playback 8\n"
                   "01-00: HiFiBerry DAC+ADC Pro HiFi : HiFiBerry : playback 1 : capture 1\n"
                   "02-00: USB Audio : USB Audio : capture 1\n")
    found = admin.capture_cards(str(cards), str(pcm))
    assert found == ["plughw:CARD=sndrpihifiberry,DEV=0", "plughw:CARD=Digital,DEV=0"]
    env = {"BEO_MACHINE": "bs9000", "BEO_SOURCE_INPUTS": "CD=plughw:CARD=Digital,DEV=0"}
    shown = {s["key"]: s for s in admin.settings(env, cards=[], types={}, inputs=found)}
    assert shown["BEO_SOURCE_INPUTS"]["value"] == {"CD": "plughw:CARD=Digital,DEV=0"}
    assert shown["BEO_SOURCE_CENTER"]["value"] is True
    monkeypatch.setattr(admin, "capture_cards", lambda: found)
    monkeypatch.setattr(admin, "sound_cards", lambda: [])
    monkeypatch.setattr(admin, "product_types", lambda: {"beolab-8": "Beolab 8"})
    assert admin.changes_for({"BEO_SOURCE_INPUTS": {"CD": "plughw:CARD=Digital,DEV=0",
                                                    "A.AUX": "plughw:CARD=sndrpihifiberry,DEV=0",
                                                    "RADIO": ""},
                              "BEO_SOURCE_CENTER": False}, env) == {
        "BEO_SOURCE_INPUTS": "CD=plughw:CARD=Digital,DEV=0;A.AUX=plughw:CARD=sndrpihifiberry,DEV=0",
        "BEO_SOURCE_CENTER": "off"}
    assert admin.changes_for({"BEO_SOURCE_INPUTS": {"CD": "plughw:CARD=Digital,DEV=0"}}, env) == {}
    with pytest.raises(ValueError):
        admin.changes_for({"BEO_SOURCE_INPUTS": {"CD": "hw:9,9"}}, env)
    assert admin.parse_inputs("CD=plughw:CARD=Digital,DEV=0; a.aux = hw:1,0 ;junk") == {
        "CD": "plughw:CARD=Digital,DEV=0", "A.AUX": "hw:1,0"}
    assert admin.source_center_on("") and admin.source_center_on("on")
    assert not admin.source_center_on("off")


def test_each_tool_the_sound_goes_through_is_tried_once_and_what_came_of_it_kept():
    """A tool that is missing, or dies at once as one built for another
    processor does, is silence with no other trace."""
    from types import SimpleNamespace
    answers = {"ffmpeg": SimpleNamespace(returncode=-4, stdout="", stderr=""),
               "arecord": SimpleNamespace(returncode=0, stdout="arecord: version 1.2.8 by Jaroslav\n",
                                          stderr=""),
               "aplay": FileNotFoundError()}

    def run(argv, **kw):
        a = answers[argv[0]]
        if isinstance(a, Exception):
            raise a
        return a
    found = admin.check_tools(run=run)
    assert found == {"ffmpeg": "failed: killed by SIGILL", "arecord": "ok: arecord: version 1.2.8 by Jaroslav",
                     "aplay": "missing"}
    assert admin.tools() == found


def test_what_root_made_in_the_clone_is_given_back_to_its_owner(tmp_path, monkeypatch):
    import os
    import sys
    import types
    (tmp_path / ".git").mkdir()
    for name in (".git/FETCH_HEAD", ".git/config", "README.md"):
        (tmp_path / name).write_text("x")
    root_made = {str(tmp_path / ".git" / "FETCH_HEAD"), str(tmp_path / "README.md")}
    owners, given = {}, []

    class Stat:
        """The real one, owned by whom the test says."""
        def __init__(self, real, uid):
            self._real, self.st_uid = real, uid

        def __getattr__(self, name):
            return getattr(self._real, name)

    real_stat, real_lstat = os.stat, os.lstat
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(os, "stat", lambda p, *a, **k: Stat(real_stat(p, *a, **k), 1000)
                        if str(p) == str(tmp_path) else real_stat(p, *a, **k))
    monkeypatch.setattr(os, "lstat", lambda p, *a, **k: Stat(
        real_lstat(p, *a, **k), owners.get(str(p), 0 if str(p) in root_made else 1000)))
    monkeypatch.setattr(os, "lchown", lambda p, uid, gid: (given.append(p), owners.update({p: uid})),
                        raising=False)
    monkeypatch.setitem(sys.modules, "pwd", types.SimpleNamespace(
        getpwuid=lambda uid: types.SimpleNamespace(pw_uid=uid, pw_gid=uid, pw_name="owner")))
    admin._give_back(str(tmp_path))
    assert sorted(given) == sorted(root_made)
    given.clear()
    admin._give_back(str(tmp_path))
    assert given == []
