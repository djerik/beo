"""The remote keys a classic product's sources are listed with."""
import pytest

from beo.networklink import sources
from beo.networklink.sources import SOURCES, STANDARD, IrMapping, give_slot_keys


@pytest.fixture(autouse=True)
def reset():
    yield
    give_slot_keys(False)


def test_a_slot_has_no_keys_unless_the_product_is_set_to_give_them():
    assert SOURCES["CD"].keys == () and SOURCES["CD"].ir == ""
    give_slot_keys(True)
    assert SOURCES["CD"].keys == (IrMapping(0, 0, 146), IrMapping(11, 0, 146))
    assert SOURCES["RADIO"].keys == (IrMapping(0, 0, 129), IrMapping(11, 0, 129))
    assert "<command>146</command>" in SOURCES["CD"].named("Beosound 9000").ir


def test_a_source_with_keys_of_its_own_keeps_them():
    give_slot_keys(True)
    assert STANDARD["beoradio"].keys == STANDARD["beoradio"].ir_mapping != ()
    assert sources.SLOT_KEYS["RADIO"] != STANDARD["beoradio"].ir_mapping
