import struct

import pytest

from beo.networklink.fps import FORMAT_44100

from beo_adapter import recognition
from beo_adapter.recognition import Disc, Heard, MusicBrainz, Placement, Recognizer, Store

LOUD = struct.pack("<hh", 12000, -12000) * (FORMAT_44100.payload_bytes // 4)
QUIET = bytes(FORMAT_44100.payload_bytes)
PER_S = 1 / FORMAT_44100.interval_s

SONG = Heard("Song", "Artist", isrc="XX0000000001")
OTHER = Heard("Other Song", "Artist", isrc="XX0000000002")


class Capture:
    format = FORMAT_44100

    def untap(self, key):
        pass


class Shazam:
    """Answers from a list, one per try."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.asked = 0

    def recognize(self, wav):
        self.asked += 1
        return self.answers.pop(0) if self.answers else None

    def close(self):
        pass


class Brainz:
    """Placements by title, track lists by release."""

    def __init__(self, placements=None, tracklists=None):
        self.by_title = placements or {}
        self.tracklists = tracklists or {}

    def placements(self, heard):
        return self.by_title.get(heard.title, [])

    def tracklist(self, release, medium):
        return self.tracklists.get(release, {})

    def cover(self, group):
        return "https://covers.example/%s" % group


def make(shazam, brainz=None, store=None):
    shown, forgotten = {}, []

    def heard(disc, track, what):
        shown[(disc, track)] = what

    def forget(disc):
        forgotten.append(disc)
        for k in [k for k in shown if disc is None or k[0] == disc]:
            del shown[k]
    rec = Recognizer(Capture(), lambda: (1, 1, True, False), heard, forget,
                     shazam=shazam, musicbrainz=brainz or Brainz(), store=store)
    return rec, shown, forgotten


class Feed:
    """Plays blocks into a recognizer, one disc and track at a time."""

    def __init__(self, rec):
        self.rec, self.index = rec, 0

    def play(self, disc, track, seconds, pcm=LOUD, playing=True):
        for _ in range(int(seconds * PER_S)):
            self.rec.block(self.index, pcm, disc, track, playing)
            self.index += 1
            self.rec.run_jobs()


def test_a_track_is_named_when_two_tries_agree():
    rec, shown, _ = make(Shazam(SONG, SONG))
    f = Feed(rec)
    f.play(1, 3, 15)
    assert shown == {}                                  # one answer is not enough
    f.play(1, 3, 10)
    assert shown[(1, 3)] == {"title": "Song", "artist": "Artist", "album": "", "cover": ""}
    assert rec.shazam.asked == 2


def test_disagreeing_answers_wait_for_one_that_repeats():
    rec, shown, _ = make(Shazam(OTHER, SONG, SONG))
    Feed(rec).play(1, 1, 35)
    assert shown[(1, 1)]["title"] == "Song" and rec.shazam.asked == 3


def test_silence_is_not_sent_to_shazam():
    rec, shown, _ = make(Shazam(SONG, SONG))
    Feed(rec).play(1, 1, 25, pcm=QUIET)
    assert rec.shazam.asked == 0 and shown == {}


def test_seconds_count_from_when_the_sound_begins():
    rec, shown, _ = make(Shazam(SONG, SONG))
    f = Feed(rec)
    f.play(1, 1, 25, pcm=QUIET)                         # the mechanics change the disc
    f.play(1, 1, 9)
    assert rec.shazam.asked == 0                        # not ten seconds of sound yet
    f.play(1, 1, 12)
    assert rec.shazam.asked == 2 and shown[(1, 1)]["title"] == "Song"


def test_a_quiet_passage_does_not_start_the_count_again():
    rec, shown, _ = make(Shazam(SONG, SONG))
    f = Feed(rec)
    f.play(1, 1, 6)
    f.play(1, 1, 0.5, pcm=QUIET)
    f.play(1, 1, 5)
    assert rec.shazam.asked == 1


def test_a_paused_machine_is_not_listened_to():
    rec, shown, _ = make(Shazam(SONG, SONG))
    Feed(rec).play(1, 1, 25, playing=False)
    assert rec.shazam.asked == 0


def test_the_place_on_the_disc_tells_the_album_from_the_compilation():
    album = Placement("rel-album", "grp-album", "The Album", 1, 2, True, "1990")
    hits = Placement("rel-hits", "grp-hits", "Greatest Hits", 1, 7, True, "2000")
    rec, shown, _ = make(Shazam(SONG, SONG), Brainz({"Song": [album, hits]}))
    Feed(rec).play(4, 7, 25)                            # the machine plays disc 4, track 7
    assert shown[(4, 7)]["album"] == "Greatest Hits"
    assert shown[(4, 7)]["cover"] == "https://covers.example/grp-hits"


def test_more_tracks_narrow_the_disc_and_name_the_ones_ahead():
    single = Placement("rel-single", "grp-single", "Song (single)", 1, 1)
    album = Placement("rel-album", "grp-album", "The Album", 1, 1)
    other_on_album = Placement("rel-album", "grp-album", "The Album", 1, 2)
    tracklist = {1: ("Song", "Artist"), 2: ("Other Song", "Artist"), 3: ("Third", "Artist")}
    rec, shown, _ = make(Shazam(SONG, SONG, OTHER, OTHER),
                         Brainz({"Song": [single, album], "Other Song": [other_on_album]},
                                {"rel-album": tracklist}))
    f = Feed(rec)
    f.play(2, 1, 25)
    assert shown[(2, 1)]["album"] == ""                 # single and album both still fit
    f.play(2, 2, 25)
    assert shown[(2, 2)]["album"] == "The Album"
    assert shown[(2, 1)]["album"] == "The Album"        # told again, now with its album
    f.play(2, 3, 1)
    assert shown[(2, 3)]["title"] == "Third"            # named the moment it began


def test_an_album_wins_over_a_box_set_that_holds_it():
    disc = Disc()
    disc.fit(1, [Placement("rel-album", "grp-album", "The Album", 1, 1),
                 Placement("rel-box", "grp-box", "The Box", 4, 1, single_disc=False)])
    assert disc.one_album().album == "The Album"


def test_an_album_and_a_compilation_wait_for_another_track():
    disc = Disc()
    disc.fit(1, [Placement("rel-album", "grp-album", "The Album", 1, 1),
                 Placement("rel-hits", "grp-hits", "Hits", 1, 1)])
    assert disc.one_album() is None


def test_an_album_in_many_editions_still_names_the_tracks_ahead():
    editions = [Placement("rel-%d" % i, "grp-album", "The Album", 1, 1, True, "20%02d" % i)
                for i in range(8)]
    lists = {"rel-%d" % i: {1: ("Song", "Artist"), 2: ("Next", "Artist")} for i in range(8)}
    lists["rel-0"][3] = ("Bonus", "Artist")             # one edition has a track more
    rec, shown, _ = make(Shazam(SONG, SONG), Brainz({"Song": editions}, lists))
    f = Feed(rec)
    f.play(5, 1, 25)
    assert shown[(5, 1)]["album"] == "The Album"
    f.play(5, 2, 1)
    assert shown[(5, 2)]["title"] == "Next"
    assert 3 not in rec.discs[5].ahead                  # the editions do not agree there


def test_a_track_known_ahead_is_confirmed_by_one_answer():
    disc = Disc()
    disc.ahead = {5: ("Song", "Artist", "")}
    rec, shown, _ = make(Shazam(SONG))
    rec.discs[1] = disc
    Feed(rec).play(1, 5, 12)
    assert rec.shazam.asked == 1 and rec._track.done


def test_a_recording_that_does_not_fit_starts_the_disc_over():
    album = Placement("rel-album", "grp-album", "The Album", 1, 1)
    elsewhere = Placement("rel-other", "grp-other", "Another", 1, 2)
    rec, shown, forgotten = make(Shazam(SONG, SONG, OTHER, OTHER),
                                 Brainz({"Song": [album], "Other Song": [elsewhere]}))
    f = Feed(rec)
    f.play(3, 1, 25)
    assert shown[(3, 1)]["album"] == "The Album"
    rec.discs[3].candidates = {("rel-album", 1): album}
    f.play(3, 2, 25)
    assert forgotten == [3]
    assert shown == {(3, 2): {"title": "Other Song", "artist": "Artist", "album": "Another",
                              "cover": "https://covers.example/grp-other"}}


def test_switching_off_turns_what_was_heard_into_what_is_expected():
    rec, shown, forgotten = make(Shazam(SONG, SONG, SONG))
    f = Feed(rec)
    f.play(1, 1, 25)
    rec.forget()
    assert forgotten == [None] and shown == {}
    assert rec.discs[1].heard == {} and rec.discs[1].ahead[1] == ("Song", "Artist", "XX0000000001")
    f.play(1, 2, 1)
    f.play(1, 1, 1)
    assert shown[(1, 1)]["title"] == "Song"             # expected at once
    asked = rec.shazam.asked
    f.play(1, 1, 12)
    assert rec.shazam.asked == asked + 1 and rec._track.done   # one answer confirms it


def test_another_disc_in_a_known_slot_starts_it_over():
    disc = Disc()
    disc.album, disc.ahead = "Old Album", {1: ("Song", "Artist", "XX0000000001")}
    rec, shown, forgotten = make(Shazam(OTHER, OTHER))
    rec.discs[1] = disc
    Feed(rec).play(1, 1, 25)
    assert forgotten == [1]
    assert shown[(1, 1)] == {"title": "Other Song", "artist": "Artist", "album": "", "cover": ""}


def test_what_was_learnt_survives_a_restart(tmp_path):
    path = str(tmp_path / "recognition.json")
    album = Placement("rel-album", "grp-album", "The Album", 1, 3)
    rec, shown, _ = make(Shazam(SONG, SONG), Brainz({"Song": [album]}), store=Store(path))
    Feed(rec).play(2, 3, 25)
    assert shown[(2, 3)]["album"] == "The Album"
    again, shown, _ = make(Shazam(SONG), store=Store(path))
    Feed(again).play(2, 3, 12)
    assert shown[(2, 3)] == {"title": "Song", "artist": "Artist", "album": "The Album",
                             "cover": "https://covers.example/grp-album"}
    assert again.shazam.asked == 1


def test_musicbrainz_is_asked_once_for_each_answer(tmp_path):
    asked = []
    answer = {"recordings": [{"score": 100, "releases": [
        {"id": "r1", "title": "The Album", "track-count": 3, "release-group": {"id": "g1"},
         "media": [{"position": 1, "track-count": 3, "track": [{"number": "2"}]}]}]}]}

    def get_json(url):
        asked.append(url)
        return answer
    path = str(tmp_path / "recognition.json")
    MusicBrainz(get_json=get_json, gap_s=0, store=Store(path)).placements(SONG)
    places = MusicBrainz(get_json=get_json, gap_s=0, store=Store(path)).placements(SONG)
    assert len(asked) == 1 and [(p.release, p.position) for p in places] == [("r1", 2)]


def test_two_spellings_of_one_recording_are_the_same():
    assert Heard("Song (Remastered 2009)", "Artist").same(Heard("Song", "Artist"))
    assert Heard("Song - Single Version", "Artist & Friend").same(Heard("song", "Artist"))
    assert not Heard("Song", "Artist").same(Heard("Other Song", "Artist"))
    assert not Heard("Song", "Artist").same(Heard("Song", "Somebody Else"))


def test_an_unreadable_store_starts_empty(tmp_path):
    path = tmp_path / "recognition.json"
    path.write_text("{not json")
    assert Store(str(path)).data["slots"] == {}


def test_musicbrainz_answers_become_places():
    asked = []
    answer = {"recordings": [{"score": 100, "releases": [
        {"id": "r1", "title": "The Album", "status": "Official", "date": "1990", "track-count": 10,
         "release-group": {"id": "g1"},
         "media": [{"position": 1, "track-offset": 3, "track-count": 10, "track": [{"number": "4"}]}]},
        {"id": "r2", "title": "Hits", "release-group": {"id": "g2"}, "track-count": 40,
         "media": [{"position": 2, "track-offset": 8, "track-count": 20, "track": [{"number": "B3"}]}]}]},
        {"score": 40, "releases": [{"id": "r3", "media": [{"track": [{"number": "1"}]}]}]}]}

    def get_json(url):
        asked.append(url)
        return answer if "isrc" in url else {"recordings": []}
    mb = MusicBrainz(get_json=get_json, gap_s=0)
    places = mb.placements(SONG)
    assert [(p.release, p.medium, p.position, p.single_disc) for p in places] == [
        ("r1", 1, 4, True), ("r2", 2, 9, False)]
    assert "isrc%3AXX0000000001" in asked[0]
    asked.clear()
    assert mb.placements(Heard("Song", "Artist")) == []
    assert "recording%3A%22Song%22" in asked[0]


def test_a_busy_musicbrainz_is_asked_again():
    import urllib.error
    answers = [urllib.error.HTTPError("u", 503, "busy", None, None), {"recordings": []}]
    slept = []

    def get_json(url):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    mb = MusicBrainz(get_json=get_json, gap_s=0, sleep=slept.append)
    assert mb._ask("recording", query="x") == {"recordings": []}
    assert slept == [2.0]


def test_a_tracklist_is_read_per_disc():
    release = {"media": [{"position": 1, "tracks": [{"position": 1, "title": "A",
                                                       "artist-credit": [{"name": "X", "joinphrase": " & "},
                                                                         {"name": "Y"}]}]},
                         {"position": 2, "tracks": [{"position": 1, "title": "B"}]}]}
    mb = MusicBrainz(get_json=lambda url: release, gap_s=0)
    assert mb.tracklist("r1", 1) == {1: ("A", "X & Y")}


def test_the_helper_reads_shazams_answer():
    from beo_adapter.shazam_helper import describe
    answer = {"track": {"title": "Song", "subtitle": "Artist", "isrc": "XX0000000001",
                        "images": {"coverart": "https://img.example/c.jpg"},
                        "sections": [{"metadata": [{"title": "Album", "text": "The Album"},
                                                   {"title": "Label", "text": "Label"}]}]}}
    assert describe(answer) == {"title": "Song", "artist": "Artist", "album": "The Album",
                                "cover": "https://img.example/c.jpg", "isrc": "XX0000000001"}
    assert describe({"matches": []}) == {}


def test_the_level_tells_music_from_silence():
    assert recognition.level_dbfs(LOUD) > -10
    assert recognition.level_dbfs(QUIET) < recognition.SILENT_DBFS


def test_the_app_sees_a_named_track_and_its_cover(monkeypatch):
    from beo.mozart import facade
    sent = []
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: sent.append((name, data)))
    monkeypatch.setattr(facade, "_recognized", {})
    monkeypatch.setattr(facade, "_active", dict(facade._active, cd=2, track=3, source=None))
    facade.set_recognized(2, 3, {"title": "Song 2", "artist": "Band 99", "album": "", "cover": ""})
    meta = sent[-1][1]
    # every digit in a title is read as the disc number (docs/app-protocol.md §6)
    assert meta["title"] == "CD 2 · Band – Song" and meta["source"] == "classicsAdapter"
    assert meta["artistName"] == "Band 99"
    facade.set_recognized(2, 3, {"title": "Song", "artist": "Band", "album": "Album",
                                 "cover": "https://img.example/c.jpg"})
    meta = sent[-1][1]
    assert meta["source"] == "cd" and meta["art"][0]["url"] == "https://img.example/c.jpg"
    assert meta["albumName"] == "Album"
    facade.forget_recognized(2)
    assert sent[-1][1]["source"] == "classicsAdapter" and facade.recognized(2, 3) is None


def test_a_track_elsewhere_is_named_without_telling_the_app(monkeypatch):
    from beo.mozart import facade
    sent = []
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: sent.append(name))
    monkeypatch.setattr(facade, "_recognized", {})
    monkeypatch.setattr(facade, "_active", dict(facade._active, cd=2, track=3, source=None))
    facade.set_recognized(2, 4, {"title": "Next", "artist": "Band", "album": "", "cover": ""})
    assert sent == [] and facade.recognized(2, 4)["title"] == "Next"


class Card:
    """A capture that says how it is read."""
    format = FORMAT_44100

    def __init__(self):
        self.calls = []

    def tap(self, key, depth):
        self.calls.append("tap")
        return "tap-reader"

    def untap(self, key):
        self.calls.append("untap")

    def subscribe(self, key):
        self.calls.append("subscribe")
        return "subscriber"

    def unsubscribe(self, key):
        self.calls.append("unsubscribe")


def test_the_machine_playing_opens_the_card_and_asks_for_the_sound():
    asked = []
    card = Card()
    rec = Recognizer(card, lambda: (1, 1, True, False), lambda *a: None, lambda d: None,
                     shazam=Shazam(), musicbrainz=Brainz(), request_audio=lambda: asked.append(1))
    t = [0.0]
    reader = rec.hold("tap-reader", True, clock=lambda: t[0])
    assert reader == "subscriber" and card.calls == ["untap", "subscribe"] and asked == [1]
    assert rec.listening
    assert rec.hold(reader, True, clock=lambda: t[0]) == "subscriber" and asked == [1]   # asked once


def test_a_stopped_machine_lets_go_of_the_card_after_a_while():
    card = Card()
    rec = Recognizer(card, lambda: (1, 1, True, False), lambda *a: None, lambda d: None,
                     shazam=Shazam(), musicbrainz=Brainz(), request_audio=lambda: None)
    t = [0.0]
    reader = rec.hold("tap-reader", True, clock=lambda: t[0])
    reader = rec.hold(reader, False, clock=lambda: t[0])
    assert reader == "subscriber" and rec.holding and not rec.listening   # a pause keeps it
    t[0] = recognition.RELEASE_S - 1
    assert rec.hold(reader, False, clock=lambda: t[0]) == "subscriber"
    t[0] = recognition.RELEASE_S + 1
    assert rec.hold(reader, False, clock=lambda: t[0]) == "tap-reader"
    assert card.calls[-2:] == ["unsubscribe", "tap"] and not rec.holding


def test_without_a_way_to_ask_for_the_sound_it_only_reads_along():
    card = Card()
    rec = Recognizer(card, lambda: (1, 1, True, False), lambda *a: None, lambda d: None,
                     shazam=Shazam(), musicbrainz=Brainz())
    assert rec.hold("tap-reader", True) == "tap-reader" and card.calls == []


def test_the_machines_display_shows_what_plays(monkeypatch):
    from beo.mozart import facade
    shown_on_display = []

    class Machine(facade.MlBackend):
        def show_on_display(self, lines):
            shown_on_display.append(lines)
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: None)
    monkeypatch.setattr(facade, "_ml", Machine())
    monkeypatch.setattr(facade, "_recognized", {})
    monkeypatch.setattr(facade, "_display_ours", False)
    monkeypatch.setattr(facade, "_active", dict(facade._active, cd=2, track=3, source=None,
                                                state="started"))
    facade.set_recognized(2, 4, {"title": "Next", "artist": "Band", "album": "", "cover": ""})
    assert shown_on_display == []                       # not the track that plays
    facade.set_recognized(2, 3, {"title": "Song", "artist": "Band", "album": "", "cover": ""})
    assert shown_on_display[-1] == ["CD 2 TRACK 3", "Band", "Song"]
    facade.apply_ml_state(2, 4, "started")
    assert shown_on_display[-1] == ["CD 2 TRACK 4", "Band", "Next"]
    facade.apply_ml_state(2, 12, "started")
    # nothing known: the display would keep the last title, so it gets the place
    assert shown_on_display[-1] == ["CD2 TRACK 12"]
    facade.apply_ml_state(2, 5, "started")
    assert shown_on_display[-1] == ["CD 2 TRACK 5"]


def test_the_display_is_left_alone_until_something_was_named(monkeypatch):
    from beo.mozart import facade
    shown_on_display = []

    class Machine(facade.MlBackend):
        def show_on_display(self, lines):
            shown_on_display.append(lines)
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: None)
    monkeypatch.setattr(facade, "_ml", Machine())
    monkeypatch.setattr(facade, "_recognized", {})
    monkeypatch.setattr(facade, "_display_ours", False)
    monkeypatch.setattr(facade, "_active", dict(facade._active, cd=2, track=3, source=None,
                                                state="started"))
    facade.apply_ml_state(2, 4, "started")
    assert shown_on_display == [[]]


def test_a_cover_is_given_from_the_product_once_it_is_kept(tmp_path):
    from beo_adapter.recognition import Covers
    import threading
    asked, release, kept = [], threading.Event(), threading.Event()

    def fetch(url):
        asked.append(url)
        release.wait(2)
        return b"\xff\xd8picture"
    covers = Covers(folder=str(tmp_path), get=fetch, on_kept=kept.set)
    own = lambda path: "http://product" + path
    url = "https://covers.example/front"
    assert covers.address(url, own) == "" and covers.address(url, own) == ""
    release.set()
    assert kept.wait(2)
    assert covers.address(url, own) == "http://product/web/cover/" + Covers.name(url)
    assert asked == [url]
    assert covers.address("", own) == ""


def test_a_cover_that_cannot_be_fetched_is_given_where_it_was_found(tmp_path):
    from beo_adapter.recognition import Covers
    import threading
    kept = threading.Event()

    def fetch(url):
        raise OSError("unreachable")
    covers = Covers(folder=str(tmp_path), get=fetch, on_kept=kept.set)
    url = "https://covers.example/front"
    assert covers.address(url, lambda path: path) == ""
    assert kept.wait(2)
    assert covers.address(url, lambda path: path) == url
    assert list(tmp_path.iterdir()) == []


def test_the_oldest_covers_go_when_more_come(tmp_path):
    import os
    from beo_adapter.recognition import Covers
    covers = Covers(folder=str(tmp_path), get=lambda url: b"x", kept=2)
    for i, url in enumerate(("https://a", "https://b", "https://c")):
        assert covers.fetch(url)
        os.utime(tmp_path / Covers.name(url), (1000 + i, 1000 + i))
    covers._prune()
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        Covers.name(u) for u in ("https://b", "https://c"))


def test_a_cover_far_too_large_is_not_kept():
    from beo_adapter import recognition

    class Answer:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return b"x" * n
    import pytest
    from unittest import mock
    with mock.patch.object(recognition.urllib.request, "urlopen", Answer):
        with pytest.raises(ValueError):
            recognition._get_bytes("https://covers.example/huge", limit=10)


def test_a_cover_is_given_where_it_was_found_unless_a_receiver_is_given_the_copy(
        monkeypatch, tmp_path):
    from beo.mozart import facade
    sent = []
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: sent.append((name, data)))
    monkeypatch.setattr(facade, "COVERS_FILE", str(tmp_path / "covers"))
    monkeypatch.delenv("BEO_COVERS", raising=False)
    monkeypatch.setattr(facade, "_recognized", {})
    monkeypatch.setattr(facade, "_active", dict(facade._active, cd=2, track=3, source=None))
    given = {"https://img.example/c.jpg": ""}
    monkeypatch.setattr(facade, "cover_address", lambda url: given.get(url, url))
    facade.set_recognized(2, 3, {"title": "Song", "artist": "Band", "album": "Album",
                                 "cover": "https://img.example/c.jpg"})
    assert sent[-1][1]["source"] == "cd"
    assert sent[-1][1]["art"][0]["url"] == "https://img.example/c.jpg"
    assert facade.disc_words(2, 3)[3] == "https://img.example/c.jpg"
    facade.set_covers({"listeners": "copy"})
    assert facade.disc_words(2, 3)[3] == "", "no cover while the copy is fetched"
    assert facade.disc_words(2, 3, "remote")[3] == "https://img.example/c.jpg"
    given["https://img.example/c.jpg"] = "http://product/web/cover/c.jpg"
    facade.cover_kept()
    assert sent[-1][1]["art"][0]["url"] == "https://img.example/c.jpg"
    assert facade.disc_words(2, 3)[3] == "http://product/web/cover/c.jpg"
    facade.set_covers({"app": "copy"})
    assert sent[-1][1]["art"][0]["url"] == "http://product/web/cover/c.jpg", \
        "the app is told at once"


def test_who_is_given_the_copy_is_read_from_the_page_s_choice_then_the_configuration(
        monkeypatch, tmp_path):
    from beo.mozart import facade
    assert facade.parse_covers("") == {"app": "origin", "remote": "origin", "listeners": "origin"}
    assert facade.parse_covers(" Listeners:COPY ; remote:origin") == {
        "app": "origin", "remote": "origin", "listeners": "copy"}
    for bad in ("app", "app:http", "speaker:copy"):
        with pytest.raises(ValueError):
            facade.parse_covers(bad)
    kept = tmp_path / "covers"
    monkeypatch.setattr(facade, "COVERS_FILE", str(kept))
    monkeypatch.setattr(facade.notifier, "send", lambda name, data: None)
    monkeypatch.setenv("BEO_COVERS", "remote:copy")
    assert facade.covers()["remote"] == "copy"
    monkeypatch.setenv("BEO_COVERS", "remote:sideways")
    assert facade.covers()["remote"] == "origin", "a wrong setting gives the address it was found at"
    facade.set_covers({"app": "copy"})
    assert kept.read_text().strip() == "app:copy,remote:origin,listeners:origin"
    monkeypatch.setenv("BEO_COVERS", "listeners:copy")
    assert facade.covers() == {"app": "copy", "remote": "origin", "listeners": "origin"}
    with pytest.raises(ValueError):
        facade.set_covers({"app": "maybe"})
    assert facade.covers()["app"] == "copy"
