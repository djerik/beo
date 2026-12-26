"""The product's own settings, its restart, its updates and its support file,
for the page in a browser.

The settings are the lines of /etc/beo/product.env the owner may change: the
name, the product the app sees, the machine behind it, the icon other
products draw for it and the sources it shows, what the product does on the
network, what it shows, its own output and how much it logs. They are read
when the service starts, so a change takes effect at the next start, and that
start waits for the music to stop unless the owner says otherwise. What could
leave the product unable to start (the Master Link port, the sound cards it
captures from and plays into) stays in the file, for whoever installed it.

An update is deploy/update.sh run in the clone the service runs from, as the
user who owns the clone. It restarts the service, so it runs outside it: the
service would otherwise end it halfway.
"""
from __future__ import annotations

import logging
import os
import re
import signal
import subprocess
import threading
import time
from typing import Callable, Dict, List, Optional

log = logging.getLogger("beo-adapter.admin")

ENV_FILE = os.environ.get("BEO_ENV_FILE", "/etc/beo/product.env")
SERVICE = "beo-adapter"
UPDATE_LOG = "/tmp/beo-update.log"
QUIET_POLL_S = 2.0

ON = ("1", "true", "yes", "on")
LOG_LEVELS = ("WARNING", "INFO", "DEBUG")
SECRET = re.compile(r"(KEY|PASS|TOKEN|SECRET)", re.I)


def version() -> str:
    """What the installer found this to be: a release, a commit, or unknown
    for a copy that came without its history."""
    try:
        with open(os.environ.get("BEO_VERSION_FILE", "/etc/beo/version"), encoding="utf-8") as f:
            return f.read().strip() or "unknown"
    except OSError:
        return "unknown"


def said_on(value: str) -> bool:
    return str(value or "").strip().lower() in ON


# ---------------------------------------------------------------- the file
def read_env(path: Optional[str] = None) -> Dict[str, str]:
    """KEY=value lines, the last one of a key counting, as the shell reads them."""
    path = path or ENV_FILE
    values: Dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"\s*([A-Z][A-Z0-9_]*)=(.*)$", line.rstrip("\n"))
                if m:
                    values[m.group(1)] = _unquote(m.group(2))
    except OSError:
        pass
    return values


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _quote(value: str) -> str:
    """As the shell and systemd both read it back."""
    if re.fullmatch(r"[A-Za-z0-9_.,:=@/+-]*", value):
        return value
    return '"%s"' % value.replace("\\", "\\\\").replace('"', '\\"')


def write_env(changes: Dict[str, str], path: Optional[str] = None) -> None:
    """Change these keys and leave every other line, comments included, as it
    was. The file as it was is kept beside it, and the new one replaces it in
    one step, so a power cut leaves the one or the other."""
    path = path or ENV_FILE
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    left = dict(changes)
    out = []
    for line in lines:
        m = re.match(r"\s*([A-Z][A-Z0-9_]*)=", line)
        if m and m.group(1) in changes:
            if m.group(1) in left:
                out.append("%s=%s" % (m.group(1), _quote(left.pop(m.group(1)))))
            continue
        out.append(line)
    out += ["%s=%s" % (k, _quote(v)) for k, v in left.items()]
    if lines:
        with open(path + ".prev", "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    tmp = path + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- the settings
def capture_cards(cards: str = "/proc/asound/cards", pcm: str = "/proc/asound/pcm") -> List[str]:
    """The inputs the product could take a source's sound from, as ALSA names them."""
    try:
        with open(cards, encoding="utf-8") as f:
            ids = {int(m.group(1)): m.group(2)
                   for m in re.finditer(r"^\s*(\d+)\s+\[(\S+)\s*\]", f.read(), re.M)}
        with open(pcm, encoding="utf-8") as f:
            found = re.findall(r"^(\d+)-(\d+):.*:\s*capture\s+\d+", f.read(), re.M)
    except OSError:
        return []
    return ["plughw:CARD=%s,DEV=%d" % (ids[int(c)], int(d)) for c, d in found if int(c) in ids]


def parse_inputs(text: str) -> Dict[str, str]:
    """BEO_SOURCE_INPUTS: the input a source's sound is taken from where it is
    not the usual one, source by source: CD=plughw:CARD=x,DEV=0;A.AUX=...
    A source is named by what the remote calls it."""
    out: Dict[str, str] = {}
    for part in (text or "").split(";"):
        if "=" not in part:
            continue
        label, device = (x.strip() for x in part.split("=", 1))
        if label and device:
            out[label.upper()] = device
    return out


def _inputs_setting(env: Dict[str, str], cards: List[str]) -> dict:
    value = parse_inputs(env.get("BEO_SOURCE_INPUTS", ""))
    choices = list(cards) + [d for d in value.values() if d not in cards]
    return {"key": "BEO_SOURCE_INPUTS", "kind": "inputs", "value": value, "choices": choices,
            "usual": env.get("BEO_CAPTURE_DEVICE", "") or "hw:0,0"}


def sound_cards(path: str = "/proc/asound/cards") -> List[str]:
    """The cards the product could play its own output on, as ALSA names them."""
    try:
        with open(path, encoding="utf-8") as f:
            return ["plughw:CARD=%s,DEV=0" % m.group(1)
                    for m in re.finditer(r"^\s*\d+\s+\[(\S+)\s*\]", f.read(), re.M)]
    except OSError:
        return []


# What the other products may be told the product is, for trying which of
# them a product with a fixed list of icons draws: (type number, item number,
# product type, whether the jid changes too), empty for the app's own. A
# converter is known to every product, but its jid is not the one the app
# knows, so the app cannot show the product in a group while it is one; with
# the converter's fields under the app's jid, it still can.
NETWORKLINK_IDENTITIES: Dict[str, tuple] = {
    "product": ("", "", "", True),
    "nlml-converter-fields": ("1790", "1179011", "BEOLINK_CONVERTER_NL_ML", False),
    "nlml-converter": ("1790", "1179011", "BEOLINK_CONVERTER_NL_ML", True),
}

# How the product's sources are listed to a remote that asks the way it asks a
# converter, and where an unnamed disc's number goes in what other products are
# told plays.
ZONE_SOURCES = ("one", "slots")
DISC_LABELS = ("artist", "album", "both", "none", "station")
# What is on the interface's Datalink socket: nothing, a record player on
# DL'80, or a music system on DL'86.
DATALINKS = ("off", "beogram", "system")


def networklink_identity(env: Dict[str, str]) -> tuple:
    """(type number, item number, product type, jid too) the configuration
    asks the other products be told; empty fields keep the app's."""
    kind = env.get("BEO_NL_IDENTITY", "").strip().lower() or "product"
    return NETWORKLINK_IDENTITIES.get(kind, NETWORKLINK_IDENTITIES["product"])


def machine_setting(env: Dict[str, str]) -> dict:
    """BEO_MACHINE: what sits behind the product. Choosing it chooses the
    icon and the sources too, until the owner says otherwise."""
    from .icons import configured_machine
    from .machines import MACHINES, NONE
    value = configured_machine(env)
    choices = [NONE] + list(MACHINES)
    return {"key": "BEO_MACHINE", "kind": "choice", "value": value,
            "choices": choices if value in choices else [value] + choices,
            "labels": {k: m.description for k, m in MACHINES.items()}}


def beside_setting(env: Dict[str, str]) -> dict:
    """BEO_BESIDE: what else is on the bus, any of them."""
    from .machines import BESIDE, beside_named
    try:
        value = [m.key for m in beside_named(env.get("BEO_BESIDE", ""))]
    except ValueError:
        value = []
    return {"key": "BEO_BESIDE", "kind": "several", "value": value, "choices": list(BESIDE),
            "labels": {k: m.description for k, m in BESIDE.items()}}


def _machine(key: str, beside: str = ""):
    """The machine behind the product with what is beside it, or None."""
    from .machines import on_the_bus
    try:
        return on_the_bus(key, beside)[0]
    except ValueError:
        return None


def bus_key(machine: str, beside) -> str:
    """How the page looks up the sources of a machine with others beside it."""
    return "%s+%s" % (machine, ",".join(sorted(beside)))


def source_rows(machine, text: str = "") -> List[dict]:
    """The machine's sources as the page lists them: every source it can be
    set to show, whether it is on and what it is called, beside what the
    machine itself would say. A machine with nothing to say has none."""
    if machine is None:
        return []
    own = {s.key for m in machine.masters
           for s in tuple(m.music_system.sources) + tuple(m.music_system.extra)}
    try:
        shown = machine.configured(text)
    except ValueError:
        shown = machine
    return [{"key": s.key, "label": s.name, "on": s.key in shown.slots,
             "name": shown.name_of(s.key) or "", "default": s.key in machine.default_slots,
             "has": s.key in own, "measured": s.measured,
             "center": s.key in ("N_MUSIC", "N_RADIO")}
            for s in machine.offered]


def sources_text(rows: List[dict], defaults: List[dict]) -> str:
    """BEO_SOURCES for what the page sent: only what differs from the
    machine's own choice, so a machine chosen later brings its own."""
    parts, on_count = [], 0
    for row in defaults:
        sent = next((r for r in rows if r.get("key") == row["key"]), None)
        if sent is None:
            continue
        on, name = sent.get("on"), str(sent.get("name") or "").strip()
        if not isinstance(on, bool):
            raise ValueError("BEO_SOURCES: %s is on or off" % row["label"])
        if name and (len(name) > 24 or any(c in name for c in ",=\n\r\"\\$`")):
            raise ValueError("BEO_SOURCES: the name of %s must be 1 to 24 plain characters"
                             % row["label"])
        on_count += on
        if on != row["default"]:
            parts.append(("+" if on else "-") + row["label"])
        if name:
            parts.append("%s=%s" % (row["label"], name))
    if defaults and not on_count:
        raise ValueError("BEO_SOURCES: at least one source must be on")
    return ",".join(parts)


def _sources_setting(env: Dict[str, str]) -> dict:
    """Which sources the product shows and what it calls them, with what
    each machine would choose by itself, so the page can start from that
    when another machine is chosen. Any of them can be switched off, but not
    all."""
    from itertools import combinations
    from .icons import configured_machine
    from .machines import BESIDE, MACHINES, NONE
    text = env.get("BEO_SOURCES", "")
    machine = _machine(configured_machine(env), env.get("BEO_BESIDE", ""))
    try:
        discs = machine is not None and machine.configured(text).shows_discs
    except ValueError:
        discs = machine is not None and machine.shows_discs
    # Whether the app is shown discs now, and which machines can show them:
    # the page warns when a change moves the product from one to the other,
    # which the app takes for another product.
    return {"key": "BEO_SOURCES", "kind": "sources", "text": text,
            "value": source_rows(machine, text), "discs": discs,
            "disc_machines": [k for k, m in MACHINES.items() if m.music_system.discs is not None],
            "defaults": {bus_key(k, b): source_rows(_machine(k, ",".join(b)))
                         for k in [NONE] + list(MACHINES)
                         for n in range(len(BESIDE) + 1)
                         for b in combinations(BESIDE, n)}}


def _one_of(env: Dict[str, str], key: str, choices: tuple) -> dict:
    """A choice setting whose first choice is what an empty line means."""
    value = env.get(key, "").strip().lower() or choices[0]
    return {"key": key, "kind": "choice", "value": value,
            "choices": list(choices) if value in choices else [value] + list(choices)}


def chosen(env: Dict[str, str], key: str, choices: tuple) -> str:
    """The value of a choice setting, the first choice when it is empty or
    none of them."""
    value = env.get(key, "").strip().lower()
    return value if value in choices else choices[0]


def product_types() -> Dict[str, str]:
    """The product types the app knows, by key, with the names it shows."""
    from beo.mozart.profile import MOZART_TYPES
    return {k: t.display_name for k, t in MOZART_TYPES.items()}


def icon_setting(env: Dict[str, str]) -> dict:
    """BEO_ML_ICON: empty follows the machine, and its label says which icon
    that is, so the page can show what the product sends without a choice."""
    from .icons import AUTO, ICONS, MACHINE_ICONS, NONE, configured_machine, icon_for
    value = (env.get("BEO_ML_ICON") or AUTO).strip().lower()
    choices = [AUTO, NONE] + list(ICONS)
    auto = icon_for(AUTO, configured_machine(env))
    labels = {k: i.label for k, i in ICONS.items()}
    labels[AUTO] = auto.label if auto is not None else ""
    # Which icon automatic means for each machine, for a page where another
    # machine has just been chosen.
    by_machine = {m: (icon_for(AUTO, m).label if icon_for(AUTO, m) else "") for m in MACHINE_ICONS}
    return {"key": "BEO_ML_ICON", "kind": "choice", "value": value,
            "choices": choices if value in choices else [value] + choices, "labels": labels,
            "auto": by_machine}


def settings(env: Optional[Dict[str, str]] = None, *, cards: Optional[List[str]] = None,
             types: Optional[Dict[str, str]] = None,
             inputs: Optional[List[str]] = None) -> List[dict]:
    """What the page shows: each setting, its value and its kind."""
    env = read_env() if env is None else env
    cards = sound_cards() if cards is None else cards
    inputs = capture_cards() if inputs is None else inputs
    types = product_types() if types is None else types
    speaker = env.get("BEO_SPEAKER_DEVICE", "")
    product = env.get("BEO_PRODUCT", "") or "beolab-8"
    return [
        {"key": "BEO_NAME", "kind": "text", "value": env.get("BEO_NAME", "")},
        {"key": "BEO_PRODUCT", "kind": "choice", "value": product,
         "choices": list(types) if product in types else [product] + list(types),
         "labels": dict(types)},
        machine_setting(env),
        beside_setting(env),
        icon_setting(env),
        _sources_setting(env),
        {"key": "BEO_SOURCE_CENTER", "kind": "bool",
         "value": source_center_on(env.get("BEO_SOURCE_CENTER", ""))},
        _inputs_setting(env, inputs),
        _one_of(env, "BEO_DATALINK", DATALINKS),
        {"key": "BEO_BEOLINK", "kind": "bool", "value": said_on(env.get("BEO_BEOLINK"))},
        {"key": "BEO_LISTEN", "kind": "bool", "value": listen_on(env.get("BEO_LISTEN", ""))},
        {"key": "BEO_ENROL", "kind": "bool",
         "value": enrol_on(env.get("BEO_ENROL", ""), env.get("BEO_LISTEN", ""))},
        _one_of(env, "BEO_NL_IDENTITY", tuple(NETWORKLINK_IDENTITIES)),
        {"key": "BEO_REMOTE_KEYS", "kind": "bool", "value": said_on(env.get("BEO_REMOTE_KEYS"))},
        _one_of(env, "BEO_ZONE_SOURCES", ZONE_SOURCES),
        _one_of(env, "BEO_DISC_LABEL", DISC_LABELS),
        {"key": "BEO_SPEAKER_DEVICE", "kind": "choice", "value": speaker,
         "choices": [""] + (cards if not speaker or speaker in cards else [speaker] + cards)},
        {"key": "BEO_LOG_LEVEL", "kind": "choice",
         "value": (env.get("BEO_LOG_LEVEL") or "INFO").upper(), "choices": list(LOG_LEVELS)},
    ]


def source_center_on(value: str) -> bool:
    """BEO_SOURCE_CENTER: on unless it says off."""
    v = str(value or "").strip().lower()
    return not v or said_on(v)


def listen_on(value: str) -> bool:
    """BEO_LISTEN is on, or the addresses of products to hold a session to."""
    v = value.strip().lower()
    return bool(v) and v not in ("0", "off", "no", "false")


def enrol_on(enrol: str, listen: str) -> bool:
    """BEO_ENROL as it says; left empty, it follows BEO_LISTEN, since no source
    plays to a product that is not in the configuration."""
    v = str(enrol or "").strip().lower()
    return said_on(v) if v else listen_on(listen)


def changes_for(wanted: Dict[str, object], env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The lines to write for what the page sent; raises ValueError on a value
    the setting cannot take. A setting left as it was is not written."""
    env = read_env() if env is None else env
    current = {s["key"]: s for s in settings(env)}
    out: Dict[str, str] = {}
    for key, value in wanted.items():
        s = current.get(key)
        if s is None:
            raise ValueError("%s is not a setting the page changes" % key)
        if s["kind"] == "bool":
            if not isinstance(value, bool):
                raise ValueError("%s is on or off" % key)
            if value == s["value"]:
                continue
            if key == "BEO_LISTEN" and value is False:
                out[key] = "off"
            else:
                out[key] = "on" if value else "off"
        elif s["kind"] == "sources":
            # Against the machine the page chose, which may be a new one.
            from .icons import configured_machine
            machine = str(wanted.get("BEO_MACHINE") or configured_machine(env)).strip().lower()
            beside = wanted.get("BEO_BESIDE")
            beside = env.get("BEO_BESIDE", "") if beside is None else ",".join(map(str, beside))
            if not isinstance(value, list) or not all(isinstance(r, dict) for r in value):
                raise ValueError("%s is a list of sources" % key)
            text = sources_text(value, source_rows(_machine(machine, beside)))
            if text != s["text"]:
                out[key] = text
        elif s["kind"] == "inputs":
            if not isinstance(value, dict):
                raise ValueError("%s is a source and an input for each" % key)
            parts = []
            for label, device in value.items():
                device = str(device or "").strip()
                if not device:
                    continue
                if device not in s["choices"] or any(c in str(label) for c in ";=\n\r\"\\$`"):
                    raise ValueError("%s: %s cannot be taken from %r" % (key, label, device))
                parts.append("%s=%s" % (str(label).strip(), device))
            text = ";".join(parts)
            if parse_inputs(text) != s["value"]:
                out[key] = text
        elif s["kind"] == "several":
            if not isinstance(value, list) or any(v not in s["choices"] for v in value):
                raise ValueError("%s is some of %s" % (key, ", ".join(s["choices"])))
            # Against the machine the page chose: a bus with two masters of
            # a kind is refused here, not when the product starts.
            from .machines import on_the_bus
            on_the_bus(str(wanted.get("BEO_MACHINE") or current["BEO_MACHINE"]["value"]),
                       ",".join(value))
            text = ",".join(c for c in s["choices"] if c in value)
            if text != ",".join(s["value"]):
                out[key] = text
        elif s["kind"] == "choice":
            if value not in s["choices"]:
                raise ValueError("%s cannot be %r" % (key, value))
            if value != s["value"]:
                out[key] = str(value)
        else:
            text = str(value).strip()
            if not text or len(text) > 40 or any(c in text for c in "\n\r\"\\$`"):
                raise ValueError("%s must be 1 to 40 plain characters" % key)
            if text != s["value"]:
                out[key] = text
    return out


# ---------------------------------------------------------------- restarting
class Restarter:
    """Restart the service, at once or when it is quiet: nothing plays, nobody
    listens, and it listens to nobody."""

    def __init__(self, quiet: Callable[[], bool], *,
                 run: Callable[[List[str]], object] = subprocess.Popen):
        self.quiet, self._run = quiet, run
        self.pending = False
        self._lock = threading.Lock()

    def request(self, force: bool = False) -> str:
        """'now' or 'waiting'."""
        if force or self.quiet():
            self._restart()
            return "now"
        with self._lock:
            if not self.pending:
                self.pending = True
                threading.Thread(target=self._wait, name="restart-when-quiet", daemon=True).start()
        log.info("restart: waiting for the music to stop")
        return "waiting"

    def cancel(self) -> None:
        self.pending = False

    def _wait(self) -> None:
        while self.pending:
            if self.quiet():
                self.pending = False
                self._restart()
                return
            time.sleep(QUIET_POLL_S)

    def _restart(self) -> None:
        log.warning("restart: asked for on the product's page")

        def later():
            # The page hears the answer first.
            time.sleep(1.0)
            self._run(["systemctl", "restart", SERVICE])
        threading.Thread(target=later, name="restart", daemon=True).start()


# ---------------------------------------------------------------- updates
def source_dir() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))


def _owner(path: str) -> str:
    import pwd
    return pwd.getpwuid(os.stat(path).st_uid).pw_name


def _git(src: str, *args: str, timeout: float = 30) -> str:
    """git in the clone, as its owner: git refuses a clone someone else owns."""
    owner = _owner(src)
    argv = ["git", "-C", src] + list(args)
    if os.geteuid() == 0 and owner != "root":
        argv = ["runuser", "-u", owner, "--"] + argv
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                          check=True).stdout.strip()


def _give_back(src: str) -> None:
    """Give the clone's owner back what root made in it: a git run with sudo
    leaves files the owner cannot write, and every later fetch and update by
    the owner then fails on them."""
    if getattr(os, "geteuid", lambda: -1)() != 0:
        return
    import pwd
    owner = pwd.getpwuid(os.stat(src).st_uid)
    if owner.pw_uid == 0:
        return
    given = 0
    for top, dirs, files in os.walk(src):
        for name in dirs + files:
            path = os.path.join(top, name)
            try:
                if os.lstat(path).st_uid == 0:
                    os.lchown(path, owner.pw_uid, owner.pw_gid)
                    given += 1
            except OSError:
                pass
    if given:
        log.warning("update: %d files in the clone belonged to root and were given back to %s",
                    given, owner.pw_name)


def update_state(src: Optional[str] = None, version: str = "") -> dict:
    """The version, the releases there are, whether files here were edited
    (an update would refuse), and how the last update went."""
    src = src or source_dir()
    state = {"version": version, "versions": [], "edited": False, "clone": False,
             "running": _updating(), "log": _tail(UPDATE_LOG, 40)}
    try:
        _git(src, "rev-parse", "--git-dir")
    except (OSError, subprocess.SubprocessError):
        return state
    state["clone"] = True
    try:
        state["versions"] = _git(src, "tag", "--sort=-creatordate").split()[:10]
        state["edited"] = bool(_git(src, "status", "--porcelain", "--untracked-files=no"))
    except (OSError, subprocess.SubprocessError) as e:
        log.info("update: the clone could not be read (%s)", e)
    return state


def fetch_versions(src: Optional[str] = None) -> Optional[str]:
    """Ask the repository for its releases; None, or what went wrong."""
    src = src or source_dir()
    try:
        _give_back(src)
        _git(src, "fetch", "--quiet", "--tags", "origin", timeout=60)
        return None
    except subprocess.CalledProcessError as e:
        return (e.stderr or str(e)).strip()[-300:]
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)


def start_update(version: str = "", force: bool = False, src: Optional[str] = None,
                 run: Callable[..., object] = subprocess.run) -> Optional[str]:
    """Run update.sh outside the service; None, or why it did not start."""
    src = src or source_dir()
    if version and not re.fullmatch(r"[A-Za-z0-9._/-]{1,64}", version):
        return "no such version"
    if _updating():
        return "an update is running"
    try:
        _give_back(src)
    except OSError as e:
        log.warning("update: the clone could not be given back to its owner: %s", e)
    owner = _owner(src)
    script = src.rstrip("/") + "/deploy/update.sh"
    args = " ".join(x for x in (version, "--force" if force else "") if x)
    command = "bash %s %s > %s 2>&1" % (script, args, UPDATE_LOG)
    argv = ["systemd-run", "--unit=beo-update-%d" % int(time.time()), "--collect",
            "--uid=%s" % owner, "--setenv=HOME=%s" % os.path.expanduser("~" + owner),
            "bash", "-c", command]
    try:
        run(argv, capture_output=True, text=True, timeout=10, check=True)
    except subprocess.CalledProcessError as e:
        return (e.stderr or str(e)).strip()[-300:]
    except (OSError, subprocess.SubprocessError) as e:
        return str(e)
    log.warning("update: started (%s)", args or "the latest")
    return None


def _updating() -> bool:
    try:
        out = subprocess.run(["systemctl", "list-units", "--no-legend", "beo-update-*"],
                             capture_output=True, text=True, timeout=5).stdout
        return "running" in out
    except (OSError, subprocess.SubprocessError):
        return False


def _tail(path: str, lines: int) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return "".join(f.readlines()[-lines:])
    except OSError:
        return ""


# ---------------------------------------------------------------- tools
# The programs the product's sound goes through. One that is missing, or
# broken on the system so that it dies at once, is silence with no other
# trace: each is run once at the start and what came of it is kept.
TOOLS = {"ffmpeg": ["ffmpeg", "-version"], "arecord": ["arecord", "--version"],
         "aplay": ["aplay", "--version"]}
_tools: Dict[str, str] = {}


def check_tools(run=subprocess.run) -> Dict[str, str]:
    """Each tool: "ok: <its first line>", "missing", or "failed: <why>"."""
    out = {}
    for name, argv in TOOLS.items():
        try:
            r = run(argv, capture_output=True, text=True, timeout=10)
        except FileNotFoundError:
            out[name] = "missing"
            continue
        except (OSError, subprocess.SubprocessError) as e:
            out[name] = "failed: %s" % e
            continue
        said = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        if r.returncode == 0:
            out[name] = "ok: " + (said[0] if said else "")
        elif r.returncode < 0:
            try:
                why = signal.Signals(-r.returncode).name
            except ValueError:
                why = "signal %d" % -r.returncode
            out[name] = "failed: killed by %s" % why
        else:
            out[name] = "failed: exit %d%s" % (r.returncode, ": " + said[-1] if said else "")
    _tools.clear()
    _tools.update(out)
    for name, result in out.items():
        (log.info if result.startswith("ok") else log.error)("tool %s: %s", name, result)
    return out


def tools() -> Dict[str, str]:
    """What the start found, for the diagnostics."""
    return dict(_tools)


# ---------------------------------------------------------------- support
def journal(lines: int = 200, since: Optional[str] = None) -> str:
    """The service's log: its last lines, or everything since a moment."""
    argv = ["journalctl", "-u", SERVICE, "--no-pager", "-o", "short-iso"]
    argv += ["--since", since] if since else ["-n", str(lines)]
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError) as e:
        return "the log could not be read: %s\n" % e


# What the support file covers: a day, so that what happened overnight is in
# it, without what is asked every few seconds, and never more than this many
# lines, the last ones.
SUPPORT_SINCE = "24 hours ago"
SUPPORT_LINES = 40000
ROUTINE_LINE = re.compile(r"GET  /(Ping|BeoNotify/Notifications|api/v1/beolink/(listeners|peers)|"
                          r"web/peer|web/sources)\b|notification stream (opened|closed)")


def support_log(since: str = SUPPORT_SINCE, most: int = SUPPORT_LINES) -> str:
    text = journal(since=since)
    kept = [line for line in text.splitlines(True) if not ROUTINE_LINE.search(line)]
    if len(kept) > most:
        kept = ["(the first %d lines of the day are left out)\n" % (len(kept) - most)] + kept[-most:]
    return "".join(kept)


def shown_settings(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The whole configuration, with whatever is a key or a password left out."""
    env = read_env() if env is None else env
    return {k: ("(set)" if SECRET.search(k) and v else v) for k, v in env.items()}


def support_file(diagnostics: dict) -> str:
    import json
    return ("Support file, %s\n\n== diagnostics\n%s\n\n== settings\n%s\n\n== log\n%s"
            % (time.strftime("%Y-%m-%d %H:%M:%S"), json.dumps(diagnostics, indent=1),
               "\n".join("%s=%s" % kv for kv in shown_settings().items()), support_log()))


__all__ = ["version", "read_env", "write_env", "settings", "changes_for", "Restarter", "update_state",
           "fetch_versions", "start_update", "check_tools", "tools", "journal", "support_file", "support_log", "shown_settings",
           "sound_cards"]
