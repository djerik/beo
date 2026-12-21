"""The icon other products draw for the classic product behind this one.

A BeoLink Converter NL/ML has a setting, "Icon shown in Apps", that changes
one field and nothing else: ``proxyMasterLinkType`` in its ``/BeoDevice``.
Type, item and product type stay as they are. A Moment reads the field when
it links to the product and draws a BeoSound 9000 instead of the converter.
We send the same field, so the Moment can draw the machine instead of the
product we otherwise look like.

Only two values have been read off a converter; the rest follow the same
pattern and are marked as unverified until someone reads them too.
"""
from __future__ import annotations

from typing import Dict, Mapping, NamedTuple, Optional

AUTO = ""          # follow the machine behind the product
NONE = "none"      # send no icon, as before the setting existed


class Icon(NamedTuple):
    wire: str          # the value of proxyMasterLinkType
    label: str         # what the converter's own page calls it
    verified: bool     # read off a real converter


# In the order the converter lists them, without its own icon.
ICONS: Dict[str, Icon] = {
    "bs5": Icon("BEOSOUND_5", "BeoSound 5", False),
    "bs4": Icon("BEOSOUND_4", "BeoSound 4", False),
    "bc2": Icon("BEOCENTER_2", "BeoCenter 2", True),
    "bs9000": Icon("BEOSOUND_9000", "BeoSound 9000", True),
    "bs3000": Icon("BEOSOUND_3000", "BeoSound 3000", False),
}

# The icon each machine is drawn with when the setting is left empty. The
# converter has no BeoSound 3200; the 3000 is the same machine to look at.
# It has none for a television either, so one sends no icon.
MACHINE_ICONS: Dict[str, str] = {
    "bs9000": "bs9000", "bc2": "bc2", "bs4": "bs4", "bs3000": "bs3000", "bs3200": "bs3000",
}

_OFF = ("none", "no", "off")


def configured_machine(env: Mapping[str, str]) -> str:
    """The machine the configuration names. A configuration from before
    BEO_MACHINE existed had only BEO_BACKEND, and the only machine there was
    then is a BeoSound 9000."""
    explicit = (env.get("BEO_MACHINE") or "").strip().lower()
    if explicit:
        return explicit
    return NONE if (env.get("BEO_BACKEND") or "").strip().lower() in _OFF else "bs9000"


def icon_for(setting: Optional[str], machine: Optional[str]) -> Optional[Icon]:
    """The icon to send: the one the setting names, the machine's own when it
    is left empty, or None. Raises ValueError on a setting with no such icon."""
    s = (setting or AUTO).strip().lower()
    if s == AUTO:
        key = MACHINE_ICONS.get((machine or "").strip().lower())
        return ICONS[key] if key else None
    if s in _OFF:
        return None
    try:
        return ICONS[s]
    except KeyError:
        raise ValueError("no icon called %r; one of: %s, or none"
                         % (setting, ", ".join(ICONS))) from None
