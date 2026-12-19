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
    monkeypatch.setattr(admin, "journal", lambda lines=0: "a log line\n")
    text = admin.support_file({"version": "v0.2.0"})
    assert "abc123" not in text and '"version": "v0.2.0"' in text and text.endswith("a log line\n")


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
    assert admin.networklink_identity({}) == ("", "", "")
    assert admin.networklink_identity({"BEO_NL_IDENTITY": "nlml-converter"}) == (
        "1790", "1179011", "BEOLINK_CONVERTER_NL_ML")
