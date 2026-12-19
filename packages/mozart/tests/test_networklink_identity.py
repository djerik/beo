"""What the other products are told the product is, where it differs from
what the app sees."""
import pytest

from beo.mozart import facade


@pytest.fixture
def converter(monkeypatch):
    for name in ("NL_TYPE_NUMBER", "NL_ITEM_NUMBER", "NL_PRODUCT_TYPE"):
        monkeypatch.setattr(facade, name, getattr(facade, name))
    facade.set_networklink_identity("1790", "1179011", "BEOLINK_CONVERTER_NL_ML")


def test_left_alone_the_others_see_what_the_app_sees():
    assert facade.nl_jid() == "%s.%s.%s@products.bang-olufsen.com" % (
        facade.TYPE_NUMBER, facade.ITEM_NUMBER, facade.SERIAL)
    assert facade.beodevice()["beoDevice"]["productId"]["productType"] == facade.PRODUCT_TYPE


def test_as_a_converter_every_surface_the_others_read_says_so(converter):
    jid = "1790.1179011.%s@products.bang-olufsen.com" % facade.SERIAL
    assert facade.nl_jid() == jid
    product = facade.beodevice()["beoDevice"]["productId"]
    assert (product["productType"], product["typeNumber"], product["itemNumber"]) == (
        "BEOLINK_CONVERTER_NL_ML", "1790", "1179011")
    assert facade.system_products()[0]["jid"] == jid
    assert facade.GET_ROUTES["/api/v1/beolink/self"]()["jid"] == jid


def test_the_app_keeps_the_product_it_knows(converter):
    """The app's own list of sources stays under the jid it found the product by."""
    app_jid = "%s.%s.%s" % (facade.TYPE_NUMBER, facade.ITEM_NUMBER, facade.SERIAL)
    assert all(app_jid in s["id"] for s in facade.playback_sources()["items"] if ":" in s["id"])
