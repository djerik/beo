"""The icon other products draw for the machine behind the product."""
import pytest

from beo_adapter.icons import ICONS, MACHINE_ICONS, configured_machine, icon_for
from beo_adapter.machines import MACHINES


def test_the_values_read_off_a_converter():
    assert icon_for("bs9000", None).wire == "BEOSOUND_9000"
    assert icon_for("bc2", None).wire == "BEOCENTER_2"
    assert [k for k, i in ICONS.items() if i.verified] == ["bc2", "bs9000"]


@pytest.mark.parametrize("machine,wire", [
    ("bs9000", "BEOSOUND_9000"), ("bc2", "BEOCENTER_2"), ("bs4", "BEOSOUND_4"),
    ("bs3000", "BEOSOUND_3000"), ("bs3200", "BEOSOUND_3000")])
def test_left_empty_it_follows_the_machine(machine, wire):
    assert icon_for("", machine).wire == wire


def test_every_music_system_has_an_icon_and_a_television_none():
    """The converter has icons for music systems on Master Link only."""
    assert set(MACHINE_ICONS) == set(MACHINES) - {"beovision", "beosystem"}
    assert icon_for("", "beovision") is None


def test_none_and_no_machine_send_nothing():
    assert icon_for("none", "bs9000") is None
    assert icon_for("", "none") is None
    assert icon_for("", None) is None


def test_another_icon_than_the_machine_is_obeyed():
    assert icon_for("BS5", "bs9000").wire == "BEOSOUND_5"


def test_an_unknown_icon_is_refused():
    with pytest.raises(ValueError):
        icon_for("bs7000", "bs9000")


def test_the_machine_is_what_the_configuration_says():
    assert configured_machine({"BEO_MACHINE": "BC2"}) == "bc2"
    assert configured_machine({}) == "bs9000", "configurations from before BEO_MACHINE"
    assert configured_machine({"BEO_BACKEND": "none"}) == "none"
