"""The product's own settings, its restart, its updates and its support file,
for the page in a browser.

The settings are the lines of /etc/beo/product.env the owner may change: the
name, the product the app sees, the icon other products draw for it, what the
product does on the network, what it shows, its own output and how much it logs. They are read when the service
starts, so a change takes effect at the next start, and that start waits for
the music to stop unless the owner says otherwise. What could leave the
product unable to start (the machine, the Master Link port, the sound cards
it captures from and plays into) stays in the file, for whoever installed it.

An update is deploy/update.sh run in the clone the service runs from, as the
user who owns the clone. It restarts the service, so it runs outside it: the
service would otherwise end it halfway.
"""
from __future__ import annotations

import logging
import os
import re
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
# product type), empty for the app's own. A converter is known to every
# product, but its jid is not the one the app knows, so the app cannot show
# the product in a group while it is one.
NETWORKLINK_IDENTITIES: Dict[str, tuple] = {
    "product": ("", "", ""),
    "nlml-converter": ("1790", "1179011", "BEOLINK_CONVERTER_NL_ML"),
}


def networklink_identity(env: Dict[str, str]) -> tuple:
    """(type number, item number, product type) the configuration asks the
    other products be told; empty fields keep the app's."""
    kind = env.get("BEO_NL_IDENTITY", "").strip().lower() or "product"
    numbers = NETWORKLINK_IDENTITIES.get(kind, NETWORKLINK_IDENTITIES["product"])
    return numbers


def product_types() -> Dict[str, str]:
    """The product types the app knows, by key, with the names it shows."""
    from beo.mozart.profile import MOZART_TYPES
    return {k: t.display_name for k, t in MOZART_TYPES.items()}


def icon_setting(env: Dict[str, str]) -> dict:
    """BEO_ML_ICON: empty follows the machine, and its label says which icon
    that is, so the page can show what the product sends without a choice."""
    from .icons import AUTO, ICONS, NONE, configured_machine, icon_for
    value = (env.get("BEO_ML_ICON") or AUTO).strip().lower()
    choices = [AUTO, NONE] + list(ICONS)
    auto = icon_for(AUTO, configured_machine(env))
    labels = {k: i.label for k, i in ICONS.items()}
    labels[AUTO] = auto.label if auto is not None else ""
    return {"key": "BEO_ML_ICON", "kind": "choice", "value": value,
            "choices": choices if value in choices else [value] + choices, "labels": labels}


def settings(env: Optional[Dict[str, str]] = None, *, cards: Optional[List[str]] = None,
             types: Optional[Dict[str, str]] = None) -> List[dict]:
    """What the page shows: each setting, its value and its kind."""
    env = read_env() if env is None else env
    cards = sound_cards() if cards is None else cards
    types = product_types() if types is None else types
    speaker = env.get("BEO_SPEAKER_DEVICE", "")
    product = env.get("BEO_PRODUCT", "") or "beolab-8"
    nl = env.get("BEO_NL_IDENTITY", "").strip().lower() or "product"
    return [
        {"key": "BEO_NAME", "kind": "text", "value": env.get("BEO_NAME", "")},
        {"key": "BEO_PRODUCT", "kind": "choice", "value": product,
         "choices": list(types) if product in types else [product] + list(types),
         "labels": dict(types)},
        icon_setting(env),
        {"key": "BEO_BEOLINK", "kind": "bool", "value": said_on(env.get("BEO_BEOLINK"))},
        {"key": "BEO_LISTEN", "kind": "bool", "value": listen_on(env.get("BEO_LISTEN", ""))},
        {"key": "BEO_ENROL", "kind": "bool",
         "value": enrol_on(env.get("BEO_ENROL", ""), env.get("BEO_LISTEN", ""))},
        {"key": "BEO_NL_IDENTITY", "kind": "choice", "value": nl,
         "choices": list(NETWORKLINK_IDENTITIES) if nl in NETWORKLINK_IDENTITIES
         else [nl] + list(NETWORKLINK_IDENTITIES)},
        {"key": "BEO_REMOTE_KEYS", "kind": "bool", "value": said_on(env.get("BEO_REMOTE_KEYS"))},
        {"key": "BEO_SPEAKER_DEVICE", "kind": "choice", "value": speaker,
         "choices": [""] + (cards if not speaker or speaker in cards else [speaker] + cards)},
        {"key": "BEO_LOG_LEVEL", "kind": "choice",
         "value": (env.get("BEO_LOG_LEVEL") or "INFO").upper(), "choices": list(LOG_LEVELS)},
    ]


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


# ---------------------------------------------------------------- support
def journal(lines: int = 200) -> str:
    try:
        return subprocess.run(["journalctl", "-u", SERVICE, "-n", str(lines), "--no-pager",
                               "-o", "short-iso"], capture_output=True, text=True,
                              timeout=20).stdout
    except (OSError, subprocess.SubprocessError) as e:
        return "the log could not be read: %s\n" % e


def shown_settings(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The whole configuration, with whatever is a key or a password left out."""
    env = read_env() if env is None else env
    return {k: ("(set)" if SECRET.search(k) and v else v) for k, v in env.items()}


def support_file(diagnostics: dict, lines: int = 3000) -> str:
    import json
    return ("Support file, %s\n\n== diagnostics\n%s\n\n== settings\n%s\n\n== log\n%s"
            % (time.strftime("%Y-%m-%d %H:%M:%S"), json.dumps(diagnostics, indent=1),
               "\n".join("%s=%s" % kv for kv in shown_settings().items()), journal(lines)))


__all__ = ["version", "read_env", "write_env", "settings", "changes_for", "Restarter", "update_state",
           "fetch_versions", "start_update", "journal", "support_file", "shown_settings",
           "sound_cards"]
