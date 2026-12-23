"""What the other products are told the product is, where it differs from
what the app sees."""
import pytest

from beo.mozart import facade
from beo.mozart import beozone


@pytest.fixture
def converter(monkeypatch):
    for name in ("NL_TYPE_NUMBER", "NL_ITEM_NUMBER", "NL_PRODUCT_TYPE", "NL_JID_TOO"):
        monkeypatch.setattr(facade, name, getattr(facade, name))
    facade.set_networklink_identity("1790", "1179011", "BEOLINK_CONVERTER_NL_ML")


def test_left_alone_the_others_see_what_the_app_sees():
    assert facade.nl_jid() == "%s.%s.%s@products.bang-olufsen.com" % (
        facade.TYPE_NUMBER, facade.ITEM_NUMBER, facade.SERIAL)
    assert beozone.beodevice()["beoDevice"]["productId"]["productType"] == facade.PRODUCT_TYPE


def test_as_a_converter_every_surface_the_others_read_says_so(converter):
    jid = "1790.1179011.%s@products.bang-olufsen.com" % facade.SERIAL
    assert facade.nl_jid() == jid
    product = beozone.beodevice()["beoDevice"]["productId"]
    assert (product["productType"], product["typeNumber"], product["itemNumber"]) == (
        "BEOLINK_CONVERTER_NL_ML", "1790", "1179011")
    assert facade.system_products()[0]["jid"] == jid
    assert facade.GET_ROUTES["/api/v1/beolink/self"]()["jid"] == jid


def test_the_app_keeps_the_product_it_knows(converter):
    """The app's own list of sources stays under the jid it found the product by."""
    app_jid = "%s.%s.%s" % (facade.TYPE_NUMBER, facade.ITEM_NUMBER, facade.SERIAL)
    assert all(app_jid in s["id"] for s in facade.playback_sources()["items"] if "@" in s["id"])


def test_described_as_a_converter_under_the_app_s_jid(converter):
    facade.set_networklink_identity("1790", "1179011", "BEOLINK_CONVERTER_NL_ML", jid_too=False)
    assert facade.nl_jid() == "%s.%s.%s@products.bang-olufsen.com" % (
        facade.TYPE_NUMBER, facade.ITEM_NUMBER, facade.SERIAL)
    product = beozone.beodevice()["beoDevice"]["productId"]
    assert (product["productType"], product["typeNumber"]) == ("BEOLINK_CONVERTER_NL_ML", "1790")


@pytest.mark.parametrize("label, words", [
    ("artist", ("Track 5", "CD 2", "")), ("album", ("Track 5", "", "CD 2")),
    ("both", ("Track 5", "CD 2", "Track 5")),
    ("none", ("Track 5", "", "")), ("station", ("Track 5", "", ""))])
def test_where_an_unnamed_disc_goes(monkeypatch, label, words):
    monkeypatch.setattr(facade, "recognized", lambda cd, track: None)
    monkeypatch.setattr(facade, "DISC_LABEL", label)
    assert facade.disc_words(2, 5)[:3] == words
    assert facade.disc_station(2, 5) == ("CD 2", "Track 5")


def test_a_named_disc_keeps_its_names(monkeypatch):
    monkeypatch.setattr(facade, "recognized", lambda cd, track: {"title": "T", "artist": "A", "album": "B"})
    monkeypatch.setattr(facade, "DISC_LABEL", "album")
    assert facade.disc_words(2, 5)[:3] == ("T", "A", "B")
    assert facade.disc_station(2, 5) == ("CD 2", "A - T")
