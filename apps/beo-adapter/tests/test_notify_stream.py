"""The notification stream other products, remotes and home controllers follow.

A remote's join screen and another product's Link screen show a product as
playing only from this stream, so what it says, and when, is held here.
"""
from __future__ import annotations

import importlib
import json
import os

import pytest

os.environ.setdefault("BEO_SERIAL", "99000100")

from beo.mozart import facade  # noqa: E402
from beo.mozart import beozone  # noqa: E402
from beo_adapter.classics_adapter_profile import ClassicsAdapterProfile  # noqa: E402

PEER = "2730.1200322.90000010@products.bang-olufsen.com"


@pytest.fixture(autouse=True)
def fresh_facade():
    importlib.reload(facade)
    facade._apply_profile(ClassicsAdapterProfile())
    yield
    # Left as the next test expects to find it: undriven, with its profile.
    importlib.reload(facade)
    facade._apply_profile(ClassicsAdapterProfile())


def own_jid():
    return f"{facade.TYPE_NUMBER}.{facade.ITEM_NUMBER}.{facade.SERIAL}@products.bang-olufsen.com"


def drain(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def play_disc(cd=3, track=2):
    facade._power["value"] = "on"
    facade._active.update(cd=cd, track=track, progress=0, state="started", source=None)
    facade.notifier.send("WebSocketEventPlaybackState", {"value": "started"})


def test_a_reader_of_a_product_at_rest_is_told_it_plays_nothing():
    q, first = facade.beonotify.open()
    assert [t for t, _, _ in first] == ["SOURCE", "NOW_PLAYING_ENDED", "PROGRESS_INFORMATION",
                                        "VOLUME", "SOFTWARE_UPDATE_STATE"]
    assert first[0][2] == {} and first[2][2] == {"state": "stop"}
    speaker = first[3][2]["speaker"]
    assert speaker["range"] == {"minimum": 0, "maximum": facade._volume["maximum"]}


def test_a_disc_that_starts_is_told_as_the_source_with_what_plays():
    q, _ = facade.beonotify.open()
    play_disc()
    told = {t: d for t, _, d in drain(q)}
    source = told["SOURCE"]
    assert source["primary"] == "CD:" + own_jid() and source["primaryJid"] == own_jid()
    exp = source["primaryExperience"]
    assert exp["state"] == "play", "the stream's word, not the app's 'started'"
    assert exp["listener"] == [own_jid()] and exp["source"]["linkable"] is True
    assert exp["source"]["sourceType"] == {"type": "CD"}
    music = told["NOW_PLAYING_STORED_MUSIC"]
    assert music["artist"] == "CD 3" and music["name"] == "Track 2"
    assert told["PROGRESS_INFORMATION"]["state"] == "play"


def test_a_listener_that_joins_changes_the_experience_not_the_source():
    q, _ = facade.beonotify.open()
    play_disc()
    drain(q)
    facade._expand_joined(PEER)
    told = drain(q)
    assert [t for t, _, _ in told] == ["SOURCE_EXPERIENCE_CHANGED"]
    exp = told[0][2]["primaryExperience"]
    assert exp["listener"] == [PEER, own_jid()] and "_capabilities" not in exp


def test_only_what_changed_is_sent_and_standby_ends_it():
    q, _ = facade.beonotify.open()
    play_disc()
    drain(q)
    facade._active["progress"] = 1
    facade.notifier.send("WebSocketEventPlaybackProgress", {})
    assert [t for t, _, _ in drain(q)] == ["PROGRESS_INFORMATION"]
    facade._active["state"] = "stopped"
    facade.notifier.send("WebSocketEventPlaybackState", {"value": "stopped"})
    told = {t: d for t, _, d in drain(q)}
    assert told == {"SOURCE": {}, "NOW_PLAYING_ENDED": {},
                    "PROGRESS_INFORMATION": {"state": "stop"}}


def test_a_named_track_carries_its_title_artist_and_cover():
    q, _ = facade.beonotify.open()
    play_disc(cd=4, track=1)
    drain(q)
    facade.set_recognized(4, 1, {"title": "Song", "artist": "Artist", "album": "The Album",
                                 "cover": "https://example.org/front-500"})
    music = {t: d for t, _, d in drain(q)}["NOW_PLAYING_STORED_MUSIC"]
    assert (music["name"], music["artist"], music["album"]) == ("Song", "Artist", "The Album")
    assert music["trackImage"] == [{"url": "https://example.org/front-500", "size": "large",
                                    "mediatype": "image/jpeg"}]


def test_each_notification_is_a_line_of_its_own_as_a_product_writes_it():
    line = beozone.notify_line(("VOLUME", "renderer", {"speaker": {"level": 3}}))
    assert line.startswith(b"{") and line.endswith(b"}\r\n\r\n")
    n = json.loads(line)["notification"]
    assert n["type"] == "VOLUME" and n["kind"] == "renderer" and "T" in n["timestamp"]
